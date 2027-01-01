"""纯使用模式：目录结构、manifest 字段、uuid 与可选能力。"""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import pytest

from services.agent.export.models import ExportOutcome
from services.agent.export.service import WorkspaceExporter
from services.agent.export.templates import is_v4_uuid


async def _export(
    exporter: WorkspaceExporter, mode: str = "runtime", **kwargs: object
):
    exporter.ensure_output_root()
    return await exporter.export(
        connection_id=uuid4(),
        player_name="Admin",
        allows=lambda *nodes: True,
        mode=mode,
        **kwargs,
    )


def _meta(export_dir: Path) -> dict[str, object]:
    return json.loads(
        (export_dir / "export_meta.json").read_text(encoding="utf-8")
    )


@pytest.mark.asyncio
async def test_runtime_export_has_loadable_behavior_pack(
    make_exporter,
) -> None:
    exporter = make_exporter()

    outcome = await _export(exporter)

    assert outcome.ok is True
    assert outcome.status == "exported"
    assert outcome.mode == "runtime"
    assert outcome.compile_hash

    export_dir = Path(outcome.export_dir)
    meta = _meta(export_dir)
    assert meta["mode"] == "runtime"
    assert meta["pack_name"] == f"mcbe-ai-export-{outcome.export_id}"
    assert meta["pack_name"].startswith("mcbe-ai-export-")
    assert meta["compile"]["status"] == "ok"
    assert meta["compile"]["hash"] == outcome.compile_hash
    assert meta["file_count"] == outcome.file_count == 6
    assert meta["bytes"] == outcome.bytes

    pack_root = export_dir / "payload" / "behavior_packs" / meta["pack_name"]
    script = pack_root / "scripts" / "main.js"
    assert script.is_file()
    assert meta["compile"]["bytes"] == script.stat().st_size
    assert (pack_root / "pack_icon.png").is_file()

    manifest = json.loads(
        (pack_root / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["format_version"] == 2
    assert manifest["header"]["name"] == meta["pack_name"]
    assert (
        manifest["header"]["description"]
        == "Exported from MCBE AI Agent workspace"
    )
    assert manifest["header"]["version"] == [1, 0, 0]
    assert manifest["header"]["min_engine_version"] == [1, 26, 30]
    assert is_v4_uuid(manifest["header"]["uuid"])

    [module] = manifest["modules"]
    assert module["type"] == "script"
    assert module["language"] == "javascript"
    assert module["entry"] == "scripts/main.js"
    assert is_v4_uuid(module["uuid"])
    assert module["uuid"] != manifest["header"]["uuid"]
    assert (pack_root / module["entry"]).is_file()
    assert "capabilities" not in manifest

    # 资源包与行为包互指依赖：BP 依赖 RP，RP 也依赖 BP。
    resource_root = (
        export_dir / "payload" / "resource_packs" / meta["pack_name"]
    )
    resource_manifest = json.loads(
        (resource_root / "manifest.json").read_text(encoding="utf-8")
    )
    assert resource_manifest["header"]["min_engine_version"] == [1, 26, 30]
    assert is_v4_uuid(resource_manifest["header"]["uuid"])
    assert resource_manifest["header"]["uuid"] != manifest["header"]["uuid"]
    [resource_module] = resource_manifest["modules"]
    assert resource_module["type"] == "resources"
    assert resource_module["uuid"] != resource_manifest["header"]["uuid"]

    assert resource_manifest["dependencies"] == [
        {
            "uuid": manifest["header"]["uuid"],
            "version": manifest["header"]["version"],
        }
    ]
    assert manifest["dependencies"] == [
        {"module_name": "@minecraft/server", "version": "2.8.0"},
        {
            "uuid": resource_manifest["header"]["uuid"],
            "version": resource_manifest["header"]["version"],
        },
    ]


@pytest.mark.asyncio
async def test_each_export_gets_fresh_uuids(make_exporter) -> None:
    exporter = make_exporter()

    first = await _export(exporter)
    second = await _export(exporter)

    assert first.export_dir != second.export_dir
    manifests = [
        json.loads(
            (
                Path(outcome.export_dir)
                / "payload"
                / "behavior_packs"
                / _meta(Path(outcome.export_dir))["pack_name"]
                / "manifest.json"
            ).read_text(encoding="utf-8")
        )
        for outcome in (first, second)
    ]
    assert (
        manifests[0]["header"]["uuid"] != manifests[1]["header"]["uuid"]
    )


@pytest.mark.asyncio
async def test_script_eval_is_opt_in(make_exporter) -> None:
    exporter = make_exporter(script_eval=True)

    outcome = await _export(exporter)

    export_dir = Path(outcome.export_dir)
    manifest = json.loads(
        (
            export_dir
            / "payload"
            / "behavior_packs"
            / _meta(export_dir)["pack_name"]
            / "manifest.json"
        ).read_text(encoding="utf-8")
    )
    assert manifest["capabilities"] == ["script_eval"]


@pytest.mark.asyncio
async def test_pack_icon_can_be_omitted(make_exporter) -> None:
    exporter = make_exporter(include_pack_icon=False)

    outcome = await _export(exporter)

    export_dir = Path(outcome.export_dir)
    resource_root = (
        export_dir / "payload" / "resource_packs"
        / _meta(export_dir)["pack_name"]
    )
    assert not (resource_root / "pack_icon.png").exists()
    assert outcome.file_count == 4


@pytest.mark.parametrize("icons", [True, False])
async def test_mcaddon_contains_exact_runtime_files(make_exporter, icons: bool) -> None:
    outcome = await _export(make_exporter(include_pack_icon=icons), name="测试包")
    assert read_mcaddon_script(outcome)


def read_mcaddon_script(outcome: ExportOutcome) -> str:
    """核对唯一归档中的双包，按行为包声明读取实际交付的脚本。"""
    assert outcome.ok, outcome
    directory = Path(outcome.export_dir)
    payload = directory / "payload"
    name = _meta(directory)["pack_name"]
    archive = payload / f"{name}.mcaddon"
    assert list(directory.rglob("*.mcaddon")) == [archive]
    assert outcome.mcaddon_path == str(archive)
    assert outcome.bytes == sum(p.stat().st_size for p in payload.rglob("*") if p.is_file())
    files = {}
    with ZipFile(archive) as addon:
        assert sorted(addon.namelist()) == [f"{name}_bp.mcpack", f"{name}_rp.mcpack"]
        for suffix, folder in (("bp", "behavior_packs"), ("rp", "resource_packs")):
            root = payload / folder / str(name)
            with ZipFile(BytesIO(addon.read(f"{name}_{suffix}.mcpack"))) as pack:
                files[suffix] = {key: pack.read(key) for key in pack.namelist()}
                assert files[suffix] == {
                    p.relative_to(root).as_posix(): p.read_bytes()
                    for p in root.rglob("*") if p.is_file()
                }
    bp = json.loads(files["bp"]["manifest.json"])
    rp = json.loads(files["rp"]["manifest.json"])
    for manifest, peer in ((bp, rp), (rp, bp)):
        assert {key: peer["header"][key] for key in ("uuid", "version")} in manifest["dependencies"]
    [module] = bp["modules"]
    return files["bp"][module["entry"]].decode("utf-8")


async def test_dev_export_does_not_package_mcaddon(make_exporter) -> None:
    outcome = await _export(make_exporter(), mode="dev")
    assert outcome.ok and "mcaddon_path" not in outcome.as_tool_result()
    assert not list(Path(outcome.export_dir).rglob("*.mcaddon"))


@pytest.mark.asyncio
async def test_name_and_description_reach_the_manifest(make_exporter) -> None:
    exporter = make_exporter()

    outcome = await _export(
        exporter,
        name="  Clock   Tower\nController  ",
        description="Adds a\tcommand-driven clock tower.",
    )

    assert outcome.ok is True
    export_dir = Path(outcome.export_dir)
    manifest = json.loads(
        (
            export_dir
            / "payload"
            / "behavior_packs"
            / _meta(export_dir)["pack_name"]
            / "manifest.json"
        ).read_text(encoding="utf-8")
    )
    # 换行 / 制表折叠为空格，连续空白压缩。
    assert manifest["header"]["name"] == "Clock Tower Controller"
    assert (
        manifest["header"]["description"]
        == "Adds a command-driven clock tower."
    )


@pytest.mark.asyncio
async def test_blank_name_and_description_use_defaults(make_exporter) -> None:
    exporter = make_exporter()

    outcome = await _export(exporter, name="   ", description="\n\t ")

    export_dir = Path(outcome.export_dir)
    meta = _meta(export_dir)
    manifest = json.loads(
        (export_dir / "payload" / "behavior_packs" / meta["pack_name"] / "manifest.json").read_text(
            encoding="utf-8"
        )
    )
    assert manifest["header"]["name"] == meta["pack_name"]
    assert (
        manifest["header"]["description"]
        == "Exported from MCBE AI Agent workspace"
    )


@pytest.mark.asyncio
async def test_overlong_name_or_description_is_rejected(make_exporter) -> None:
    exporter = make_exporter()
    exporter.ensure_output_root()

    too_long_name = await _export(exporter, name="x" * 49)
    assert too_long_name.status == "rejected"
    assert too_long_name.reason == "INVALID_PARAMS"
    assert "48" in too_long_name.message

    too_long_description = await _export(
        exporter, description="x" * 201
    )
    assert too_long_description.status == "rejected"
    assert too_long_description.reason == "INVALID_PARAMS"
    assert "200" in too_long_description.message

    assert list(exporter.output_root.iterdir()) == []


@pytest.mark.asyncio
async def test_server_ui_import_becomes_a_module_dependency(
    make_exporter, workspace_root: Path
) -> None:
    (workspace_root / "src" / "main.ts").write_text(
        'import { world } from "@minecraft/server";\n'
        'import { ActionFormData } from "@minecraft/server-ui";\n\n'
        "export function main(): void {\n"
        '  new ActionFormData().title("hi").show(world.getAllPlayers()[0]);\n'
        "}\n",
        encoding="utf-8",
    )
    exporter = make_exporter()

    outcome = await _export(exporter)

    assert outcome.ok is True
    export_dir = Path(outcome.export_dir)
    pack_root = (
        export_dir / "payload" / "behavior_packs" / _meta(export_dir)["pack_name"]
    )
    manifest = json.loads(
        (pack_root / "manifest.json").read_text(encoding="utf-8")
    )
    modules = {
        item["module_name"]: item["version"]
        for item in manifest["dependencies"]
        if "module_name" in item
    }
    assert modules == {
        "@minecraft/server": "2.8.0",
        "@minecraft/server-ui": "2.1.0",
    }
    # 资源包同样只依赖行为包，不带脚本模块依赖。
    resource_manifest = json.loads(
        (
            export_dir
            / "payload"
            / "resource_packs"
            / _meta(export_dir)["pack_name"]
            / "manifest.json"
        ).read_text(encoding="utf-8")
    )
    assert "module_name" not in json.dumps(resource_manifest)
