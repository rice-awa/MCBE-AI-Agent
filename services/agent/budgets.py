"""一轮独享的模型请求预算与工作区租约。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterable, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any, TypeGuard

from pydantic_ai import AgentStreamEvent, PartDeltaEvent, PartStartEvent, RunContext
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
from services.agent.contracts import CommandStatus, SnapshotStatus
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


_QUERIES = ("get_player_snapshot", "get_inventory_snapshot", "get_look_block", "find_entities")


def _model_content(tool: str, raw: dict[str, Any]) -> dict[str, Any]:
    status = raw.get("status")
    if tool in DYNAMIC_JS_TOOL_NAMES or tool == "run_workspace":
        return model_result(tool, raw)
    if tool in _QUERIES and status in tuple(SnapshotStatus):
        view = raw.copy()
        view.pop("ok", None)
        if not view.get("message"):
            view.pop("message", None)
        return view
    if tool != "run_command" or status not in tuple(CommandStatus) or "error" in raw:
        return raw
    view = raw.copy()
    message = view.pop("message", None)
    output = view.get("output")
    if status in ("ok", "failed"):
        view.pop("status")
        view["ok"] = status == "ok"
    else:
        view.pop("ok", None)
    if status == "ok":
        if message and message != output:
            view["message"] = message
    elif message or output:
        view["error"] = message or output
        if view["error"] == output:
            view.pop("output", None)
    return view


def _ordinary_return(part: object) -> TypeGuard[ToolReturnPart]:
    # 框架专用回执有自己的结构，不投影子类。
    return type(part) is ToolReturnPart


def _model_view(message: ModelMessage) -> ModelMessage:
    if not isinstance(message, ModelRequest):
        return message
    parts = None
    for index, part in enumerate(message.parts):
        if _ordinary_return(part) and isinstance(part.content, dict):
            content = _model_content(part.tool_name, part.content)
            if content is part.content:
                continue
            if parts is None:
                parts = list(message.parts)
            parts[index] = replace(part, content=content)
    return replace(message, parts=parts) if parts is not None else message


class ModelIdleTimeout(TimeoutError):
    """模型已经出流，但未在空闲期内继续输出。"""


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
        self.threshold = resolve_threshold(
            config=config.compaction,
            context_window=window,
            output_reserve=config.output_reserve_for(window),
            instructions=instructions,
            reserve_tokens=reserve_tokens,
        ) if config.compaction.enabled else None
        self.failure: tuple[str | None, str] | None = None
        self.streak = 0

    async def wrap_run_event_stream(
        self, ctx: RunContext[AgentDeps], *, stream: AsyncIterable[AgentStreamEvent]
    ) -> AsyncIterator[AgentStreamEvent]:
        # 框架按节点分别包装流。工具节点和下次模型请求不会继承上一次出流的计时。
        remaining: float | None = None
        loop = asyncio.get_running_loop()
        events = aiter(stream)
        try:
            while True:
                wait = asyncio.timeout(remaining)
                start = loop.time()
                try:
                    async with wait:
                        event = await anext(events, None)
                except TimeoutError as exc:
                    if wait.expired():
                        raise ModelIdleTimeout from exc
                    raise
                if event is None:
                    return
                if isinstance(event, (PartStartEvent, PartDeltaEvent)):
                    remaining = self.config.idle_timeout
                elif remaining is not None:
                    remaining -= loop.time() - start
                # 交付期间不计时；入队提醒等非模型事件也不能续期。
                yield event
        finally:
            if close := getattr(events, "aclose", None):
                await close()

    def _warning(self, ctx: RunContext[AgentDeps]) -> str:
        limits: list[tuple[str, float, float]] = [
            ("模型请求", ctx.usage.requests, self.config.request_limit),
            ("工具调用", ctx.usage.tool_calls, self.config.tool_calls_limit),
        ]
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
            projected = _model_view(message)
            if projected is not message:
                if messages is original:
                    messages = list(original)
                messages[index] = projected
        if self.threshold and ctx.usage.requests:
            messages = compact_request(messages, self.threshold, self.config.compaction)
        return replace(request_context, messages=messages)
