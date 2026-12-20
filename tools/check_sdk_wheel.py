#!/usr/bin/env python3
"""Verify that Host contract probes run against an installed MCBEWS/2 SDK wheel.

The root repository ignores the sibling ``mcbe-ws-sdk`` checkout at runtime.
This check therefore validates both the wheel archive and the import resolved by
the active interpreter. It does not install anything and has no PyPI dependency;
the caller is responsible for building/installing the wheel in an isolated venv.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import re
import ssl
import sys
import zipfile
from pathlib import Path
from typing import Any, NoReturn

REQUIREMENTS = Path(__file__).resolve().parents[1] / "requirements.txt"
DIST_NAME = "mcbe-ws-sdk"
PACKAGE_NAME = "mcbe_ws_sdk"


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--wheel", type=Path, help="built mcbe-ws-sdk wheel")
    mode.add_argument(
        "--print-sdk-ref", action="store_true", help="print the SDK Git tag ref from requirements.txt"
    )
    parser.add_argument(
        "--source-root",
        type=Path,
        help="optional root containing a nested SDK checkout; reject imports from it",
    )
    return parser.parse_args()


def _fail(message: str) -> NoReturn:
    raise SystemExit(f"SDK wheel contract failed: {message}")


def sdk_version(requirements: Path) -> str:
    """Require one exact release pin before CI checks out or installs the SDK."""
    sdk_name = re.compile(r"mcbe[-_.]ws[-_.]sdk(?![\w.-])", re.IGNORECASE)
    entries = []
    for line in requirements.read_text(encoding="utf-8").splitlines():
        entry = line.partition("#")[0].strip()
        if name := sdk_name.match(entry):
            entries.append(entry[name.end() :].strip())
    if len(entries) != 1:
        _fail(f"expected one {DIST_NAME} entry in {requirements}, found {len(entries)}")
    match = re.fullmatch(r"==\s*([0-9]+\.[0-9]+\.[0-9]+)", entries[0])
    if not match:
        _fail(f"expected {DIST_NAME}==MAJOR.MINOR.PATCH in {requirements}")
    return match.group(1)


def _metadata_version(metadata_text: str) -> str | None:
    match = re.search(r"^Version:\s*([^\s]+)\s*$", metadata_text, flags=re.MULTILINE)
    return match.group(1) if match else None


def _assert_wheel_archive(wheel: Path, expected_version: str) -> None:
    if not wheel.is_file() or wheel.suffix != ".whl":
        _fail(f"wheel does not exist or is not a .whl file: {wheel}")
    try:
        with zipfile.ZipFile(wheel) as archive:
            names = set(archive.namelist())
            metadata_names = [
                name for name in names if name.endswith(".dist-info/METADATA")
            ]
            if len(metadata_names) != 1:
                _fail(f"expected one dist-info/METADATA, found {metadata_names}")
            metadata = archive.read(metadata_names[0]).decode("utf-8")
            if _metadata_version(metadata) != expected_version:
                _fail(f"wheel metadata is not version {expected_version}")
            required_assets = {
                "mcbe_ws_sdk/profiles/mcbews_v2/manifest.json",
                "mcbe_ws_sdk/profiles/mcbews_v2/vectors.json",
            }
            missing = sorted(required_assets - names)
            if missing:
                _fail(f"wheel is missing protocol assets: {missing}")
    except zipfile.BadZipFile as exc:
        _fail(f"invalid wheel archive: {exc}")


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _assert_import_is_installed(source_root: Path | None, expected_version: str) -> Any:
    try:
        distribution = importlib.metadata.distribution(DIST_NAME)
    except importlib.metadata.PackageNotFoundError:
        _fail(f"{DIST_NAME} is not installed in the active interpreter")
    if distribution.version != expected_version:
        _fail(f"installed distribution is {distribution.version}, expected {expected_version}")

    package_spec = importlib.util.find_spec(PACKAGE_NAME)
    if package_spec is None or package_spec.origin is None:
        _fail(f"cannot resolve installed package {PACKAGE_NAME}")
    package_path = Path(package_spec.origin).resolve()
    if source_root is not None:
        nested_sdk = (source_root / "mcbe-ws-sdk").resolve()
        if _is_under(package_path, nested_sdk):
            _fail(f"import resolved to nested SDK source checkout: {package_path}")
        source_path = (nested_sdk / "src").resolve()
        if any(_is_under(Path(entry or ".").resolve(), source_path) for entry in sys.path):
            _fail("nested SDK source directory is present on sys.path")

    import mcbe_ws_sdk

    if Path(mcbe_ws_sdk.__file__).resolve() != package_path:
        _fail("package spec and imported package path disagree")
    return mcbe_ws_sdk


def _assert_protocol_contract(sdk: Any) -> None:
    from mcbe_ws_sdk.profiles.mcbews_v2.codec import MANIFEST

    if MANIFEST["protocol"] != "MCBEWS/2":
        _fail("protocol line drifted")
    if int(MANIFEST["negotiation"]["version_number"]) != 2:
        _fail("negotiation version drifted")
    if MANIFEST["carrier"]["trusted_player"] != "MCBEWS_BRIDGE":
        _fail("trusted ToolPlayer identity drifted")
    if MANIFEST["carrier"]["event"] != "mcbews:packet_v2":
        _fail("carrier event drifted")
    if MANIFEST["negotiation"]["event"] != "mcbews:negotiate_v2":
        _fail("negotiation event drifted")
    if int(MANIFEST["limits"]["command_bytes"]) != 461:
        _fail("empirical 461-byte command budget drifted")
    if "READY_V2" not in MANIFEST["admission"]["states"]:
        _fail("READY_V2 admission state is missing")
    if "stream/1" not in MANIFEST["negotiation"]["features"]:
        _fail("stream/1 feature is missing")
    # MCBEWS/1 public symbols must stay deleted.
    for removed in (
        "McbeServerFacade",
        "AddonBridgeService",
        "MCBEWS_V1",
        "McbewsV1Profile",
        "McbewsV1Delivery",
    ):
        if hasattr(sdk, removed):
            _fail(f"retired MCBEWS/1 symbol is still exported: {removed}")
    if not hasattr(sdk, "McbeServer"):
        _fail("McbeServer entry point is missing")
    if not hasattr(sdk, "McbeOutboundDelivery"):
        _fail("McbeOutboundDelivery is missing")
    transport = sdk.WebsocketTransportConfig
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    if (
        transport().ssl_context is not None
        or transport(ssl_context=tls).ssl_context is not tls
    ):
        _fail("WebsocketTransportConfig does not provide opt-in TLS")


def main() -> int:
    args = _parse_args()
    version = sdk_version(REQUIREMENTS)
    if args.print_sdk_ref:
        print(f"refs/tags/v{version}")
        return 0

    wheel = args.wheel.resolve()
    _assert_wheel_archive(wheel, version)
    source_root = args.source_root.resolve() if args.source_root else None
    sdk = _assert_import_is_installed(source_root, version)
    _assert_protocol_contract(sdk)
    print(f"SDK wheel contract passed: {wheel.name}; import={sdk.__file__}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
