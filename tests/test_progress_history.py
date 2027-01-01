"""进度检查点的历史脱敏与权限隔离：纯函数边界 + 下一轮真实运行的端到端验证。"""

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from config.settings import Settings
from services.agent.agent_core import _history_messages, build_agent, prepare_history, run_agent
from services.agent.contracts import SnapshotBinding, WorldBinding
from services.agent.progress import ProgressStore
from services.agent.tools import AgentDeps, ToolManager
from services.agent.wiki import UnavailableWikiGateway


def _settings() -> Settings:
    return Settings.model_validate(
        {
            "providers": {
                "default": "main",
                "main": {"protocol": "openai-chat-completions", "model": "test-model"},
            },
            "storage": {"conversations_dir": "unused"},
        }
    )


async def _run(
    path: Path, prompt: str = "帮我建球场", *, admin: bool = True,
    conversation: str = "abc",
) -> Any:
    return await ProgressStore(path).bind(
        world_id="world", player_name="Alice", conversation_id=conversation,
        capabilities=lambda: frozenset({"mcai.script"}) if admin else frozenset(), prompt=prompt,
    )


def _call(run: Any, mock: AsyncMock, name: str, **kwargs: Any) -> Any:
    from types import SimpleNamespace
    from typing import cast

    from services.agent.progress.guard import ProgressGuard

    ctx = SimpleNamespace(
        tool_call_id="test",
        deps=SimpleNamespace(tool_timings={}, progress=run, request_id="turn", notify_execution=None)
    )
    return ProgressGuard(wrapped=cast(Any, SimpleNamespace(call_tool=mock))).call_tool(
        name, kwargs, ctx, cast(Any, None)
    )


def test_history_does_not_bypass_progress_scope() -> None:
    call = ToolCallPart("todo", {"steps": ["private"]}, tool_call_id="t")
    result = ToolReturnPart("todo", {"goal": "private"}, tool_call_id="t")
    read = ToolCallPart("read_file", {"path": "public"}, tool_call_id="r")
    reply = ToolReturnPart("read_file", "public", tool_call_id="r")
    saved = _history_messages([ModelResponse([call, read]), ModelRequest([result, reply])])
    assert "private" not in repr(saved)
    assert "private" in repr(result) and "private" in repr(call)
    assert saved[0].parts[1] == read and saved[1].parts[1] == reply
    first, second = saved[0].parts[0], saved[1].parts[0]
    assert isinstance(first, ToolCallPart) and isinstance(second, ToolReturnPart)
    assert first.tool_call_id == second.tool_call_id == "t"


async def test_unauthorized_bind_does_not_take_ownership(tmp_path: Path) -> None:
    store = ProgressStore(tmp_path / "progress.sqlite")
    scope = {"world_id": "world", "player_name": "Alice", "conversation_id": "abc"}
    owner = await store.bind(**scope, capabilities=lambda: frozenset({"mcai.script"}), prompt="建场")
    assert owner.steer("改成五分")
    denied = await store.bind(**scope, capabilities=frozenset, prompt="继续")
    assert not (await denied.read())["ok"]
    assert owner.steer("换成蓝色")


def test_scrubbed_todo_history_keeps_pairing_and_drops_details() -> None:
    """纯函数边界：只有 todo 的入参与返回被抹掉，结构、工具名和调用 ID 不变。"""

    call = ToolCallPart("todo", {"steps": ["private"]}, tool_call_id="t")
    result = ToolReturnPart("todo", {"goal": "private"}, tool_call_id="t")
    read = ToolCallPart("read_file", {"path": "public"}, tool_call_id="r")
    reply = ToolReturnPart("read_file", "public", tool_call_id="r")
    saved = _history_messages([ModelResponse([call, read]), ModelRequest([result, reply])])

    todo_call, todo_return = saved[0].parts[0], saved[1].parts[0]
    assert isinstance(todo_call, ToolCallPart) and isinstance(todo_return, ToolReturnPart)
    assert todo_call.args == {} and todo_call.tool_call_id == "t"
    assert todo_return.content == "任务详情已省略。" and todo_return.tool_call_id == "t"
    assert todo_call.tool_name == todo_return.tool_name == "todo"
    assert "private" not in repr(saved)


async def test_scrubbed_history_is_accepted_by_the_next_run(tmp_path: Path) -> None:
    """端到端：第一轮 todo 返回含任务详情，抹掉后作为下一轮历史仍能配对并通过校验。"""

    run = await ProgressStore(tmp_path / "p.sqlite").bind(
        world_id="world", player_name="Alice", conversation_id="abc",
        capabilities=lambda: frozenset({"mcai.script"}), prompt="建场 private-goal",
    )
    requests: list[list[ModelMessage]] = []

    async def first(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        requests.append(list(messages))
        has_return = any(
            isinstance(part, ToolReturnPart)
            for message in messages
            for part in getattr(message, "parts", ())
        )
        if not has_return:
            # 与 tests/test_reminders.py 一致：dict 形式让流增量挂到序号 0 的
            # ToolCallPart 上；裸 DeltaToolCall 会先产生一个空文本 part。
            yield {
                0: DeltaToolCall(
                    name="todo", json_args=json.dumps({"action": "read"}), tool_call_id="call-1"
                )
            }
            return
        yield "好的"

    settings = _settings()
    agent = build_agent(
        settings, instructions="你是测试助手。",
        tools=ToolManager.from_settings(settings.agent),
    )
    deps = AgentDeps(
        connection_id=uuid4(), player_name="Alice", snapshots=SnapshotBinding(),
        world=WorldBinding(), wiki=UnavailableWikiGateway(), progress=run,
        capabilities=lambda: frozenset({"mcai.script"}), request_id="turn-1",
    )
    outcome = await run_agent(
        agent, model=FunctionModel(stream_function=first), model_settings=None,
        prompt="建场", history=[], deps=deps, settings=settings, sink=None,
    )
    assert outcome.success
    assert "private-goal" not in repr(outcome.messages)

    second: list[list[ModelMessage]] = []

    async def next_run(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        second.append(list(messages))
        yield "下一轮"

    # 旧 JSONL 中的占位文案也不能成为下一轮的指令。
    for message in outcome.messages:
        for part in message.parts:
            if isinstance(part, ToolReturnPart) and part.tool_name == "todo":
                part.content = "请重新读取当前任务。"
    follow = await run_agent(
        agent, model=FunctionModel(stream_function=next_run), model_settings=None,
        prompt="下一步", history=prepare_history(outcome.messages, skills={}),
        deps=deps, settings=settings, sink=None,
    )
    assert follow.success
    sent = second[0]
    assert "private-goal" not in repr(sent)
    todo_parts = [
        part for message in sent for part in message.parts
        if isinstance(part, (ToolCallPart, ToolReturnPart)) and part.tool_name == "todo"
    ]
    assert [part.tool_call_id for part in todo_parts] == ["call-1", "call-1"]
    assert isinstance(todo_parts[0], ToolCallPart) and todo_parts[0].args == {}
    assert (
        isinstance(todo_parts[1], ToolReturnPart)
        and todo_parts[1].content == "任务详情已省略。"
    )


async def test_admin_change_cannot_take_over_or_mutate_task(tmp_path: Path) -> None:
    """权限标记变化时，旧任务既不能被新请求读取、覆盖，也不能借它写检查点。"""

    path = tmp_path / "p.sqlite"
    owner = await _run(path, admin=True)
    assert owner.steer("先做球场")
    updated = await owner.update(0, [{"id": "a", "title": "建场", "status": "in_progress"}])
    assert updated["ok"] and updated["revision"] == 1

    intruder = await _run(path, admin=False)
    assert intruder.blocked == "权限已变化，不能读取或恢复旧任务。请新建会话。"
    assert not intruder.restored
    # 未恢复：仍持有本次 bind 生成的空任务，而不是旧任务。
    assert intruder.task.instructions == [] and intruder.task.steps == []
    assert not (await intruder.read())["ok"]
    assert not (await intruder.update(0, [{"id": "a", "title": "改", "status": "done"}]))["ok"]
    assert not (await intruder.record({"id": "x", "state": "acknowledged"}))["ok"]
    assert not intruder.steer("覆盖旧任务")
    write = AsyncMock(return_value={"ok": True, "status": "ok"})
    # 权限变化隔离的是旧进度，不是本次独立获准的命令。
    assert (await _call(intruder, write, "run_command", command="setblock 1 2 3 stone"))["ok"]
    write.assert_awaited_once()

    # 旧任务行没有被越权写入：所有者继续工作，续做只看到自己的修改。
    assert owner.steer("换成五分")
    assert (await owner.update(1, [{"id": "a", "title": "建场", "status": "done"}])).get(
        "status"
    ) != "conflict"
    resumed = await _run(path, "继续")
    assert resumed.restored
    assert resumed.task.instructions == ["先做球场", "换成五分"]

    # 反向同样成立：非管理员创建的任务不能被提权后的请求接管。
    demoted = await _run(path, conversation="demoted", admin=False)
    assert demoted.steer("低权限任务")
    promoted = await _run(path, conversation="demoted", admin=True)
    assert promoted.blocked == "权限已变化，不能读取或恢复旧任务。请新建会话。"
    assert not promoted.restored
    assert not (await promoted.read())["ok"]
