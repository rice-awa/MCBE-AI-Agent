"""一轮独享的模型请求预算与工作区租约。"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import TypeGuard

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    RetryPromptPart,
    ToolReturnPart,
)
from pydantic_ai.models import ModelRequestContext

from config.settings import AgentConfig
from services.agent.compaction import compact_request, resolve_threshold
from services.agent.dynamic_js.public import model_result
from services.agent.reminders import with_budget_warning
from services.agent.tool_feedback import result_failed
from services.agent.tools.deps import AgentDeps
from services.agent.tools.manager import DYNAMIC_JS_TOOL_NAMES


@asynccontextmanager
async def maintain_lease(deps: AgentDeps) -> AsyncIterator[None]:
    lock = deps.workspace_lock
    if lock is None:
        yield
        return

    async with lock.maintain(deps.player_name, lambda: deps.workspace_lease_token, deps.request_id):
        yield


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


def _script_return(part: object) -> TypeGuard[ToolReturnPart]:
    # 框架专用的工具发现和能力加载回执有各自的内容结构。
    return type(part) is ToolReturnPart and (
        part.tool_name == "run_workspace" or part.tool_name in DYNAMIC_JS_TOOL_NAMES
    )


def _script_view(message: ModelMessage) -> ModelMessage:
    if not isinstance(message, ModelRequest):
        return message
    parts = None
    for index, part in enumerate(message.parts):
        if _script_return(part) and isinstance(part.content, dict):
            if parts is None:
                parts = list(message.parts)
            parts[index] = replace(part, content=model_result(part.tool_name, part.content))
    return replace(message, parts=parts) if parts is not None else message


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

    def reminder(self, ctx: RunContext[AgentDeps]) -> str | None:
        """在本次工具失败计数更新后，由 SystemReminders 统一注入。"""

        return with_budget_warning(ctx.deps.take_reminder(), self._warning(ctx))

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
        original = messages
        for index, message in enumerate(original):
            projected = _script_view(message)
            if projected is not message:
                if messages is original:
                    messages = list(original)
                messages[index] = projected
        if self.threshold and ctx.usage.requests:
            messages = compact_request(messages, self.threshold, self.config.compaction)
        return replace(request_context, messages=messages)
