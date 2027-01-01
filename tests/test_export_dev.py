"""开发模式：工程字段、源码拷贝、双包骨架与 esbuild 缺席降级。"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest

from services.agent.export.service import WorkspaceExporter


async def _export(exporter: WorkspaceExporter, **kwargs: object):
    exporter.ensure_output_root()
    return await exporter.export(
        connection_id=uuid4(),
        player_name="Admin",
        allows=lambda *nodes: True,
        mode="dev",
        **kwargs,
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
async def test_dev_scheduler_uses_native_system_without_host(
    make_exporter, workspace_root: Path
) -> None:
    (workspace_root / "src/main.ts").write_text(
        'import { ctx } from "@minecraft/agent";\nctx.after(3, () => {});',
        encoding="utf-8",
    )
    outcome = await _export(make_exporter(esbuild_path="missing-local-esbuild"))
    assert outcome.ok
    project = _project_root(outcome)
    config = json.loads((project / "tsconfig.json").read_text(encoding="utf-8"))
    assert config["compilerOptions"]["paths"]["@minecraft/agent"] == ["./agent.ts"]
    adapter = (project / "agent.ts").read_text(encoding="utf-8")
    assert 'import { system } from "@minecraft/server"' in adapter
    assert "__ctx" not in adapter
    assert "@minecraft/agent" not in (project / "package.json").read_text()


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
    assert package["scripts"]["build"] == "just-scripts build"
    assert {
        "lint",
        "build",
        "build:production",
        "local-deploy",
        "mcaddon",
        "mcaddon:production",
        "clean",
    } <= set(package["scripts"])
    assert {
        "@minecraft/core-build-tasks",
        "just-scripts",
        "typescript",
    } <= set(package["devDependencies"])
    assert package["dependencies"] == {"@minecraft/server": "2.8.0"}

    tsconfig = json.loads(
        (project / "tsconfig.json").read_text(encoding="utf-8")
    )
    assert tsconfig["compilerOptions"]["target"] == "ES2022"
    assert tsconfig["compilerOptions"]["strict"] is True
    assert tsconfig["include"] == ["scripts/src/main.ts"]

    pack_name = meta["pack_name"]
    build_config = (project / "just.config.ts").read_text(
        encoding="utf-8"
    )
    assert 'external: ["@minecraft/server", "@minecraft/server-ui"]' in build_config
    assert 'getOrThrowFromProcess("PROJECT_NAME")' in build_config
    assert '"./scripts/src/main.ts"' in build_config
    assert 'require("./resolution.cjs")' in build_config
    assert 'task("mcaddon", series("clean-local", "build", "createMcaddonFile"))' in build_config
    assert (project / "README.md").is_file()
    assert (project / ".vscode" / "launch.json").is_file()
    assert (project / ".env").read_text(encoding="utf-8").splitlines() == [
        f"PROJECT_NAME={pack_name}",
        "MINECRAFT_PRODUCT=Custom",
        "CUSTOM_DEPLOYMENT_PATH=./.minecraft-deployment",
    ]

    entry = project / "scripts" / "src" / "main.ts"
    assert entry.read_text(encoding="utf-8") == (
        workspace_root / "src" / "main.ts"
    ).read_text(encoding="utf-8")
    util = project / "scripts" / "src" / "util.ts"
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
    assert behavior_manifest["header"]["name"] == pack_name
    assert (
        behavior_manifest["header"]["description"]
        == "Exported from MCBE AI Agent workspace (development project)"
    )
    assert (
        project / "behavior_packs" / pack_name / "pack_icon.png"
    ).is_file()

    resource_manifest = json.loads(
        (
            project / "resource_packs" / pack_name / "manifest.json"
        ).read_text(encoding="utf-8")
    )
    assert resource_manifest["modules"][0]["type"] == "resources"
    assert resource_manifest["header"]["name"] == pack_name
    assert (
        resource_manifest["header"]["description"]
        == "Exported from MCBE AI Agent workspace (development project)"
    )
    assert (
        project / "resource_packs" / pack_name / "pack_icon.png"
    ).is_file()

    assert meta["mode"] == "dev"
    assert meta["compile"]["status"] == "ok"
    assert meta["compile"]["hash"] == outcome.compile_hash


@pytest.mark.asyncio
async def test_dev_export_preserves_cross_directory_imports(
    make_exporter, workspace_root: Path
) -> None:
    external = workspace_root / "players" / "A" / "a.ts"
    external.parent.mkdir(parents=True)
    external.write_text('export const label = "ENTRY_A";\n', encoding="utf-8")
    entry_source = workspace_root / "src" / "main.ts"
    entry_source.write_text(
        'import { label } from "../players/A/a";\nconsole.log(label);\n',
        encoding="utf-8",
    )

    outcome = await _export(make_exporter())

    assert outcome.ok is True
    project = _project_root(outcome)
    assert (project / "scripts" / "src" / "main.ts").read_text(
        encoding="utf-8"
    ) == entry_source.read_text(encoding="utf-8")
    assert (project / "scripts" / "players" / "A" / "a.ts").read_text(
        encoding="utf-8"
    ) == external.read_text(encoding="utf-8")
    assert "./scripts/src/main.ts" in (project / "just.config.ts").read_text(
        encoding="utf-8"
    )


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
    assert (_project_root(outcome) / "scripts" / "src" / "main.ts").is_file()


@pytest.mark.asyncio
async def test_name_and_description_reach_both_manifests(make_exporter) -> None:
    exporter = make_exporter()

    outcome = await _export(
        exporter,
        name="Clock Tower Controller",
        description="Adds a command-driven clock tower.",
    )

    pack_name = _meta(outcome)["pack_name"]
    project = _project_root(outcome)
    for relative in (
        f"behavior_packs/{pack_name}/manifest.json",
        f"resource_packs/{pack_name}/manifest.json",
    ):
        manifest = json.loads(
            (project / relative).read_text(encoding="utf-8")
        )
        assert manifest["header"]["name"] == "Clock Tower Controller"
        assert (
            manifest["header"]["description"]
            == "Adds a command-driven clock tower."
        )


@pytest.mark.asyncio
async def test_workspace_module_version_overrides_compat(
    make_exporter, workspace_root: Path
) -> None:
    (workspace_root / "package.json").write_text(
        json.dumps({"dependencies": {"@minecraft/server": "^2.9.1"}}),
        encoding="utf-8",
    )
    exporter = make_exporter()
    exporter.ensure_output_root()

    runtime = await exporter.export(
        connection_id=uuid4(),
        player_name="Admin",
        allows=lambda *nodes: True,
        mode="runtime",
    )
    dev = await exporter.export(
        connection_id=uuid4(),
        player_name="Admin",
        allows=lambda *nodes: True,
        mode="dev",
    )

    runtime_payload = Path(runtime.export_dir) / "payload"
    runtime_behavior = (
        runtime_payload
        / "behavior_packs"
        / _meta(runtime)["pack_name"]
        / "manifest.json"
    )
    runtime_resource = (
        runtime_payload
        / "resource_packs"
        / _meta(runtime)["pack_name"]
        / "manifest.json"
    )
    runtime_manifest = json.loads(
        runtime_behavior.read_text(encoding="utf-8")
    )
    runtime_resource_manifest = json.loads(
        runtime_resource.read_text(encoding="utf-8")
    )
    assert runtime_manifest["dependencies"] == [
        {"module_name": "@minecraft/server", "version": "2.9.1"},
        {
            "uuid": runtime_resource_manifest["header"]["uuid"],
            "version": runtime_resource_manifest["header"]["version"],
        },
    ]
    assert runtime_resource_manifest["dependencies"] == [
        {
            "uuid": runtime_manifest["header"]["uuid"],
            "version": runtime_manifest["header"]["version"],
        }
    ]

    project = _project_root(dev)
    package = json.loads(
        (project / "package.json").read_text(encoding="utf-8")
    )
    assert package["dependencies"] == {"@minecraft/server": "2.9.1"}
    behavior_manifest = json.loads(
        (
            project
            / "behavior_packs"
            / _meta(dev)["pack_name"]
            / "manifest.json"
        ).read_text(encoding="utf-8")
    )
    resource_manifest = json.loads(
        (
            project
            / "resource_packs"
            / _meta(dev)["pack_name"]
            / "manifest.json"
        ).read_text(encoding="utf-8")
    )
    assert behavior_manifest["dependencies"] == [
        {"module_name": "@minecraft/server", "version": "2.9.1"},
        {
            "uuid": resource_manifest["header"]["uuid"],
            "version": resource_manifest["header"]["version"],
        },
    ]
    assert resource_manifest["dependencies"] == [
        {
            "uuid": behavior_manifest["header"]["uuid"],
            "version": behavior_manifest["header"]["version"],
        }
    ]
