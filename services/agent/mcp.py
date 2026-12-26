"""MCP 工具集：配置到 pydantic-ai ``MCPToolset`` 的构造、探测与降级。

这里只做适配，不实现 JSON-RPC：HTTP（streamable）与 stdio 两种 transport 都由
``pydantic_ai.mcp.MCPToolset`` 拥有。MCP 是只读查询能力，不是聊天主链路，因此：

* 启动探测逐个 server 进行并带超时，失败只跳过该 server；
* 运行期连接失败由 :class:`DegradableToolset` 吞掉 enter 错误，工具错误经
  ``tool_error_behavior="failed"`` / ``process_tool_call`` 变成模型可见的失败结果；
* 关闭 ``agent.mcp.enabled`` 时不构造 client、不发连接、不显示工具。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass, field
from typing import Any

from fastmcp.client.transports import StdioTransport
from pydantic_ai.exceptions import ModelRetry, ToolFailed
from pydantic_ai.mcp import MCPToolset
from pydantic_ai.tools import RunContext
from pydantic_ai.toolsets import (
    AbstractToolset,
    PrefixedToolset,
    ToolsetTool,
)

from config.logging import get_logger
from config.settings import McpConfig, McpServerConfig

logger = get_logger(__name__)

#: 模型可见的 MCP 工具名前缀；调用时去掉前缀再透传给 server。
MCP_TOOL_PREFIX = "mcp"

#: ``probe(toolset) -> 工具名列表``；测试注入假实现，生产走 ``list_tools``。
ProbeFunc = Callable[[MCPToolset[Any]], Awaitable[Sequence[str]]]

_DETAIL_MAX_CHARS = 200


class McpToolNameConflict(ValueError):
    """MCP 工具名与本地工具（或另一个 MCP server）冲突。"""


@dataclass(frozen=True, slots=True)
class McpServerStatus:
    """一个 server 的启动探测结果，供日志与 ``cli.py info`` 展示。"""

    name: str
    transport: str
    state: str
    tool_names: tuple[str, ...] = ()
    detail: str = ""
    address: str = ""

    @property
    def ready(self) -> bool:
        return self.state == "ready"


def _server_address(server: McpServerConfig) -> str:
    if server.transport == "http":
        return server.url or ""
    parts = [server.command or ""]
    parts.extend(server.args)
    return " ".join(part for part in parts if part)


@dataclass(slots=True)
class McpRuntime:
    """启动后实际接入 Agent 的 MCP 状态。"""

    toolsets: list[AbstractToolset[Any]] = field(default_factory=list)
    statuses: list[McpServerStatus] = field(default_factory=list)


def _short_detail(exc: BaseException) -> str:
    text = str(exc).strip() or type(exc).__name__
    if len(text) > _DETAIL_MAX_CHARS:
        text = text[:_DETAIL_MAX_CHARS].rstrip() + "…"
    return text


async def _process_tool_call(
    ctx: RunContext[Any],
    call_tool: Callable[..., Awaitable[Any]],
    name: str,
    args: dict[str, Any],
) -> Any:
    """把连接层的工具失败转成 ``ToolFailed``，让模型看到错误而不是中断本轮。"""

    try:
        return await call_tool(name, args)
    except (ToolFailed, ModelRetry):
        raise
    except Exception as exc:  # noqa: BLE001 - MCP 失败降级为模型可见的工具错误
        logger.warning(
            "mcp_tool_failed",
            tool=name,
            error=type(exc).__name__,
            detail=_short_detail(exc),
        )
        raise ToolFailed(
            f"MCP 工具 {name} 调用失败（{type(exc).__name__}）：{_short_detail(exc)}"
        ) from None


class DegradableToolset(AbstractToolset[Any]):
    """包住 ``MCPToolset``：enter / list 失败时降级为空工具集，而不是中断整轮。

    ``tool_error_behavior="failed"`` 只覆盖已连接后的工具错误；server 在启动后
    掉线时，``__aenter__`` 或 ``get_tools`` 会直接抛连接异常并让整轮 Agent 失败。
    MCP 只是查询能力，这里选择降级：本轮看不到 MCP 工具，聊天照常完成。
    """

    def __init__(self, inner: AbstractToolset[Any]) -> None:
        self._inner = inner
        self._entered = False

    @property
    def id(self) -> str | None:
        return self._inner.id

    @property
    def label(self) -> str:
        return self._inner.label

    async def for_run(self, ctx: RunContext[Any]) -> DegradableToolset:
        # 客户端共享，是否成功进入只属于这一轮。
        return DegradableToolset(self._inner)

    async def __aenter__(self) -> DegradableToolset:
        try:
            await self._inner.__aenter__()
            self._entered = True
        except Exception as exc:  # noqa: BLE001 - MCP 掉线不拖垮聊天
            self._entered = False
            logger.warning(
                "mcp_server_enter_failed",
                server=self._inner.id,
                error=type(exc).__name__,
                detail=_short_detail(exc),
            )
        return self

    async def __aexit__(self, *args: Any) -> bool | None:
        if not self._entered:
            return None
        self._entered = False
        try:
            return await self._inner.__aexit__(*args)
        except Exception:  # noqa: BLE001 - a half-entered server must not break teardown
            return None

    async def get_tools(
        self, ctx: RunContext[Any]
    ) -> dict[str, ToolsetTool[Any]]:
        if not self._entered:
            # ``__aenter__`` already failed this run; do not retry the connection.
            return {}
        try:
            return await self._inner.get_tools(ctx)
        except Exception as exc:  # noqa: BLE001 - 本轮跳过 MCP 工具
            logger.warning(
                "mcp_server_tools_unavailable",
                server=self._inner.id,
                error=type(exc).__name__,
                detail=_short_detail(exc),
            )
            return {}

    async def call_tool(
        self,
        name: str,
        tool_args: dict[str, Any],
        ctx: RunContext[Any],
        tool: ToolsetTool[Any],
    ) -> Any:
        return await self._inner.call_tool(name, tool_args, ctx, tool)


@dataclass
class McpToolset(PrefixedToolset[Any]):
    """给 MCP 工具加 ``mcp_`` 前缀，同时保留 server 名作为 ``id``。

    ``WrapperToolset.id`` 默认返回 ``None``，而 MCP telemetry 依赖 toolset id 归因，
    所以这里把 server 名留住。调用时 ``PrefixedToolset`` 会去掉前缀再透传给 server。
    """

    server_id: str

    @property
    def id(self) -> str | None:
        return self.server_id


def build_toolset(server: McpServerConfig) -> MCPToolset[Any]:
    """按 server 配置构造一个 ``MCPToolset``；不在这里发起连接。"""

    common: dict[str, Any] = {
        "id": server.name,
        # ``init_timeout`` bounds connect + initialize.  ``read_timeout`` stays
        # at the FastMCP default (300 s): it is the long-lived session read
        # timeout, not a per-probe deadline.
        "init_timeout": server.timeout_seconds,
        "tool_error_behavior": "failed",
        "process_tool_call": _process_tool_call,
    }
    if server.transport == "http":
        assert server.url is not None  # 配置校验保证
        return MCPToolset(server.url, **common)
    assert server.command is not None  # 配置校验保证
    return MCPToolset(
        StdioTransport(
            server.command,
            list(server.args),
            env=dict(server.env) or None,
            cwd=server.cwd,
        ),
        **common,
    )


async def probe_mcp_server(
    toolset: MCPToolset[Any], *, timeout: float | None = None
) -> tuple[str, ...]:
    """有界探测：连接并列出工具名；超时或异常向上抛。"""

    listing = toolset.list_tools()
    if timeout is None:
        tools = await listing
    else:
        tools = await asyncio.wait_for(listing, timeout=timeout)
    return tuple(tool.name for tool in tools)


async def start_mcp(
    config: McpConfig,
    *,
    local_tool_names: Collection[str] = (),
    probe: ProbeFunc | None = None,
) -> McpRuntime:
    """构造并逐个探测 server；失败的 server 记录 warning 后跳过。

    不修改配置、不写文件；返回的 ``toolsets`` 可直接交给 ``build_agent``。
    探测总会带 ``timeout_seconds + 1`` 的硬上限，避免单个 server 拖住启动。
    """

    runtime = McpRuntime()
    if not config.enabled:
        for server in config.servers:
            runtime.statuses.append(
                McpServerStatus(
                    server.name,
                    server.transport,
                    "disabled",
                    address=_server_address(server),
                )
            )
        return runtime

    probe_func = probe or probe_mcp_server
    local_names = set(local_tool_names)
    seen_tools: dict[str, str] = {}

    for server in config.servers:
        address = _server_address(server)
        if not server.enabled:
            runtime.statuses.append(
                McpServerStatus(
                    server.name,
                    server.transport,
                    "disabled",
                    detail="server disabled",
                    address=address,
                )
            )
            continue

        toolset = build_toolset(server)
        try:
            names = tuple(
                await asyncio.wait_for(
                    probe_func(toolset), timeout=server.timeout_seconds + 1
                )
            )
        except Exception as exc:  # noqa: BLE001 - 单个 server 失败只跳过
            detail = _short_detail(exc)
            logger.warning(
                "mcp_server_unavailable",
                server=server.name,
                transport=server.transport,
                error=type(exc).__name__,
                detail=detail,
            )
            runtime.statuses.append(
                McpServerStatus(
                    server.name,
                    server.transport,
                    "unavailable",
                    detail=detail,
                    address=address,
                )
            )
            continue

        # 模型看到的是前缀名，冲突检查按前缀名比对；server 之间仍按原始名去重。
        exposed = tuple(f"{MCP_TOOL_PREFIX}_{name}" for name in names)
        conflicts = sorted(set(exposed) & local_names)
        if conflicts:
            raise McpToolNameConflict(
                f"MCP server {server.name!r} 的工具名与本地工具冲突："
                + ", ".join(conflicts)
            )
        shared = sorted(name for name in names if name in seen_tools)
        if shared:
            raise McpToolNameConflict(
                f"MCP server {server.name!r} 的工具名与 "
                f"{'、'.join(sorted({seen_tools[name] for name in shared}))} 冲突："
                + ", ".join(shared)
            )
        seen_tools.update(dict.fromkeys(names, server.name))

        runtime.toolsets.append(
            McpToolset(
                DegradableToolset(toolset),
                prefix=MCP_TOOL_PREFIX,
                server_id=server.name,
            )
        )
        runtime.statuses.append(
            McpServerStatus(
                server.name,
                server.transport,
                "ready",
                tool_names=exposed,
                address=address,
            )
        )

    return runtime


__all__ = [
    "MCP_TOOL_PREFIX",
    "DegradableToolset",
    "McpRuntime",
    "McpServerStatus",
    "McpToolNameConflict",
    "McpToolset",
    "ProbeFunc",
    "build_toolset",
    "probe_mcp_server",
    "start_mcp",
]
