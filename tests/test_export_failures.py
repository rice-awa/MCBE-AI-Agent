"""失败路径：结构化错误码，且不留下半成品目录或 ``export_meta.json``。"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from services.agent.export.models import ExportErrorCode
from services.agent.export.service import (
    ExportConfigurationError,
    WorkspaceExporter,
)


async def _export(exporter: WorkspaceExporter):
    exporter.ensure_output_root()
    return await exporter.export(
        connection_id=uuid4(),
        player_name="Admin",
        is_admin=True,
        mode="runtime",
    )


def _assert_no_partial_output(exporter: WorkspaceExporter) -> None:
    assert exporter.output_root.is_dir()
    assert list(exporter.output_root.iterdir()) == []


@pytest.mark.asyncio
async def test_compile_failure_returns_diagnostics_and_no_directory(
    make_exporter, esbuild_mode
) -> None:
    esbuild_mode("fail")
    exporter = make_exporter()

    outcome = await _export(exporter)

    assert outcome.ok is False
    assert outcome.status == "failed"
    assert outcome.reason is ExportErrorCode.COMPILE_FAILED
    [diagnostic] = outcome.diagnostics
    assert diagnostic.file == "src/main.ts"
    assert diagnostic.line == 3
    assert diagnostic.column == 5
    assert "Expected" in diagnostic.message

    tool_result = outcome.as_tool_result()
    assert tool_result["ok"] is False
    assert tool_result["diagnostics"][0]["file"] == "src/main.ts"
    _assert_no_partial_output(exporter)


@pytest.mark.asyncio
async def test_compile_timeout_leaves_no_directory(
    make_exporter, esbuild_mode
) -> None:
    esbuild_mode("timeout")
    exporter = make_exporter(compile_timeout_seconds=0.2)

    outcome = await _export(exporter)

    assert outcome.reason is ExportErrorCode.COMPILE_TIMEOUT
    _assert_no_partial_output(exporter)


@pytest.mark.asyncio
async def test_third_party_import_is_rejected_before_esbuild(
    make_exporter, third_party_workspace: Path
) -> None:
    exporter = make_exporter(root=third_party_workspace)

    outcome = await _export(exporter)

    assert outcome.reason is ExportErrorCode.THIRD_PARTY_IMPORT
    assert "lodash" in outcome.message
    _assert_no_partial_output(exporter)


@pytest.mark.asyncio
async def test_size_limit_removes_staged_payload(make_exporter) -> None:
    exporter = make_exporter(max_export_bytes=1)

    outcome = await _export(exporter)

    assert outcome.reason is ExportErrorCode.SIZE_EXCEEDED
    _assert_no_partial_output(exporter)


def test_incomplete_templates_fail_before_serving(
    make_exporter, templates_copy: Path
) -> None:
    (templates_copy / "dev" / "tsconfig.json").unlink()

    with pytest.raises(ExportConfigurationError, match="tsconfig.json"):
        make_exporter(template_dir=templates_copy)


@pytest.mark.asyncio
async def test_missing_entry_is_rejected_without_touching_output(
    make_exporter, workspace_root: Path
) -> None:
    (workspace_root / "src" / "main.ts").unlink()
    exporter = make_exporter()

    outcome = await exporter.export(
        connection_id=uuid4(),
        player_name="Admin",
        is_admin=True,
        mode="runtime",
    )

    assert outcome.reason is ExportErrorCode.INVALID_PARAMS
    # 参数错误在 ensure_output_root 之前返回，连产物根目录都不创建。
    assert not exporter.output_root.exists()
