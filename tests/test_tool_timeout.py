"""单工具失败不截断并行工具、进度或同轮后续请求。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx2
import pytest
from pydantic_ai import Agent, RunContext, Tool
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.toolsets import FunctionToolset

from config.settings import Settings
from services.agent.agent_core import run_agent
from services.agent.contracts import CommandExecutor, CommandOutcome, CommandStatus, SnapshotBinding
from services.agent.progress import ProgressCapability, ProgressStore
from services.agent.tool_timeout import ToolTimeout
from services.agent.tools import AgentDeps, run_command
from services.agent.wiki import UnavailableWikiGateway


def _deps() -> AgentDeps:
    return AgentDeps(
        connection_id=uuid4(), player_name="Alice", snapshots=SnapshotBinding(),
        world=AsyncMock(), wiki=UnavailableWikiGateway(), request_id="turn",
    )


async def test_parallel_timeouts_are_paired_without_retry_or_idle_failure() -> None:
    settings = Settings.model_validate({"agent": {"tool_timeout": 0.3, "idle_timeout": 0.05}})
    entered = asyncio.Event()
    calls: list[str] = []
    seen: dict[str, ToolReturnPart] = {}
    audited: dict[str, str] = {}

    async def wiki_search(mode: str) -> str:
        calls.append(mode)
        if mode == "hang":
            entered.set()
            await asyncio.Event().wait()
        if mode == "early":
            raise TimeoutError("secret")
        if mode == "network":
            raise httpx2.ReadTimeout("secret")
        await entered.wait()
        await asyncio.sleep(0.1)
        return "收到"

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        for part in messages[-1].parts:
            if isinstance(part, ToolReturnPart):
                seen[part.tool_call_id] = part
        if not seen:
            yield {
                i: DeltaToolCall("wiki_search", json.dumps({"mode": mode}), tool_call_id=mode)
                for i, mode in enumerate(("hang", "early", "network", "slow"))
            }
        else:
            yield "已核实"

    def audit(event: str, payload: Mapping[str, Any]) -> None:
        if event == "step.tool_finished":
            audited[payload["call_id"]] = payload["outcome"]

    result = await run_agent(
        Agent(deps_type=AgentDeps, tools=[wiki_search], retries=0),
        model=FunctionModel(stream_function=stream), model_settings=None,
        prompt="测试", history=[], deps=_deps(), settings=settings, sink=None, audit=audit,
    )
    assert result.success and result.text == "已核实", result
    assert sorted(calls) == ["early", "hang", "network", "slow"]
    assert audited == {"hang": "failed", "early": "failed", "network": "failed", "slow": "success"}
    assert seen["slow"].content == "收到"
    for mode in ("early", "hang", "network"):
        content = seen[mode].content
        assert isinstance(content, dict) and content["status"] == "timeout"
        assert "超时" in content["message"] and "secret" not in content["message"]
        assert "写入" not in content["message"]
    for kind in (ToolCallPart, ToolReturnPart):
        ids = [p.tool_call_id for m in result.messages for p in m.parts if isinstance(p, kind)]
        assert sorted(ids) == sorted(calls)


async def test_write_queue_keeps_each_budget_and_unknown_receipts(tmp_path: Path) -> None:
    settings = Settings.model_validate({"agent": {"tool_timeout": 0.2}})
    deps = _deps()
    progress = await ProgressStore(tmp_path / "progress.sqlite").bind(
        world_id="world", player_name="Alice", conversation_id="abc",
        capabilities=lambda: frozenset({"mcai.command"}), prompt="测试",
    )
    deps.capabilities = lambda: frozenset({"mcai.command"})
    deps.progress = progress
    world = AsyncMock()
    deps.world = world
    calls: list[str] = []
    seen: dict[str, Any] = {}

    async def execute(*args: Any, command: str, **kwargs: Any) -> CommandOutcome:
        calls.append(command)
        if command == "first":
            await asyncio.Event().wait()
        if command == "second":
            raise TimeoutError()
        await asyncio.sleep(0.05)
        return CommandOutcome(CommandStatus.OK, CommandExecutor.SERVER, command)

    world.run_command.side_effect = execute

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        for part in messages[-1].parts:
            if isinstance(part, ToolReturnPart):
                seen[part.tool_call_id] = part.content
        if not seen:
            yield {
                i: DeltaToolCall("run_command", json.dumps({"command": key}), tool_call_id=key)
                for i, key in enumerate(("first", "second", "third"))
            }
        else:
            yield "请核实"

    result = await run_agent(
        Agent(deps_type=AgentDeps, tools=[run_command], capabilities=[ProgressCapability()]),
        model=FunctionModel(stream_function=stream), model_settings=None,
        prompt="测试", history=[], deps=deps, settings=settings, sink=None,
    )
    assert result.success, result
    assert calls == ["first", "second", "third"]
    assert seen["first"]["status"] == "unknown" and seen["first"]["error"] == "工具执行超时（0.2 秒）。"
    assert seen["second"]["status"] == "unknown" and seen["second"]["error"] == "命令回执超时。"
    assert seen["third"]["ok"]
    assert [op["state"] for op in progress.task.operations] == [
        "unknown", "unknown", "acknowledged",
    ]
    assert progress.task.operations[0]["reason"] == "TOOL_TIMEOUT"
    assert progress.dispatch is None and not progress.dispatch_lock.locked()


async def test_stop_during_tool_is_not_converted_to_tool_failure() -> None:
    entered = asyncio.Event()
    exited = asyncio.Event()

    async def wait_forever() -> None:
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            exited.set()

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        yield {0: DeltaToolCall("wait_forever", "{}", tool_call_id="wait")}

    task = asyncio.create_task(run_agent(
        Agent(deps_type=AgentDeps, tools=[wait_forever]),
        model=FunctionModel(stream_function=stream), model_settings=None,
        prompt="测试", history=[], deps=_deps(), settings=Settings(), sink=None,
    ))
    await asyncio.wait_for(entered.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert exited.is_set()


async def test_timed_out_tool_counts_toward_tool_limit() -> None:
    settings = Settings.model_validate({"agent": {"tool_timeout": 0.05, "tool_calls_limit": 1}})
    requests = 0
    calls = 0

    async def stalled() -> None:
        nonlocal calls
        calls += 1
        await asyncio.Event().wait()

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        nonlocal requests
        requests += 1
        if requests <= 2:
            yield {0: DeltaToolCall("stalled", "{}", tool_call_id=str(requests))}
        else:
            yield "不应有第三次请求"

    result = await run_agent(
        Agent(deps_type=AgentDeps, tools=[stalled]),
        model=FunctionModel(stream_function=stream), model_settings=None,
        prompt="测试", history=[], deps=_deps(), settings=settings, sink=None,
    )
    assert requests == 2 and calls == 1
    assert result.error_code == "USAGE_LIMIT"


@pytest.mark.parametrize("name", ["write_file", "edit_file", "create_directory", "todo"])
async def test_local_writes_finish_before_returning(name: str, tmp_path: Path) -> None:
    settings = Settings.model_validate({"agent": {"tool_timeout": 0.01}})
    target = tmp_path / "record"

    def write() -> None:
        time.sleep(0.05)
        target.write_text("done")

    async def local_write(action: str) -> str:
        await asyncio.to_thread(write)
        return "已写入"

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        result = next((p for p in messages[-1].parts if isinstance(p, ToolReturnPart)), None)
        if result is None:
            properties = info.function_tools[0].parameters_json_schema["properties"]
            assert ("timeout_seconds" in properties) is (name == "todo")
            yield {0: DeltaToolCall(name, '{"action":"update"}', tool_call_id="save")}
        else:
            assert result.content == "已写入"
            assert target.read_text() == "done"
            yield "完成"

    deps = _deps()
    if name == "todo":
        deps.progress = await ProgressStore(tmp_path / "progress.sqlite").bind(
            world_id="world", player_name=deps.player_name, conversation_id="abc",
            capabilities=deps.capabilities, prompt="测试",
        )
    else:
        deps.capabilities = lambda: frozenset({"mcai.workspace"})
    result = await run_agent(
        Agent(deps_type=AgentDeps, tools=[Tool(local_write, name=name)]),
        model=FunctionModel(stream_function=stream), model_settings=None,
        prompt="测试", history=[], deps=deps, settings=settings, sink=None,
    )
    assert result.success, result


async def test_model_timeout_applies_to_one_call_only() -> None:
    settings = Settings.model_validate({"agent": {"tool_timeout": 0.05}})
    validated: list[str] = []
    seen: dict[str, Any] = {}

    async def validate(ctx: RunContext[AgentDeps], mode: str) -> None:
        validated.append(mode)

    async def wiki_search(mode: str) -> str:
        await asyncio.sleep(0.15)
        return mode

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        for part in messages[-1].parts:
            if isinstance(part, ToolReturnPart):
                seen[part.tool_call_id] = part.content
        if not seen:
            schema = info.function_tools[0].parameters_json_schema
            assert schema["required"] == ["mode"]
            option = schema["properties"]["timeout_seconds"]
            assert "0.05" in option["description"]
            assert {"type": "null"} in option["anyOf"]
            yield {
                0: DeltaToolCall("wiki_search", '{"mode":"slow","timeout_seconds":1}', tool_call_id="slow"),
                1: DeltaToolCall("wiki_search", '{"mode":"fast","timeout_seconds":0.01}', tool_call_id="fast"),
                2: DeltaToolCall("wiki_search", '{"mode":"null","timeout_seconds":null}', tool_call_id="null"),
            }
        elif "later" not in seen:
            yield {0: DeltaToolCall("wiki_search", '{"mode":"later"}', tool_call_id="later")}
        else:
            yield "完成"

    result = await run_agent(
        Agent(deps_type=AgentDeps, tools=[Tool(wiki_search, args_validator=validate, strict=True)]),
        model=FunctionModel(stream_function=stream), model_settings=None,
        prompt="测试", history=[], deps=_deps(), settings=settings, sink=None,
    )
    assert result.success, result
    assert sorted(validated) == ["fast", "later", "null", "slow"]
    assert seen["slow"] == "slow"
    assert "0.01 秒" in seen["fast"]["message"]
    assert "0.05 秒" in seen["null"]["message"]
    assert seen["later"] == seen["null"]
    assert settings.agent.tool_timeout == 0.05


async def test_prefixed_toolset_keeps_native_timeout_and_business_args() -> None:
    called: list[str] = []

    async def search(query: str) -> str:
        called.append(query)
        return "命中"

    async def native(timeout_seconds: str) -> str:
        called.append(timeout_seconds)
        return "原生"

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            schemas = {t.name: t.parameters_json_schema for t in info.function_tools}
            assert "timeout_seconds" in schemas["mcp_search"]["properties"]
            native_schema = schemas["mcp_native"]
            assert native_schema["properties"]["timeout_seconds"]["type"] == "string"
            assert native_schema["required"] == ["timeout_seconds"]
            return ModelResponse(parts=[
                ToolCallPart("mcp_search", {"query": "stone", "timeout_seconds": 3}),
                ToolCallPart("mcp_native", {"timeout_seconds": "原值"}),
            ])
        return ModelResponse(parts=[TextPart("完成")])

    agent = Agent(
        deps_type=AgentDeps, capabilities=[ToolTimeout(120)],
        toolsets=[FunctionToolset([search, native]).prefixed("mcp")],
    )
    await agent.run("测试", model=FunctionModel(function=model), deps=_deps())
    assert sorted(called) == ["stone", "原值"]


@pytest.mark.parametrize(("name", "arguments", "field"), [
    *(("read_file", {"path": "main.ts", "timeout_seconds": value}, "timeout_seconds")
      for value in (0, -1, True, "2", float("inf"), float("nan"))),
    ("read_file", {"timeout_seconds": 1}, "path"),
    ("todo", {"action": "update", "timeout_seconds": 1}, "timeout_seconds"),
])
async def test_invalid_tool_arguments_do_not_dispatch(
    name: str, arguments: dict[str, Any], field: str,
) -> None:
    called = False
    errors: list[Any] = []

    async def read_file(path: str) -> str:
        nonlocal called
        called = True
        return path

    async def todo(action: str) -> str:
        nonlocal called
        called = True
        return action

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart(name, arguments)])
        errors.extend(
            p.content for p in messages[-1].parts
            if isinstance(p, ToolReturnPart) and p.outcome == "retried"
        )
        return ModelResponse(parts=[TextPart("结束")])

    agent = Agent(deps_type=AgentDeps, tools=[read_file, todo], capabilities=[ToolTimeout(120)])
    await agent.run("测试", model=FunctionModel(function=model), deps=_deps())
    assert not called
    assert len(errors) == 1 and field in str(errors[0])
