"""开发模式：工程字段、源码拷贝、双包骨架与 esbuild 缺席降级。"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest

from services.agent.export.service import WorkspaceExporter


async def _export(exporter: WorkspaceExporter):
    exporter.ensure_output_root()
    return await exporter.export(
        connection_id=uuid4(),
        player_name="Admin",
        is_admin=True,
        mode="dev",
    )


def _meta(outcome) -> dict[str, object]:
    return json.loads(
        (Path(outcome.export_dir) / "export_meta.json").read_text(
            encoding="utf-8"
        )
    )


def _project_root(outcome) -> Path:
    return Path(outcome.export_dir) / "payload" / _meta(outcome)["pack_name"]


@pytest.mark.asyncio
async def test_dev_export_contains_buildable_project(
    make_exporter, workspace_root: Path
) -> None:
    exporter = make_exporter()

    outcome = await _export(exporter)

    assert outcome.ok is True
    assert outcome.mode == "dev"
    meta = _meta(outcome)
    assert meta["pack_name"] == f"mcbe-ai-export-{outcome.export_id}-dev"
    project = _project_root(outcome)
    assert project.name == meta["pack_name"]

    package = json.loads(
        (project / "package.json").read_text(encoding="utf-8")
    )
    assert package["private"] is True
    assert package["type"] == "module"
    assert package["scripts"]["build"] == "node esbuild.config.mjs"
    assert {"esbuild", "typescript"} <= set(package["devDependencies"])
    assert package["dependencies"] == {"@minecraft/server": "2.8.0"}

    tsconfig = json.loads(
        (project / "tsconfig.json").read_text(encoding="utf-8")
    )
    assert tsconfig["compilerOptions"]["target"] == "ES2022"
    assert tsconfig["compilerOptions"]["strict"] is True
    assert tsconfig["include"] == ["scripts/**/*.ts"]

    pack_name = meta["pack_name"]
    esbuild_config = (project / "esbuild.config.mjs").read_text(
        encoding="utf-8"
    )
    assert "external: [\"@minecraft/*\"]" in esbuild_config
    assert pack_name in esbuild_config
    assert "scripts/main.ts" in esbuild_config

    entry = project / "scripts" / "main.ts"
    assert entry.read_text(encoding="utf-8") == (
        workspace_root / "src" / "main.ts"
    ).read_text(encoding="utf-8")
    util = project / "scripts" / "util.ts"
    assert util.read_text(encoding="utf-8") == (
        workspace_root / "src" / "util.ts"
    ).read_text(encoding="utf-8")

    behavior_manifest = json.loads(
        (
            project / "behavior_packs" / pack_name / "manifest.json"
        ).read_text(encoding="utf-8")
    )
    assert behavior_manifest["modules"][0]["type"] == "script"
    assert behavior_manifest["modules"][0]["entry"] == "scripts/main.js"
    assert (
        project / "behavior_packs" / pack_name / "pack_icon.png"
    ).is_file()

    resource_manifest = json.loads(
        (
            project / "resource_packs" / pack_name / "manifest.json"
        ).read_text(encoding="utf-8")
    )
    assert resource_manifest["modules"][0]["type"] == "resources"
    assert (
        project / "resource_packs" / pack_name / "pack_icon.png"
    ).is_file()

    assert meta["mode"] == "dev"
    assert meta["compile"]["status"] == "ok"
    assert meta["compile"]["hash"] == outcome.compile_hash


@pytest.mark.asyncio
async def test_dev_export_succeeds_without_esbuild(make_exporter) -> None:
    exporter = make_exporter(esbuild_path="definitely-not-installed-esbuild")

    outcome = await _export(exporter)

    assert outcome.ok is True
    assert outcome.status == "exported"
    assert outcome.compile_hash is None
    assert any("esbuild" in warning for warning in outcome.warnings)

    meta = _meta(outcome)
    assert meta["compile"] == {"status": "unavailable", "hash": None, "bytes": 0}
    assert meta["compile_hash"] is None
    assert (_project_root(outcome) / "scripts" / "main.ts").is_file()
