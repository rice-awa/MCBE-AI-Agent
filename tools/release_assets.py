"""Prepare user-facing release notes and validate the two packaged assets."""

import argparse
import ast
import io
import json
import re
import subprocess
from pathlib import Path
from zipfile import ZipFile

TAG = re.compile(r"v((?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*))")
PACKS = tuple(
    f"MCBE-AI-Agent-addon/{kind}_packs/MCBE-AI-Agent/manifest.json"
    for kind in ("behavior", "resource")
)


def version_from_source(source: str) -> str:
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "__version__" for target in node.targets
        ):
            return ast.literal_eval(node.value)
    raise ValueError("找不到 _version.py 中的 __version__")


def changelog_section(changelog: str, version: str) -> tuple[str, str]:
    sections = re.split(r"(?m)^## +", changelog)[1:]
    versions = [
        s for s in sections if re.match(rf"\[{re.escape(version)}\](?:[ \t]|$)", s.splitlines()[0])
    ]
    if len(versions) != 1:
        raise ValueError(f"CHANGELOG.md 需要且只能有一个 [{version}] 小节")
    headings = re.split(r"(?m)^### +", versions[0])[1:]
    entries = {}
    for section in headings:
        name, _, body = section.partition("\n")
        entries[name.strip()] = body.strip()
    highlights = entries.get("版本亮点", "")
    if not re.search(r"(?m)^- \S", highlights):
        raise ValueError(f"CHANGELOG.md [{version}] 缺少「### 版本亮点」条目")
    return entries.get("升级必读", ""), highlights


def previous_tag(tag: str, published_tags: list[str]) -> str | None:
    def number(value: str) -> tuple[int, ...]:
        return tuple(map(int, value[1:].split(".")))

    candidates = sorted(
        {value for value in published_tags if TAG.fullmatch(value) and number(value) < number(tag)},
        key=number,
        reverse=True,
    )
    for candidate in candidates:
        result = subprocess.run(
            ["git", "merge-base", "--is-ancestor", f"refs/tags/{candidate}", "HEAD"],
            capture_output=True,
            check=False,
        )
        if result.returncode == 0:
            return candidate
    return None


def release_notes(tag: str, repository_url: str, published_tags: list[str]) -> str:
    match = TAG.fullmatch(tag)
    if not match:
        raise ValueError("只支持 vX.Y.Z 正式版 tag")
    version = match[1]
    source_version = version_from_source(Path("_version.py").read_text(encoding="utf-8"))
    if source_version != version:
        raise ValueError(f"tag {tag} 与 Host 版本 {source_version} 不一致")
    upgrade, highlights = changelog_section(
        Path("CHANGELOG.md").read_text(encoding="utf-8"), version
    )
    previous = previous_tag(tag, published_tags)
    compare = (
        f"\n- [GitHub Compare：{previous} → {tag}]({repository_url}/compare/{previous}...{tag})"
        if previous
        else ""
    )
    upgrade_section = f"## 升级必读\n\n{upgrade}\n\n" if upgrade else ""
    return (
        f"{upgrade_section}## 版本亮点\n\n{highlights}\n\n"
        "## 安装与下载\n\n"
        f"- `MCBE-AI-Agent-{tag}.mcaddon`：导入基岩版，在世界设置中启用行为包、资源包和「测试版 API」。\n"
        f"- `MCBE-AI-Agent-{version}-src.zip`：包含 Python Host 的完整源码。"
        f" [安装说明]({repository_url}/blob/{tag}/README.md)\n\n"
        "## 完整变更\n\n"
        f"- [CHANGELOG.md]({repository_url}/blob/{tag}/CHANGELOG.md){compare}\n"
    )


def packed_manifests(pack: ZipFile) -> list[dict]:
    manifests = []
    for name in pack.namelist():
        if name.rsplit("/", 1)[-1] == "manifest.json":
            manifests.append(json.loads(pack.read(name)))
        elif name.endswith(".mcpack"):
            with ZipFile(io.BytesIO(pack.read(name))) as nested:
                manifests.extend(packed_manifests(nested))
    return manifests


def verify_assets(version: str, source: Path, addon: Path) -> None:
    prefix = f"MCBE-AI-Agent-{version}/"
    expected = [json.loads(Path(path).read_text(encoding="utf-8")) for path in PACKS]
    with ZipFile(source) as archive:
        if archive.testzip() is not None:
            raise ValueError("源码 ZIP 损坏")
        actual_version = version_from_source(archive.read(prefix + "_version.py").decode())
        if actual_version != version:
            raise ValueError(f"源码 ZIP 的 Host 版本 {actual_version} 不一致")
        if [json.loads(archive.read(prefix + path)) for path in PACKS] != expected:
            raise ValueError("源码 ZIP 的 manifest 与发版提交不一致")
    with ZipFile(addon) as archive:
        if archive.testzip() is not None:
            raise ValueError("mcaddon 损坏")
        manifests = packed_manifests(archive)
        if len(manifests) != len(expected) or any(manifests.count(item) != 1 for item in expected):
            raise ValueError("mcaddon 的行为包或资源包 manifest 与发版提交不一致")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    notes = commands.add_parser("notes")
    notes.add_argument("tag")
    notes.add_argument("repository_url")
    notes.add_argument("published_tags", type=Path)
    notes.add_argument("output", type=Path)
    verify = commands.add_parser("verify")
    verify.add_argument("version")
    verify.add_argument("source", type=Path)
    verify.add_argument("addon", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "notes":
            content = release_notes(
                args.tag, args.repository_url, args.published_tags.read_text().splitlines()
            )
            args.output.write_text(content, encoding="utf-8")
        else:
            verify_assets(args.version, args.source, args.addon)
    except (ValueError, KeyError, OSError) as exc:
        parser.exit(1, f"发版校验失败：{exc}\n")


if __name__ == "__main__":
    main()
