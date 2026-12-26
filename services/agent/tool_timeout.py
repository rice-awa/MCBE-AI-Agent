"""单次工具等待超时只产生失败回执，不结束模型回合。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import httpx
import httpx2
from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.toolsets import AbstractToolset, ToolsetTool, WrapperToolset

from services.agent.progress.guard import is_read_only
from services.agent.tools.deps import AgentDeps
from services.agent.workspace import WRITE_FILE_TOOL_NAMES


@dataclass
class _TimedToolset(WrapperToolset[AgentDeps]):
    seconds: float

    async def call_tool(
        self, name: str, tool_args: dict[str, Any], ctx: RunContext[AgentDeps],
        tool: ToolsetTool[AgentDeps],
    ) -> Any:
        # 取消等待不能停止底层文件或 SQLite 写线程，不能因此提前释放写锁。
        local_write = name in WRITE_FILE_TOOL_NAMES or (
            name == "todo" and tool_args.get("action") == "update"
        )
        timer = asyncio.timeout(None if local_write else self.seconds)
        try:
            async with timer:
                return await super().call_tool(name, tool_args, ctx, tool)
        except (TimeoutError, httpx.TimeoutException, httpx2.TimeoutException):
            # 以业务失败正常返回，框架才会将已执行的调用计入 tool_calls_limit。
            read_only = not local_write and is_read_only(name, tool_args, tool)
            message = (
                f"工具执行超时（{self.seconds:g} 秒）。" if timer.expired()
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
    """运行时挂在 ProgressGuard 内层，不计写锁排队、进度记录及通知用时。"""

    seconds: float

    def get_wrapper_toolset(
        self, toolset: AbstractToolset[AgentDeps],
    ) -> AbstractToolset[AgentDeps]:
        return _TimedToolset(wrapped=toolset, seconds=self.seconds)
