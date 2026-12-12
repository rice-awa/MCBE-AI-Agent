"""进度恢复故障注入：不依赖会话成功落盘、审计或网络。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest

from services.agent.progress import ProgressRun, ProgressStore
from services.agent.progress.guard import ProgressGuard
from services.agent.tools.todo import TodoStep, todo


async def _run(
    path: Path, prompt: str = "帮我建球场", world: str | None = "one",
    player: str = "Alice", conversation: str = "abc", admin: bool = True,
) -> ProgressRun:
    return await ProgressStore(path).bind(
        world_id=world, player_name=player, conversation_id=conversation,
        is_admin=admin, prompt=prompt,
    )


def _ctx(run: ProgressRun) -> Any:
    return SimpleNamespace(
        deps=SimpleNamespace(progress=run, request_id="turn", before_world_write=None)
    )


async def _call(run: ProgressRun, mock: AsyncMock, name: str, **kwargs: Any) -> Any:
    wrapped = SimpleNamespace(call_tool=mock)
    guard = ProgressGuard(wrapped=cast(Any, wrapped))
    return await guard.call_tool(name, kwargs, _ctx(run), cast(Any, None))


async def test_revision_conflict_isolation_and_late_result(tmp_path: Path) -> None:
    path = tmp_path / "p.sqlite"
    run = await _run(path)
    step = TodoStep("a", "建场", "in_progress")
    results = await asyncio.gather(*(todo(_ctx(run), "update", 0, [step]) for _ in range(2)))
    assert sum(r.get("status") == "conflict" for r in results) == 1
    assert all(r["revision"] == 1 for r in results)
    assert run.steer("改成先得 5 分。密码: secret-value")
    assert (await _run(path, player="Bob")).reminder() is None
    assert (await _run(path, world="two")).reminder() is None
    assert (await _run(path, conversation="other")).reminder() is None
    assert not (await (await _run(path, admin=False)).read())["ok"]
    resumed = await _run(path, "继续刚才的游戏")
    assert resumed.task.instructions == ["改成先得 5 分。"]
    assert not run.steer("旧任务不能回退")
    assert (await resumed.update(1, [{"id": "a", "title": "验证", "status": "done"}]))["ok"]
    await resumed.finish(success=True)
    assert not (await run.record({"id": "late", "state": "acknowledged"}))["ok"]
    assert (await _run(path)).reminder() is None


async def test_unknown_schedule_requires_matching_evidence(tmp_path: Path) -> None:
    path = tmp_path / "p.sqlite"
    run = await _run(path)
    write = AsyncMock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        await _call(run, write, "execute_js", deployment_id="ball", code="not-stored")
    assert b"not-stored" not in path.read_bytes()
    resumed = await _run(path, "接着做")
    assert len(resumed.task.pending()) == 1
    assert not (await _call(resumed, write, "run_workspace"))["ok"]
    entry = {
        "deployment_id": "ball", "turn_id": "old", "owner": "player:Alice",
        "last_success_tick": 20,
    }
    read = AsyncMock(return_value={"ok": True, "data": {"schedules": [entry]}})
    await _call(resumed, read, "list_js_subscriptions")
    assert resumed.task.pending()
    entry["turn_id"] = "turn"
    await _call(resumed, read, "list_js_subscriptions")
    assert not resumed.task.pending()
    assert not (await _call(
        resumed, write, "execute_js", deployment_id="ball", code="not-stored",
    ))["ok"]
    write.assert_awaited_once()


async def test_received_without_todo_and_checkpoint_failure(tmp_path: Path) -> None:
    path = tmp_path / "p.sqlite"
    run = await _run(path)
    write = AsyncMock(return_value={"ok": True, "status": "ok"})
    await _call(run, write, "run_command", command="setblock 1 2 3 stone")
    old = run.task.operations[0]
    for prompt in ("你好", "做到哪了？", "继续刚才的游戏"):
        current = await _run(path, prompt)
        assert current.task.operations == [old]
        assert not (await _call(
            current, write, "run_command", command="setblock 1 2 3 stone",
        ))["ok"]
    for blocked in (await _run(path / "invalid"), await _run(path, world=None)):
        assert not (await _call(blocked, write, "execute_js"))["ok"]
    write.assert_awaited_once()


async def test_not_sent_and_reread_file(tmp_path: Path) -> None:
    path = tmp_path / "p.sqlite"
    run = await _run(path)
    compile_error = AsyncMock(return_value={"ok": False, "run_status": "not_started"})
    await _call(run, compile_error, "run_workspace")
    assert run.task.operations[0]["state"] == "not_sent"
    write = AsyncMock(return_value="Wrote file. [hash:deadbeef]")
    await _call(run, write, "write_file", path="main.ts", content="old")
    resumed = await _run(path, "继续")
    assert resumed.task.operations[-1]["version"] == "deadbeef"
    assert not (await _call(resumed, write, "write_file", path="main.ts", content="new"))["ok"]
    await _call(resumed, AsyncMock(return_value="old"), "read_file", path="main.ts")
    await _call(resumed, write, "write_file", path="main.ts", content="new")
    assert write.await_count == 2
