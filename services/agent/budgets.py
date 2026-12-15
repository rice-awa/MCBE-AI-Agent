"""一轮独享的模型请求预算与工作区租约。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelRequest, RetryPromptPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models import ModelRequestContext

from config.settings import AgentConfig
from services.agent.compaction import compact_request, resolve_threshold
from services.agent.tool_feedback import result_failed
from services.agent.tools.deps import AgentDeps


@asynccontextmanager
async def maintain_lease(deps: AgentDeps) -> AsyncIterator[None]:
    lock = deps.workspace_lock
    if lock is None:
        yield
        return

    async def renew() -> None:
        while True:
            await asyncio.sleep(lock.lease_seconds / 3)
            token = deps.workspace_lease_token
            if token is not None:
                await lock.renew(deps.player_name, token, deps.request_id)

    task = asyncio.create_task(renew())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def _failure(part: ToolReturnPart | RetryPromptPart) -> str | None:
    if isinstance(part, RetryPromptPart) or part.outcome != "success":
        return str(part.content)
    data = part.content
    if not isinstance(data, dict):
        return None
    status = data.get("status")
    if result_failed(data):
        return str(data.get("code") or data.get("error") or data.get("message") or status)
    return None


class RunBudget(AbstractCapability[AgentDeps]):
    """只改本次模型看到的副本；历史、工具结果及进度存储均保留原文。"""

    def __init__(
        self,
        config: AgentConfig,
        window: int,
        instructions: str,
        *,
        reserve_tokens: int = 0,
    ) -> None:
        self.config = config
        self.started = time.monotonic()
        self.threshold = resolve_threshold(
            config=config.compaction,
            context_window=window,
            output_reserve=config.output_reserve_for(window),
            instructions=instructions,
            reserve_tokens=reserve_tokens,
        ) if config.compaction.enabled else None
        self.failure: tuple[str | None, str] | None = None
        self.streak = 0

    def _warning(self, ctx: RunContext[AgentDeps]) -> str:
        limits: list[tuple[str, float, float]] = [
            ("模型请求", ctx.usage.requests, self.config.request_limit),
            ("工具调用", ctx.usage.tool_calls, self.config.tool_calls_limit),
        ]
        if self.config.run_timeout is not None:
            limits.append(("整轮秒数", time.monotonic() - self.started, self.config.run_timeout))
        near = [f"{name} {used:g}/{cap:g}" for name, used, cap in limits if used >= cap * 0.8]
        warning = "、".join(near) + "，请优先验证并收尾。" if near else ""
        if self.streak >= 5:
            warning += "连续五次相同失败，请检查输入或调整方案。"
        return warning

    async def before_model_request(
        self, ctx: RunContext[AgentDeps], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        messages = request_context.messages
        if not messages or not isinstance(messages[-1], ModelRequest):
            return request_context
        last = messages[-1]
        for part in last.parts:
            if isinstance(part, (ToolReturnPart, RetryPromptPart)):
                error = _failure(part)
                key = (part.tool_name, error) if error else None
                self.streak = self.streak + 1 if key and key == self.failure else int(bool(key))
                self.failure = key
        warning = self._warning(ctx)
        if warning:
            reminder = UserPromptPart(f"<system_remind>{warning}</system_remind>")
            messages = [*messages[:-1], replace(last, parts=[*last.parts, reminder])]
        if self.threshold and ctx.usage.requests:
            messages = compact_request(messages, self.threshold, self.config.compaction)
        return replace(request_context, messages=messages)
