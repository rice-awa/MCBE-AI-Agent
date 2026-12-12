"""纯使用模式：目录结构、manifest 字段、uuid 与可选能力。"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest

from services.agent.export.service import WorkspaceExporter
from services.agent.export.templates import is_v4_uuid


async def _export(
    exporter: WorkspaceExporter, mode: str = "runtime"
):
    exporter.ensure_output_root()
    return await exporter.export(
        connection_id=uuid4(),
        player_name="Admin",
        is_admin=True,
        mode=mode,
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
    assert meta["file_count"] == outcome.file_count == 3
    assert meta["bytes"] == outcome.bytes

    pack_root = export_dir / "payload" / meta["pack_name"]
    script = pack_root / "scripts" / "main.js"
    assert script.is_file()
    assert meta["compile"]["bytes"] == script.stat().st_size
    assert (pack_root / "pack_icon.png").is_file()

    manifest = json.loads(
        (pack_root / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["format_version"] == 2
    assert manifest["header"]["name"] == meta["pack_name"]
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
    assert manifest["dependencies"] == [
        {"module_name": "@minecraft/server", "version": "2.8.0"}
    ]
    assert "capabilities" not in manifest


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
    pack_root = export_dir / "payload" / _meta(export_dir)["pack_name"]
    assert not (pack_root / "pack_icon.png").exists()
    assert outcome.file_count == 2
