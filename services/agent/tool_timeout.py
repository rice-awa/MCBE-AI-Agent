"""单次工具等待超时只产生失败回执，不结束模型回合。"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import dataclass, replace
from typing import Any

import httpx
import httpx2
from pydantic_ai import ModelRetry, RunContext, ToolDefinition
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.capabilities.abstract import RawToolArgs, WrapToolValidateHandler
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.toolsets import AbstractToolset, ToolsetTool, WrapperToolset

from services.agent.progress.guard import is_read_only
from services.agent.tools.deps import AgentDeps
from services.agent.workspace import WRITE_FILE_TOOL_NAMES

_TIMEOUT = "timeout_seconds"
_HOST_TIMEOUT = "mcbe_host_timeout"


@dataclass
class _TimedToolset(WrapperToolset[AgentDeps]):
    seconds: float

    async def get_tools(self, ctx: RunContext[AgentDeps]) -> dict[str, ToolsetTool[AgentDeps]]:
        tools = (await super().get_tools(ctx)).copy()
        for name, tool in tools.items():
            definition = tool.tool_def
            schema = definition.parameters_json_schema
            properties = schema.get("properties", {})
            if name in WRITE_FILE_TOOL_NAMES or _TIMEOUT in properties:
                continue
            description = f"本次等待秒数，正数；省略或 null 用默认 {self.seconds:g} 秒。"
            if name == "todo":
                description += "仅限 read。"
            option = {
                "anyOf": [{"type": "number", "exclusiveMinimum": 0}, {"type": "null"}],
                "description": description,
            }
            updated = replace(
                definition,
                parameters_json_schema={**schema, "properties": {**properties, _TIMEOUT: option}},
                metadata={**(definition.metadata or {}), _HOST_TIMEOUT: True},
            )
            tools[name] = replace(tool, tool_def=updated)
        return tools

    async def call_tool(
        self, name: str, tool_args: dict[str, Any], ctx: RunContext[AgentDeps],
        tool: ToolsetTool[AgentDeps],
    ) -> Any:
        # 取消等待不能停止底层文件或 SQLite 写线程，写入必须有明确结果。
        local_write = name in WRITE_FILE_TOOL_NAMES or (
            name == "todo" and tool_args.get("action") == "update"
        )
        seconds = self.seconds
        if (tool.tool_def.metadata or {}).get(_HOST_TIMEOUT) and _TIMEOUT in tool_args:
            tool_args = tool_args.copy()
            seconds = tool_args.pop(_TIMEOUT)
        timer = asyncio.timeout(None if local_write else seconds)
        try:
            async with timer:
                return await super().call_tool(name, tool_args, ctx, tool)
        except (TimeoutError, httpx.TimeoutException, httpx2.TimeoutException):
            # 以业务失败正常返回，框架才会将已执行的调用计入 tool_calls_limit。
            read_only = not local_write and is_read_only(name, tool_args, tool)
            message = (
                f"工具执行超时（{seconds:g} 秒）。" if timer.expired()
                else "工具内部请求超时。"
            )
            if not read_only:
                message += "写入结果未知，请先核实实际效果，不要直接重放。"
            return {
                "ok": False,
                "status": "timeout" if read_only else "unknown",
                "reason": "TOOL_TIMEOUT",
                "message": message,
            }


@dataclass
class ToolTimeout(AbstractCapability[AgentDeps]):
    """运行时挂在 ProgressGuard 内层，不计同轮调度排队、进度记录及通知用时。"""

    seconds: float

    async def wrap_tool_validate(
        self, ctx: RunContext[AgentDeps], *, call: ToolCallPart, tool_def: ToolDefinition,
        args: RawToolArgs, handler: WrapToolValidateHandler,
    ) -> dict[str, Any]:
        """先分离宿主选项，再用原校验器（包括自定义校验）处理业务参数。"""
        if not (tool_def.metadata or {}).get(_HOST_TIMEOUT):
            return await handler(args)
        try:
            raw = json.loads(args) if isinstance(args, str) else args
        except ValueError:
            return await handler(args)
        if not isinstance(raw, dict) or _TIMEOUT not in raw:
            return await handler(args)
        business = raw.copy()
        value = business.pop(_TIMEOUT)
        if value is not None:
            if type(value) not in (int, float) or not 0 < value <= sys.float_info.max:
                raise ModelRetry("timeout_seconds 必须是有限正数（秒），或省略使用默认值。")
            if call.tool_name == "todo" and business.get("action") == "update":
                raise ModelRetry("todo 更新不能设置 timeout_seconds，请省略或传 null。")
        validated = await handler(json.dumps(business) if isinstance(args, str) else business)
        return validated if value is None else {**validated, _TIMEOUT: float(value)}

    def get_wrapper_toolset(
        self, toolset: AbstractToolset[AgentDeps],
    ) -> AbstractToolset[AgentDeps]:
        return _TimedToolset(wrapped=toolset, seconds=self.seconds)
