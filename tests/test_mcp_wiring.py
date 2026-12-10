"""MCP 接入：构造、探测降级、工具名冲突与 Agent 装配。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import AgentRunResult
from pydantic_ai.exceptions import ToolFailed
from pydantic_ai.mcp import StdioTransport
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.toolsets import AbstractToolset, FunctionToolset, ToolsetTool

from config.settings import McpConfig, McpServerConfig, Settings
from services.agent.agent_core import build_agent
from services.agent.contracts import SnapshotBinding, WorldBinding
from services.agent.mcp import (
    DegradableToolset,
    McpToolNameConflict,
    _process_tool_call,
    build_toolset,
    start_mcp,
)
from services.agent.skills import build_skills
from services.agent.tools import AgentDeps, ToolManager
from services.agent.wiki import UnavailableWikiGateway


def _server(**overrides: Any) -> McpServerConfig:
    data: dict[str, Any] = {
        "name": "sapi_docs",
        "transport": "http",
        "url": "https://sapi.dogelake.cn/mcp",
        "timeout_seconds": 1,
    }
    data.update(overrides)
    return McpServerConfig.model_validate(data)


class _FakeInner(AbstractToolset[Any]):
    """最小 toolset：可注入 enter / get_tools 失败，并记录调用。"""

    def __init__(
        self,
        *,
        enter_error: Exception | None = None,
        tools_error: Exception | None = None,
    ) -> None:
        self._enter_error = enter_error
        self._tools_error = tools_error
        self.entered = 0
        self.exited = 0

    @property
    def id(self) -> str | None:
        return "fake"

    async def __aenter__(self) -> _FakeInner:
        if self._enter_error is not None:
            raise self._enter_error
        self.entered += 1
        return self

    async def __aexit__(self, *args: Any) -> None:
        self.exited += 1

    async def get_tools(
        self, ctx: Any
    ) -> dict[str, ToolsetTool[Any]]:
        if self._tools_error is not None:
            raise self._tools_error
        return {}

    async def call_tool(
        self,
        name: str,
        tool_args: dict[str, Any],
        ctx: Any,
        tool: ToolsetTool[Any],
    ) -> Any:
        return None


def test_build_toolset_http_uses_name_and_failed_behavior() -> None:
    toolset = build_toolset(_server())

    assert toolset.id == "sapi_docs"
    assert toolset.tool_error_behavior == "failed"
    assert toolset.client.transport is not None


def test_build_toolset_stdio_passes_transport_fields() -> None:
    toolset = build_toolset(
        _server(
            name="local_docs",
            transport="stdio",
            url=None,
            command="node",
            args=["server.js"],
            env={"NODE_ENV": "production"},
            cwd="/tmp",
        )
    )

    transport = toolset.client.transport
    assert isinstance(transport, StdioTransport)
    assert transport.command == "node"
    assert transport.args == ["server.js"]
    assert transport.env == {"NODE_ENV": "production"}
    assert transport.cwd == "/tmp"


@pytest.mark.asyncio
async def test_disabled_mcp_builds_nothing_and_never_probes() -> None:
    calls: list[str] = []

    async def probe(_toolset: Any) -> tuple[str, ...]:
        calls.append("probe")
        return ("x",)

    runtime = await start_mcp(
        McpConfig(enabled=False, servers=[_server()]), probe=probe
    )

    assert calls == []
    assert runtime.toolsets == []
    assert [(s.name, s.state) for s in runtime.statuses] == [("sapi_docs", "disabled")]


@pytest.mark.asyncio
async def test_disabled_server_is_skipped_without_probe() -> None:
    calls: list[str] = []

    async def probe(_toolset: Any) -> tuple[str, ...]:
        calls.append("probe")
        return ("x",)

    runtime = await start_mcp(
        McpConfig(servers=[_server(enabled=False)]), probe=probe
    )

    assert calls == []
    assert runtime.toolsets == []
    assert runtime.statuses[0].state == "disabled"


@pytest.mark.asyncio
async def test_probe_success_wraps_toolset_and_lists_tools() -> None:
    async def probe(_toolset: Any) -> tuple[str, ...]:
        return ("resolve_versions", "search_docs")

    runtime = await start_mcp(McpConfig(servers=[_server()]), probe=probe)

    assert len(runtime.toolsets) == 1
    assert isinstance(runtime.toolsets[0], DegradableToolset)
    status = runtime.statuses[0]
    assert status.state == "ready"
    assert status.tool_names == ("resolve_versions", "search_docs")


@pytest.mark.asyncio
async def test_probe_failure_skips_only_that_server(caplog) -> None:
    async def probe(toolset: Any) -> tuple[str, ...]:
        if toolset.id == "broken":
            raise TimeoutError("no route")
        return ("ok_tool",)

    config = McpConfig(
        servers=[_server(name="broken"), _server(name="good")]
    )
    runtime = await start_mcp(config, probe=probe)

    assert [status.state for status in runtime.statuses] == [
        "unavailable",
        "ready",
    ]
    assert len(runtime.toolsets) == 1
    assert runtime.statuses[0].detail


@pytest.mark.asyncio
async def test_probe_timeout_is_bounded() -> None:
    import asyncio

    async def probe(_toolset: Any) -> tuple[str, ...]:
        await asyncio.sleep(5)
        return ("never",)

    runtime = await start_mcp(
        McpConfig(servers=[_server(timeout_seconds=0.05)]), probe=probe
    )

    assert runtime.toolsets == []
    assert runtime.statuses[0].state == "unavailable"


@pytest.mark.asyncio
async def test_local_tool_name_conflict_is_rejected() -> None:
    async def probe(_toolset: Any) -> tuple[str, ...]:
        return ("execute_js",)

    with pytest.raises(McpToolNameConflict, match="execute_js"):
        await start_mcp(
            McpConfig(servers=[_server()]),
            local_tool_names={"execute_js"},
            probe=probe,
        )


@pytest.mark.asyncio
async def test_duplicate_tool_across_servers_is_rejected() -> None:
    async def probe(toolset: Any) -> tuple[str, ...]:
        return ("search_docs",) if toolset.id == "a" else ("search_docs",)

    with pytest.raises(McpToolNameConflict, match="search_docs"):
        await start_mcp(
            McpConfig(servers=[_server(name="a"), _server(name="b")]), probe=probe
        )


@pytest.mark.asyncio
async def test_degradable_toolset_swallows_enter_failure() -> None:
    inner = _FakeInner(enter_error=RuntimeError("connection refused"))
    toolset = DegradableToolset(inner)  # type: ignore[arg-type]

    entered = await toolset.__aenter__()
    assert entered is toolset
    assert await toolset.get_tools(None) == {}  # type: ignore[arg-type]
    await toolset.__aexit__(None, None, None)
    assert inner.exited == 0


@pytest.mark.asyncio
async def test_degradable_toolset_swallows_tools_failure() -> None:
    inner = _FakeInner(tools_error=RuntimeError("server down"))
    toolset = DegradableToolset(inner)  # type: ignore[arg-type]

    await toolset.__aenter__()
    assert await toolset.get_tools(None) == {}  # type: ignore[arg-type]
    await toolset.__aexit__(None, None, None)
    assert inner.exited == 1


@pytest.mark.asyncio
async def test_process_tool_call_translates_connection_errors() -> None:
    async def call_tool(name: str, args: dict[str, Any], **_: Any) -> Any:
        raise RuntimeError("connection lost")

    with pytest.raises(ToolFailed, match="connection lost"):
        await _process_tool_call(None, call_tool, "search_docs", {})  # type: ignore[arg-type]


def _settings(tmp_path: Path) -> Settings:
    return Settings.model_validate(
        {
            "providers": {
                "default": "main",
                "main": {"protocol": "openai-chat-completions", "model": "test-model"},
            },
            "storage": {"conversations_dir": str(tmp_path / "conversations")},
        }
    )


def _function_model(captured: dict[str, Any]) -> FunctionModel:
    def run(messages: Any, info: AgentInfo) -> ModelResponse:
        captured["tools"] = [tool.name for tool in info.function_tools]
        captured["instructions"] = info.instructions or ""
        return ModelResponse(parts=[TextPart("ok")])

    return FunctionModel(run)


def _deps() -> AgentDeps:
    from uuid import uuid4

    return AgentDeps(
        connection_id=uuid4(),
        player_name="Alice",
        snapshots=SnapshotBinding(),
        world=WorldBinding(),
        wiki=UnavailableWikiGateway(),
    )


@pytest.mark.asyncio
async def test_build_agent_wires_mcp_toolsets(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    captured: dict[str, Any] = {}

    async def echo() -> str:
        return "pong"

    toolset = FunctionToolset([echo], id="fake_mcp")
    agent = build_agent(
        settings,
        instructions="base",
        tools=ToolManager.from_settings(settings.agent),
        toolsets=[toolset],
    )
    result = await agent.run(
        "hi", model=_function_model(captured), deps=_deps()
    )

    assert isinstance(result, AgentRunResult)
    assert "echo" in captured["tools"]


@pytest.mark.asyncio
async def test_build_agent_wires_skills_capability(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    captured: dict[str, Any] = {}

    agent = build_agent(
        settings,
        instructions="base",
        tools=ToolManager.from_settings(settings.agent),
        capabilities=[build_skills()],
    )
    result = await agent.run(
        "hi", model=_function_model(captured), deps=_deps()
    )

    assert result.output == "ok"
    assert "load_capability" in captured["tools"]
    assert "dynamic-js" in captured["instructions"]
    # Skill 正文是延迟加载的，不随系统提示常驻。
    assert "ctx.repeat(n, fn)" not in captured["instructions"]


@pytest.mark.asyncio
async def test_build_agent_survives_unreachable_mcp_in_run(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    captured: dict[str, Any] = {}
    inner = _FakeInner(enter_error=RuntimeError("server down"))

    agent = build_agent(
        settings,
        instructions="base",
        tools=ToolManager.from_settings(settings.agent),
        toolsets=[DegradableToolset(inner)],  # type: ignore[list-item]
    )
    result = await agent.run(
        "hi", model=_function_model(captured), deps=_deps()
    )

    assert result.output == "ok"
