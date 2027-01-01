"""进度恢复故障注入：不依赖会话成功落盘、审计或网络。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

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
        capabilities=lambda: frozenset({"mcai.script"}) if admin else frozenset(), prompt=prompt,
    )


def _ctx(run: ProgressRun) -> Any:
    return SimpleNamespace(
        tool_call_id="test",
        deps=SimpleNamespace(
            tool_timings={}, progress=run, request_id="turn", notify_execution=None,
            allows=lambda *nodes: True, tool_enabled=lambda name: True, workspace_persist_allowed=True,
            workspace_draft=None, workspace_runtime=SimpleNamespace(
                compile_execution_target=AsyncMock(return_value=SimpleNamespace(code=None, preflight={},
                    reason="COMPILE_FAILED", diagnostics=[]))
            ),
        )
    )


async def _call(run: ProgressRun, mock: AsyncMock, name: str, **kwargs: Any) -> Any:
    wrapped = SimpleNamespace(call_tool=mock)
    guard = ProgressGuard(wrapped=cast(Any, wrapped))
    return await guard.call_tool(name, kwargs, _ctx(run), cast(Any, None))


@pytest.mark.parametrize("marker", ["#login ", "#LOGIN=", "#登录 ", "#登录：", "#login＝", "＃登录 "])
async def test_progress_excludes_login_arguments(tmp_path: Path, marker: str) -> None:
    path = tmp_path / "p.sqlite"
    run = await _run(path, f"造桥 {marker}abc@ai tail")
    assert run.steer(f"改成木桥 @ai {marker}abc@ai tail")
    restored = await _run(path)
    assert restored.task.goal == "造桥"
    assert restored.task.instructions == ["改成木桥 @ai"]
    assert b"abc@ai" not in path.read_bytes()


async def test_revision_conflict_isolation_and_late_result(tmp_path: Path) -> None:
    path = tmp_path / "p.sqlite"
    run = await _run(path)
    step = TodoStep("a", "建场", "in_progress")
    results = await asyncio.gather(*(todo(_ctx(run), "update", 0, [step]) for _ in range(2)))
    assert sum(r.get("status") == "conflict" for r in results) == 1
    assert all(r["revision"] == 1 for r in results)
    assert run.steer("改成先得 5 分。密码: secret-value")
    for other in (
        await _run(path, player="Bob"), await _run(path, world="two"),
        await _run(path, conversation="other"),
    ):
        assert not other.restored
        view = await other.read()
        assert view["instructions"] == [] and view["steps"] == [] and view["revision"] == 0
    assert not (await (await _run(path, admin=False)).read())["ok"]
    resumed = await _run(path, "继续刚才的游戏")
    assert resumed.task.instructions == ["改成先得 5 分。"]
    assert not run.steer("旧任务不能回退")
    assert (await resumed.update(1, [{"id": "a", "title": "验证", "status": "done"}]))["ok"]
    await resumed.finish(success=True)
    assert not (await run.record({"id": "late", "state": "acknowledged"}))["ok"]
    assert not (await _run(path)).restored


async def test_unknown_schedule_requires_matching_evidence(tmp_path: Path) -> None:
    path = tmp_path / "p.sqlite"
    run = await _run(path)
    write = AsyncMock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        await _call(run, write, "execute_js", deployment_id="ball", code="not-stored")
    assert b"not-stored" not in path.read_bytes()
    assert await run.finish(success=False) is None
    resumed = await _run(path, "接着做")
    assert len(resumed.task.pending()) == 1
    assert (await _call(resumed, write, "run_workspace"))["reason"] == "COMPILE_FAILED"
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
    write.assert_awaited_once()
    retry = AsyncMock(return_value={"ok": True})
    await _call(resumed, retry, "execute_js", deployment_id="ball", code="not-stored")
    retry.assert_awaited_once()
    assert resumed.task.operations[-1]["execution_id"] != entry["request_id"]


async def test_restore_does_not_replay_or_restrict_model_requests(tmp_path: Path) -> None:
    path = tmp_path / "p.sqlite"
    run = await _run(path)
    write = AsyncMock(return_value={"ok": True, "status": "ok"})
    command = "setblock 1 2 3 stone"
    await _call(run, write, "run_command", command=command)
    old = run.task.operations[0]
    for prompt in ("你好", "做到哪了？", "继续刚才的游戏"):
        current = await _run(path, prompt)
        assert current.task.operations == [old]
        write.assert_awaited_once()
    assert (await _call(current, write, "run_command", command=command))["ok"]
    assert write.await_count == 2
    assert current.task.operations[1]["id"] != old["id"]


async def test_unbound_scope_blocks_only_progress(tmp_path: Path) -> None:
    path = tmp_path / "p.sqlite"
    bound = await _run(path)
    assert bound.steer("建场")
    for run in (await _run(path / "invalid"), await _run(path, world=None)):
        assert not run.restored
        assert not (await todo(_ctx(run)))["ok"]
        assert not (await todo(_ctx(run), "update", 0, [TodoStep("a", "写", "done")]))["ok"]
        assert not run.steer("换成五分")
        write = AsyncMock(return_value={"ok": True, "status": "executed"})
        assert (await _call(run, write, "execute_js"))["ok"]
        write.assert_awaited_once()
        assert await run.finish(success=False) == "进度保存失败。"
    assert (await _run(path)).task.instructions == ["建场"]


@pytest.mark.parametrize("stage", ["intent", "receipt"])
@pytest.mark.parametrize("ok", [True, False])
async def test_persistence_failure_never_replaces_tool_result(
    tmp_path: Path, stage: str, ok: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "p.sqlite"
    run = await _run(path)
    logger = Mock()
    monkeypatch.setattr("services.agent.progress.store.logger", logger)
    if stage == "intent":
        run.store.path = path / "invalid"
    receipt = {"ok": True, "status": "executed"} if ok else {
        "ok": False, "status": "unknown", "reason": "TIMEOUT", "side_effects": "possible",
    }

    async def execute(*args: Any) -> dict[str, object]:
        run.store.path = path / "invalid"
        return receipt

    write = AsyncMock(side_effect=execute)
    result = await _call(run, write, "execute_js", code="private-source")
    assert result is receipt
    write.assert_awaited_once()
    assert await run.finish(success=ok) == "进度保存失败。"
    assert not (await run.read())["ok"]
    log = logger.warning.call_args_list[-1]
    assert log.args == ("checkpoint_record_failed",)
    assert log.kwargs["stage"] == stage and log.kwargs["response_id"] == "turn"
    assert "private-source" not in str(logger.mock_calls)
    restored = await _run(path)
    assert [op["state"] for op in restored.task.operations] == (
        ["unknown"] if stage == "receipt" else []
    )


@pytest.mark.parametrize("stage", ["intent", "receipt"])
async def test_cancellation_during_persistence_propagates(
    tmp_path: Path, stage: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = await _run(tmp_path / "p.sqlite")
    write = AsyncMock(return_value={"ok": True})
    outcomes = [{"ok": True}] if stage == "receipt" else []
    record = AsyncMock(side_effect=[*outcomes, asyncio.CancelledError()])
    monkeypatch.setattr(run, "record", record)
    with pytest.raises(asyncio.CancelledError):
        await _call(run, write, "execute_js")
    assert write.await_count == int(stage == "receipt")
    assert run.execution_id == "" and not run.record_failed


async def test_not_sent_and_file_update_without_forced_reread(tmp_path: Path) -> None:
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
    write.return_value = {"ok": True, "status": "draft_saved", "result": "Wrote file. [hash:cafe]"}
    await _call(resumed, write, "write_file", path="main.ts", content="new")
    assert resumed.task.operations[-1]["version"] == "cafe"
    assert resumed.task.operations[-1]["status"] == "draft_saved"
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


async def test_partial_command_survives_cross_channel_success(tmp_path: Path) -> None:
    path = tmp_path / "p.sqlite"
    run = await _run(path)
    failure = AsyncMock(return_value={"ok": False, "status": "failed", "success_count": 1})
    await _call(run, failure, "run_command", command="fill 1 2 3 4 5 6 stone")
    await run.finish(success=True)
    resumed = await _run(path, "继续")
    assert resumed.task.pending()[0]["state"] == "partial"
    await _call(resumed, AsyncMock(return_value={"ok": True}), "get_player_snapshot")
    alternative = AsyncMock(return_value={"ok": True, "status": "executed"})
    assert (await _call(resumed, alternative, "execute_js", code="return 1"))["ok"]
    failure.assert_awaited_once()
    alternative.assert_awaited_once()
    await resumed.finish(success=True)
    assert [op["state"] for op in (await _run(path)).task.operations] == [
        "partial", "acknowledged",
    ]


@pytest.mark.parametrize("state", ["unknown", "partial"])
async def test_legacy_pending_receipt_and_optional_plan(tmp_path: Path, state: str) -> None:
    path = tmp_path / "p.sqlite"
    run = await _run(path)
    legacy = {
        "id": "old", "tool": "execute_js", "state": state, "signature": "private-signature",
        "target": "", "turn_id": "old-turn",
    }
    assert (await run.record(legacy))["ok"]
    resumed = await _run(path, "进度如何？")
    assert resumed.task.pending() == [legacy]
    assert "private-signature" not in str(await resumed.read())
    step = TodoStep("a", "核对范围", "in_progress")
    assert (await todo(_ctx(resumed), "update", 0, [step]))["ok"]
    conflict = await todo(_ctx(resumed), "update", 0, [step])
    assert conflict["status"] == "conflict"
    writer = AsyncMock(return_value={"ok": True})
    await _call(resumed, writer, "execute_js", code="return 1")
    writer.assert_awaited_once()
    await resumed.finish(success=True)
    restored = await _run(path, "你好")
    assert restored.task.pending() == [legacy]
    assert restored.task.steps[0]["title"] == "核对范围"
    assert restored.task.operations[-1]["state"] == "acknowledged"


async def test_registered_without_plan_can_resume_and_finish(tmp_path: Path) -> None:
    path = tmp_path / "p.sqlite"
    run = await _run(path)
    writer = AsyncMock(return_value={"ok": True, "execution_phase": "registered"})
    await _call(run, writer, "execute_js", deployment_id="ball", code="v1")
    await run.finish(success=True)
    resumed = await _run(path, "请继续验证")
    assert resumed.restored
    assert resumed.task.goal == run.task.goal
    assert (await resumed.update(0, [{"id": "a", "title": "已验证", "status": "done"}]))["ok"]
    await resumed.finish(success=True)
    assert not (await _run(path, "另建一个场地")).restored


async def test_subscription_and_scoped_deployment_targets(tmp_path: Path) -> None:
    run = await _run(tmp_path / "p.sqlite")
    writer = AsyncMock(return_value={"ok": True})
    for name in ("subscribe_js", "unsubscribe_js"):
        await _call(run, writer, name, key="join")
    for name in ("disable_js_deployment", "delete_js_deployment"):
        for target in ("schedule", "world"):
            await _call(run, writer, name, target=target, deployment_id="foo")
    recent = cast(list[dict[str, str]], (await run.read())["recent"])
    assert [op["target"] for op in recent] == [
        "join", "join", "schedule/foo", "world/foo", "schedule/foo", "world/foo",
    ]


@pytest.mark.parametrize("key", ["ball secret", "ball<1>"])
async def test_redacted_schedule_cannot_match_display_target(tmp_path: Path, key: str) -> None:
    path = tmp_path / "p.sqlite"
    run = await _run(path)
    writer = AsyncMock(return_value={"ok": False, "status": "unknown"})
    await _call(run, writer, "execute_js", deployment_id=key, code="v1")
    resumed = await _run(path)
    (op,) = resumed.task.pending()
    assert op["target"] and key not in str(op)
    entry = {
        "owner": "player:Alice", "turn_id": "turn", "deployment_id": op["target"],
        "request_id": op["execution_id"], "last_success_tick": 11,
        "kind": "every", "status": "running",
    }
    read = AsyncMock(return_value={"ok": True, "data": {"schedules": [entry]}})
    await _call(resumed, read, "list_js_subscriptions")
    assert resumed.task.pending() == [op]


async def test_legacy_schedule_target_is_not_exact(tmp_path: Path) -> None:
    run = await _run(tmp_path / "p.sqlite")
    legacy = {
        "id": "old", "tool": "execute_js", "state": "unknown", "execution_id": "old",
        "target": "a b", "turn_id": "turn",
    }
    assert (await run.record(legacy))["ok"]
    entry = {
        "owner": "player:Alice", "turn_id": "turn", "deployment_id": "a b",
        "request_id": "old", "last_success_tick": 11, "kind": "every", "status": "running",
    }
    read = AsyncMock(return_value={"ok": True, "data": {"schedules": [entry]}})
    await _call(run, read, "list_js_subscriptions")
    assert run.task.pending() == [legacy]


@pytest.mark.parametrize("tool", ["execute_js", "run_workspace"])
async def test_only_current_execution_running_tick_can_resolve_lost_receipt(
    tmp_path: Path, tool: str,
) -> None:
    path = tmp_path / "p.sqlite"
    run = await _run(path)
    writer = AsyncMock(side_effect=[{"ok": True}, {"ok": False, "status": "unknown"}])
    for code in ("v1", "v2"):
        ctx = _ctx(run)
        ctx.deps.workspace_runtime.compile_execution_target.return_value = SimpleNamespace(code=code)
        guard = ProgressGuard(wrapped=cast(Any, SimpleNamespace(call_tool=writer)))
        args = {"code": code} if tool == "execute_js" else {"lifecycle": "schedule"}
        await guard.call_tool(tool, {**args, "deployment_id": " a  b "}, ctx, cast(Any, None))
    resumed = await _run(path, "继续")
    old, current = resumed.task.operations
    assert current["target"] == "a  b" and "schedule_id" not in current
    assert old["execution_id"] != current["execution_id"]
    entry = {
        "owner": "player:Alice", "turn_id": "turn", "deployment_id": "a  b",
        "request_id": current["execution_id"], "last_success_tick": 11,
        "kind": "every", "status": "running",
    }
    for mismatch in (
        {"request_id": old["execution_id"]}, {"status": "completed"}, {"status": "stopped"},
        {"status": "failed"}, {"error": "stopped"}, {"kind": "after"}, {"kind": "batch"},
        {"owner": "player:Bob"}, {"turn_id": "old"},
        {"deployment_id": "a b"}, {"last_success_tick": None},
    ):
        read = AsyncMock(return_value={"ok": True, "data": {"schedules": [{**entry, **mismatch}]}})
        await _call(resumed, read, "list_js_subscriptions")
        assert resumed.task.pending() == [current]
    read = AsyncMock(return_value={"ok": True, "data": {"schedules": [entry]}})
    await _call(resumed, read, "list_js_subscriptions")
    assert not resumed.task.pending()
    assert resumed.task.operations[-1]["state"] == "observed_running"


async def test_dispatch_does_not_wait_for_steer_persistence(tmp_path: Path) -> None:
    run = await _run(tmp_path / "p.sqlite")
    ctx = _ctx(run)
    ctx.deps.steering = SimpleNamespace(flush=AsyncMock(return_value=False))
    writer = AsyncMock(return_value={"ok": True})
    guard = ProgressGuard(wrapped=cast(Any, SimpleNamespace(call_tool=writer)))
    result = await guard.call_tool("run_command", {"command": "say hi"}, ctx, cast(Any, None))
    assert result["ok"]
    ctx.deps.steering.flush.assert_not_awaited()
    writer.assert_awaited_once()
    assert run.task.operations[-1]["state"] == "acknowledged"


async def test_progress_rechecks_effective_access_and_keeps_inflight_receipt(tmp_path: Path) -> None:
    from config.settings import Settings
    from services.permissions import PermissionService

    store = ProgressStore(tmp_path / "progress.sqlite")
    settings = Settings.model_validate({
        "auth": {"admins": ["Owner"]}, "permissions": {"file": str(tmp_path / "permissions.json")},
    })
    service = PermissionService(settings)
    world = "9d511343-731e-4934-9e81-3942702a3b68"

    async def grant(target: str, action: str, **kwargs: Any) -> None:
        await service.update("Owner", target, action, guard=lambda: True, **kwargs)

    async def bind(*tools: str) -> ProgressRun:
        return await store.bind(
            world_id=world, player_name="Alice", conversation_id="original", prompt="建桥",
            capabilities=lambda: service.capabilities("Alice", world), enabled_tools=frozenset(tools),
        )

    await grant("Alice", "role", role="builder")
    run = await bind("run_command")
    assert run.steer("木桥")
    await grant("Bob", "role", role="developer")
    assert (await run.read())["ok"]
    await grant("Alice", "role", role="player")
    for node in ("mcai.command", "mcai.model"):
        await grant("Alice", "set", node=node, value=True)
    equivalent = await bind("run_command", "execute_js")
    assert equivalent.restored and equivalent.task.instructions == ["木桥"]
    assert not (await bind()).restored  # run_command 配置关闭，能力不等价

    sent, release = asyncio.Event(), asyncio.Event()

    async def command(*args: Any) -> dict[str, object]:
        sent.set()
        await release.wait()
        return {"ok": True, "status": "ok"}

    task = asyncio.create_task(_call(equivalent, AsyncMock(side_effect=command), "run_command"))
    await asyncio.wait_for(sent.wait(), 5)
    await grant("Alice", "set", node="mcai.command", value=False, world_id=world)
    assert not (await equivalent.read())["ok"]
    assert not equivalent.steer("不能改")
    assert not (await equivalent.record({"id": "new", "state": "unknown"}))["ok"]
    release.set()
    assert (await task)["ok"]
    assert "新建会话" in str(await equivalent.finish(success=True))
    await grant("Alice", "unset", node="mcai.command", world_id=world)
    restored = await bind("run_command")
    assert restored.task.instructions == ["木桥"]
    assert [op["state"] for op in restored.task.operations] == ["acknowledged"]


async def test_legacy_admin_flag_never_proves_access_or_transfers_owner(tmp_path: Path) -> None:
    store = ProgressStore(tmp_path / "progress.sqlite")
    old = '{"admin": false, "goal": "private"}'
    with store.transaction() as db:
        db.execute("INSERT INTO progress_v1 VALUES ('one','Alice','abc','old',?)", (old,))
    run = await _run(store.path, admin=False)
    assert not run.restored and "新建会话" in run.blocked
    assert "private" not in str(await run.read())
    assert not run.steer("新目标")
    with store.transaction() as db:
        assert db.execute("SELECT owner,task FROM progress_v1").fetchall() == [("old", old)]
