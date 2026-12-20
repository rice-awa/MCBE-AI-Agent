"""失败路径：结构化错误码，且不留下半成品目录或 ``export_meta.json``。"""

from __future__ import annotations

import asyncio
import errno
import json
import shutil
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from services.agent.export import service as export_service
from services.agent.export.compiler import compile_workspace
from services.agent.export.models import ExportErrorCode
from services.agent.export.service import (
    ExportConfigurationError,
    WorkspaceExporter,
)
from services.agent.tools.export import export_workspace
from services.agent.workspace_lock import WorkspaceLock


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
async def test_export_renews_and_preserves_callers_workspace_lease(
    make_exporter,
) -> None:
    lock = WorkspaceLock(300)
    request_id = "response-1"
    acquired = await lock.acquire("Admin", request_id=request_id)
    assert acquired.acquired is True
    lease_token = acquired.state.lease_token
    assert lease_token is not None
    exporter = make_exporter(lock=lock)
    exporter.ensure_output_root()

    outcome = await exporter.export(
        connection_id=uuid4(),
        player_name="Admin",
        is_admin=True,
        mode="runtime",
        lease_token=lease_token,
        request_id=request_id,
    )

    assert outcome.ok is True
    assert await lock.held_by("Admin", lease_token, request_id)
    assert (await lock.status()).request_id == request_id


@pytest.mark.asyncio
async def test_export_does_not_renew_another_request_lease(make_exporter) -> None:
    lock = WorkspaceLock(300)
    acquired = await lock.acquire("Admin", request_id="response-old")
    exporter = make_exporter(lock=lock)

    outcome = await exporter.export(
        connection_id=uuid4(),
        player_name="Admin",
        is_admin=True,
        mode="runtime",
        lease_token=acquired.state.lease_token,
        request_id="response-new",
    )

    assert outcome.reason is ExportErrorCode.BUSY
    assert (await lock.status()).request_id == "response-old"


@pytest.mark.asyncio
async def test_export_releases_its_own_workspace_lease(make_exporter) -> None:
    lock = WorkspaceLock(300)
    exporter = make_exporter(lock=lock)
    exporter.ensure_output_root()

    outcome = await exporter.export(
        connection_id=uuid4(),
        player_name="Admin",
        is_admin=True,
        mode="runtime",
    )

    assert outcome.ok is True
    assert (await lock.status()).held is False


@pytest.mark.asyncio
async def test_export_compiles_and_copies_from_workspace_snapshot(
    make_exporter, workspace_root: Path, tmp_path: Path
) -> None:
    snapshot_root = tmp_path / "snapshot"
    shutil.copytree(workspace_root, snapshot_root)
    (snapshot_root / "src" / "main.ts").write_text(
        'export const marker = "SNAPSHOT_SOURCE";\n', encoding="utf-8"
    )
    snapshot_lifecycle: list[str] = []

    @contextmanager
    def snapshot():
        snapshot_lifecycle.append("enter")
        try:
            yield snapshot_root
        finally:
            snapshot_lifecycle.append("exit")

    exporter = make_exporter(snapshot=snapshot)
    exporter.ensure_output_root()
    outcome = await _export(exporter)

    assert outcome.ok is True
    assert snapshot_lifecycle == ["enter", "exit"]
    meta = json.loads(
        (Path(outcome.export_dir) / "export_meta.json").read_text(
            encoding="utf-8"
        )
    )
    artifact = (
        Path(outcome.export_dir)
        / "payload"
        / "behavior_packs"
        / meta["pack_name"]
        / "scripts"
        / "main.js"
    )
    assert b"SNAPSHOT_SOURCE" in artifact.read_bytes()


@pytest.mark.asyncio
async def test_size_limit_removes_staged_payload(make_exporter) -> None:
    exporter = make_exporter(max_export_bytes=1)

    outcome = await _export(exporter)

    assert outcome.reason is ExportErrorCode.SIZE_EXCEEDED
    _assert_no_partial_output(exporter)


@pytest.mark.asyncio
async def test_size_limit_removes_fresh_compile_cache(
    make_exporter, workspace_root: Path
) -> None:
    exporter = make_exporter(max_export_bytes=1)

    outcome = await _export(exporter)

    assert outcome.reason is ExportErrorCode.SIZE_EXCEEDED
    build = workspace_root / "build"
    assert not build.exists() or list(build.iterdir()) == []


@pytest.mark.asyncio
async def test_size_limit_keeps_existing_compile_cache(
    make_exporter, workspace_root: Path, fake_esbuild: str
) -> None:
    artifact = await compile_workspace(
        workspace_root,
        "src/main.ts",
        esbuild_path=fake_esbuild,
        timeout_seconds=5,
    )
    exporter = make_exporter(max_export_bytes=1)

    outcome = await _export(exporter)

    assert outcome.reason is ExportErrorCode.SIZE_EXCEEDED
    assert (
        workspace_root / "build" / artifact.compile_hash / "main.js"
    ).is_file()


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


@pytest.mark.asyncio
async def test_dest_exists_keeps_the_existing_directory(
    make_exporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    exporter = make_exporter()
    exporter.ensure_output_root()
    fixed = "20260101-000000-abcd"
    monkeypatch.setattr(
        WorkspaceExporter, "_new_export_id", lambda self: fixed
    )
    existing = exporter.output_root / fixed
    existing.mkdir()

    outcome = await _export(exporter)

    assert outcome.reason is ExportErrorCode.DEST_EXISTS
    assert existing.is_dir()
    assert list(exporter.output_root.glob(".tmp-*")) == []


@pytest.mark.asyncio
async def test_disk_full_removes_staging(
    make_exporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    exporter = make_exporter()

    def _raise_enospc(*args: object, **kwargs: object) -> str:
        raise OSError(errno.ENOSPC, "no space left on device")

    monkeypatch.setattr(
        export_service, "build_runtime_payload", _raise_enospc
    )

    outcome = await _export(exporter)

    assert outcome.reason is ExportErrorCode.DISK_FULL
    _assert_no_partial_output(exporter)


@pytest.mark.asyncio
async def test_invalid_manifest_removes_staging(
    make_exporter, templates_copy: Path
) -> None:
    manifest_template = (
        templates_copy / "runtime" / "behavior_packs" / "manifest.json.tmpl"
    )
    text = manifest_template.read_text(encoding="utf-8")
    manifest_template.write_text(
        text.replace('    "uuid": "{{UUID}}",\n', ""),
        encoding="utf-8",
    )
    exporter = make_exporter(template_dir=templates_copy)

    outcome = await _export(exporter)

    assert outcome.reason is ExportErrorCode.MANIFEST_INVALID
    _assert_no_partial_output(exporter)


@pytest.mark.asyncio
async def test_busy_when_lock_is_held_by_another_player(
    make_exporter,
) -> None:
    lock = WorkspaceLock(300)
    await lock.acquire("Other")
    exporter = make_exporter(lock=lock)
    try:
        outcome = await _export(exporter)
    finally:
        await lock.release("Other")

    assert outcome.reason is ExportErrorCode.BUSY
    _assert_no_partial_output(exporter)


@pytest.mark.asyncio
async def test_snapshot_creation_failure(make_exporter) -> None:
    @contextmanager
    def snapshot():
        raise OSError("cannot create snapshot")
        yield

    lock = WorkspaceLock(300)
    exporter = make_exporter(snapshot=snapshot, lock=lock)
    outcome = await _export(exporter)
    assert outcome.reason is ExportErrorCode.IO_ERROR
    assert "导出未开始" in outcome.message and not outcome.warnings
    assert not (await lock.status()).held
    _assert_no_partial_output(exporter)


@pytest.fixture
def broken_cleanup(workspace_root):
    @contextmanager
    def snapshot():
        yield workspace_root
        raise OSError("cannot clean up snapshot")

    return snapshot


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["runtime", "dev"])
async def test_snapshot_exit_preserves_export(make_exporter, broken_cleanup, mode) -> None:
    lock = WorkspaceLock(300)
    exporter = make_exporter(snapshot=broken_cleanup, lock=lock)
    if mode == "dev":
        exporter._compiler_path = lambda: None
    ctx = SimpleNamespace(deps=SimpleNamespace(
        export_service=exporter, is_admin=True, connection_id=uuid4(), player_name="Admin",
        workspace_lease_token=None, request_id="export",
    ))
    result = await export_workspace(ctx, mode=mode)
    assert result["ok"] and result["status"] == "exported"
    assert "导出未开始" not in str(result) and "重试" not in str(result)
    assert any("快照清理失败" in w for w in result["warnings"])
    if mode == "dev":
        assert any("未做编译校验" in w for w in result["warnings"])
    directory = Path(result["export_dir"])
    assert list(exporter.output_root.iterdir()) == [directory]
    for kind in ("behavior_packs", "resource_packs"):
        [manifest] = (directory / "payload").glob(f"**/{kind}/*/manifest.json")
        assert json.loads(manifest.read_text())["header"]["uuid"]
    assert not (await lock.status()).held


@pytest.mark.asyncio
async def test_snapshot_exit_preserves_failure(make_exporter, broken_cleanup, esbuild_mode) -> None:
    esbuild_mode("fail")
    exporter = make_exporter(snapshot=broken_cleanup)
    outcome = await _export(exporter)
    assert outcome.reason is ExportErrorCode.COMPILE_FAILED and outcome.diagnostics
    assert any("快照清理失败" in w for w in outcome.warnings)
    _assert_no_partial_output(exporter)


@pytest.mark.asyncio
async def test_snapshot_exit_preserves_cancellation(make_exporter, broken_cleanup, monkeypatch):
    async def cancel(*args, **kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(export_service, "compile_workspace", cancel)
    lock = WorkspaceLock(300)
    exporter = make_exporter(snapshot=broken_cleanup, lock=lock)
    with pytest.raises(asyncio.CancelledError):
        await _export(exporter)
    assert not (await lock.status()).held
    _assert_no_partial_output(exporter)
