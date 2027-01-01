"""工作区发布与导出使用同一份源码；编译期间不占用发布边界。"""

import asyncio
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from config.settings import Settings
from services.agent.export import service
from services.agent.export.models import ExportErrorCode
from services.agent.workspace import build_workspace


@pytest.mark.parametrize("case", ["success", "cancel", "failure"])
async def test_publish_during_compile(
    make_exporter: Any, workspace_root: Path, monkeypatch: pytest.MonkeyPatch, case: str,
) -> None:
    runtime = build_workspace(Settings.model_validate({"agent": {"workspace": {
        "enabled": True, "root_dir": str(workspace_root),
    }}}))
    assert runtime is not None
    exporter = make_exporter(snapshot=runtime.snapshot)
    original = service.compile_workspace
    compiling, resume = asyncio.Event(), asyncio.Event()
    entry = "src/snake.ts"
    alice, bob = runtime.new_draft(allows=lambda *nodes: True), runtime.new_draft(allows=lambda *nodes: True)
    await alice.write_bytes(entry, b'console.log("first");')

    async def blocked(*args: Any, **kwargs: Any) -> Any:
        compiling.set()
        await resume.wait()
        if case == "failure":
            raise OSError("compile failed")
        return await original(*args, **kwargs)

    monkeypatch.setattr(service, "compile_workspace", blocked)
    task = asyncio.create_task(exporter.export(
        connection_id=uuid4(), player_name="Alice", allows=lambda *nodes: True, entry=entry, draft=alice,
    ))
    try:
        await asyncio.wait_for(compiling.wait(), timeout=5)
        assert not alice.pending
        assert b"first" in await bob.read_bytes(entry)
        await bob.write_bytes(entry, b'console.log("second");')
        await asyncio.wait_for(bob.publish(), timeout=5)
        assert b"second" in (workspace_root / entry).read_bytes()
        if case == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            resume.set()
            outcome = await task
            assert outcome.source_published
            if case == "success":
                assert outcome.ok
                js = next(Path(outcome.export_dir).rglob("main.js")).read_text()
                assert "first" in js and "second" not in js
                return
            assert outcome.reason == ExportErrorCode.IO_ERROR
        assert not list(exporter.output_root.glob("*"))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
