"""编译时的租约续期、丢失与收尾。"""

import asyncio
from typing import Any
from uuid import uuid4

import pytest

from services.agent.export import service
from services.agent.export.models import ExportErrorCode
from services.agent.workspace_lock import WorkspaceLock


@pytest.mark.parametrize("case", ["auto", "borrow", "replace", "cancel", "failure"])
async def test_export_lease_during_compile(
    make_exporter: Any, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    now = 0.0
    lock = WorkspaceLock(0.12, clock=lambda: now)
    exporter = make_exporter(lock=lock)
    original = service.compile_workspace
    compiling, resume = asyncio.Event(), asyncio.Event()

    async def blocked(*args: Any, **kwargs: Any) -> Any:
        compiling.set()
        await resume.wait()
        if case == "failure":
            raise OSError("compile failed")
        return await original(*args, **kwargs)

    monkeypatch.setattr(service, "compile_workspace", blocked)
    token = None
    if case == "borrow":
        token = (await lock.acquire("Alice", request_id="a")).state.lease_token
    task = asyncio.create_task(exporter.export(
        connection_id=uuid4(), player_name="Alice", is_admin=True,
        mode="runtime", lease_token=token, request_id="a",
    ))
    try:
        await asyncio.wait_for(compiling.wait(), timeout=3)
        if case == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not (await lock.status()).held
        elif case == "failure":
            resume.set()
            assert (await task).reason == ExportErrorCode.IO_ERROR
            assert not (await lock.status()).held
        elif case == "replace":
            now += lock.lease_seconds
            successor = await lock.acquire("Alice", request_id="b")
            assert successor.acquired
            resume.set()
            assert (await task).reason == ExportErrorCode.BUSY
            assert await lock.status() == successor.state
        else:
            now += 0.08
            await asyncio.sleep(lock.lease_seconds)
            now += 0.08
            assert not (await lock.acquire("Bob")).acquired
            resume.set()
            assert (await task).ok
            assert (await lock.status()).lease_token == token
            return
        assert not list(exporter.output_root.glob("*"))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_export_cannot_reacquire_expired_token(make_exporter: Any) -> None:
    now = 0.0
    lock = WorkspaceLock(1, clock=lambda: now)
    old = await lock.acquire("Alice", request_id="a")
    now += 1
    result = await make_exporter(lock=lock).export(
        connection_id=uuid4(), player_name="Alice", is_admin=True,
        mode="runtime", lease_token=old.state.lease_token, request_id="a",
    )
    assert result.reason == ExportErrorCode.BUSY
    assert (await lock.status()).generation == old.state.generation
