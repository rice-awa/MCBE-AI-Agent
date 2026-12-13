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
        deps=SimpleNamespace(
            progress=run, request_id="turn", before_world_write=None,
            is_admin=True, workspace_lock=object(), workspace_runtime=SimpleNamespace(
                compile_execution_target=AsyncMock(return_value=SimpleNamespace(code=None,
                    reason="COMPILE_FAILED", diagnostics=[]))
            ),
        )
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
        "last_success_tick": 20, "kind": "every", "status": "running",
        "request_id": resumed.task.pending()[0]["execution_id"],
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
    compile_error.assert_not_awaited()
    write = AsyncMock(return_value="Wrote file. [hash:deadbeef]")
    await _call(run, write, "write_file", path="main.ts", content="old")
    resumed = await _run(path, "继续")
    assert resumed.task.operations[-1]["version"] == "deadbeef"
    assert not (await _call(resumed, write, "write_file", path="main.ts", content="new"))["ok"]
    await _call(resumed, AsyncMock(return_value="old"), "read_file", path="main.ts")
    await _call(resumed, write, "write_file", path="main.ts", content="new")
    assert write.await_count == 2


@pytest.mark.parametrize("status", ["unavailable", "failed"])
async def test_explicit_command_failure_allows_correction(tmp_path: Path, status: str) -> None:
    run = await _run(tmp_path / "p.sqlite")
    failure = AsyncMock(return_value={"ok": False, "status": status})
    await _call(run, failure, "run_command", command="bad command")
    assert not run.task.pending()
    corrected = AsyncMock(return_value={"ok": True})
    await _call(run, corrected, "run_command", command="setblock 1 2 3 stone")
    corrected.assert_awaited_once()
    await run.finish(success=True)
    assert not (await _run(run.store.path, "搭个新场地")).restored


async def test_partial_command_cannot_be_replayed_after_unrelated_read(tmp_path: Path) -> None:
    path = tmp_path / "p.sqlite"
    run = await _run(path)
    failure = AsyncMock(return_value={"ok": False, "status": "failed", "success_count": 1})
    await _call(run, failure, "run_command", command="fill 1 2 3 4 5 6 stone")
    await run.finish(success=True)
    resumed = await _run(path, "继续")
    assert resumed.task.pending()[0]["state"] == "partial"
    await _call(resumed, AsyncMock(return_value={"ok": True}), "get_player_snapshot")
    blocked = await _call(resumed, failure, "execute_js", code="return 1")
    assert blocked["status"] == "blocked"
    failure.assert_awaited_once()


@pytest.mark.parametrize("text", [
    "先不要再继续施工，告诉我还剩什么", "你觉得应该继续吗？", "别再接着做了",
    "我没让你继续", "继续会发生什么？", "Can we continue?", "do not resume",
])
async def test_negation_or_question_cannot_resume_after_a_snapshot(
    tmp_path: Path, text: str,
) -> None:
    path = tmp_path / "p.sqlite"
    run = await _run(path)
    writer = AsyncMock(return_value={"ok": True})
    await _call(run, writer, "run_command", command="say hi")
    resumed = await _run(path, text)
    assert not resumed.resume
    await _call(resumed, AsyncMock(return_value={"ok": True}), "get_player_snapshot")
    assert not (await _call(resumed, writer, "run_command", command="say bye"))["ok"]
    assert not (await resumed.update(0, [{"id": "a", "title": "x", "status": "done"}]))["ok"]
    writer.assert_awaited_once()


async def test_registered_without_plan_can_resume_and_finish(tmp_path: Path) -> None:
    path = tmp_path / "p.sqlite"
    run = await _run(path)
    writer = AsyncMock(return_value={"ok": True, "execution_phase": "registered"})
    await _call(run, writer, "execute_js", deployment_id="ball", code="v1")
    await run.finish(success=True)
    resumed = await _run(path, "请继续验证")
    assert resumed.restored and resumed.resume
    assert resumed.task.goal == run.task.goal
    assert (await resumed.update(0, [{"id": "a", "title": "已验证", "status": "done"}]))["ok"]
    await resumed.finish(success=True)
    assert not (await _run(path, "另建一个场地")).restored


async def test_only_current_execution_running_tick_can_resolve_lost_receipt(tmp_path: Path) -> None:
    path = tmp_path / "p.sqlite"
    run = await _run(path)
    writer = AsyncMock(side_effect=[{"ok": True}, {"ok": False, "status": "unknown"}])
    for code in ("v1", "v2"):
        await _call(run, writer, "execute_js", deployment_id="ball", code=code)
    resumed = await _run(path, "继续")
    old, current = resumed.task.operations
    assert old["execution_id"] != current["execution_id"]
    entry = {
        "owner": "player:Alice", "turn_id": "turn", "deployment_id": "ball",
        "request_id": current["execution_id"], "last_success_tick": 11,
        "kind": "every", "status": "running",
    }
    for mismatch in (
        {"request_id": old["execution_id"]}, {"status": "completed"}, {"status": "stopped"},
        {"status": "failed"}, {"error": "stopped"}, {"kind": "after"}, {"kind": "batch"},
        {"owner": "player:Bob"}, {"deployment_id": "other"}, {"last_success_tick": None},
    ):
        read = AsyncMock(return_value={"ok": True, "data": {"schedules": [{**entry, **mismatch}]}})
        await _call(resumed, read, "list_js_subscriptions")
        assert resumed.task.pending() == [current]
    read = AsyncMock(return_value={"ok": True, "data": {"schedules": [entry]}})
    await _call(resumed, read, "list_js_subscriptions")
    assert not resumed.task.pending()
    assert resumed.task.operations[-1]["state"] == "observed_running"


async def test_failed_steer_persistence_stops_dispatch(tmp_path: Path) -> None:
    run = await _run(tmp_path / "p.sqlite")
    ctx = _ctx(run)
    ctx.deps.steering = SimpleNamespace(flush=AsyncMock(return_value=False))
    writer = AsyncMock()
    guard = ProgressGuard(wrapped=cast(Any, SimpleNamespace(call_tool=writer)))
    result = await guard.call_tool("run_command", {"command": "say hi"}, ctx, cast(Any, None))
    assert result["status"] == "blocked"
    writer.assert_not_awaited()
    assert run.task.operations[-1]["state"] == "not_sent"
