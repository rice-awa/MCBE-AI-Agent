"""在同一个 chat span 内关联能力原件与适配后的可见片段，不复制正文。"""

from __future__ import annotations

import json
from typing import Any

from opentelemetry.trace import get_current_span
from pydantic_ai import AgentRunResult, RunContext
from pydantic_ai.capabilities import AbstractCapability, WrapModelRequestHandler
from pydantic_ai.messages import (
    CapabilityPart,
    CompactionPart,
    InstructionCapabilityPart,
    InstructionDeltaPart,
    ModelMessage,
    ModelRequest,
    ModelRequestPart,
    ModelResponse,
    OperatorSource,
    RetryFeedbackPart,
    RetryPromptPart,
    SystemPromptPart,
    TextContent,
    ToolResultSource,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestContext
from pydantic_ai_harness.repo_context import ContextFilePart, ContextFilePathPart
from pydantic_ai_harness.system_reminders import GeneratedReminderPart, ReminderPart

from config.logging import get_logger
from services.agent.budgets import RunBudget
from services.agent.reminders import ScriptFaultPart
from services.agent.tools.deps import AgentDeps

logger = get_logger(__name__)


def _kind(part: CapabilityPart) -> str:
    if (
        isinstance(part, ScriptFaultPart)
        and isinstance(part.source, ToolResultSource)
        and part.source.tool_name == "eval_registry"
    ):
        return "script_fault"
    if isinstance(part, GeneratedReminderPart):
        return "generated_reminder"
    if isinstance(part, (ContextFilePart, ContextFilePathPart)):
        return "environment"
    if isinstance(part, InstructionCapabilityPart) and isinstance(part.source, OperatorSource):
        if isinstance(part, ReminderPart):
            return "reminder"
        return "instruction"
    return "data"


def _text_count(part: UserPromptPart | SystemPromptPart) -> int:
    if isinstance(part.content, str):
        return 1
    return sum(isinstance(item, (str, TextContent)) for item in part.content)


def _sources(
    messages: list[ModelMessage],
) -> dict[int, tuple[ModelRequest, ModelRequestPart] | None]:
    # 2.84 的渲染和 system 包装保留原件的 timestamp 对象，delta 和摘要继承所属请求的。
    # 仅按对象身份关联，不比较时间值。多个原件共享对象时无法唯一定位。
    sources: dict[int, tuple[ModelRequest, ModelRequestPart] | None] = {}
    for message in messages:
        if not isinstance(message, ModelRequest):
            continue
        for part in message.parts:
            if isinstance(part, (InstructionDeltaPart, CompactionPart)):
                stamp = message.timestamp
            else:
                stamp = getattr(part, "timestamp", None)
            if stamp is not None:
                key = id(stamp)
                sources[key] = None if key in sources else (message, part)
    return sources


class AuditContext(AbstractCapability[AgentDeps]):
    """每轮独享。prepare 在 enqueue 交付后，wrap 在成功和异常路径读取实际准备的输入。"""

    def __init__(self, budget: RunBudget) -> None:
        self.budget = budget
        self.authored: list[ModelMessage] = []
        self.records: dict[str, str] = {}

    async def prepare_model_request(
        self, ctx: RunContext[AgentDeps], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        self.authored = request_context.messages
        return request_context

    async def wrap_model_request(
        self,
        ctx: RunContext[AgentDeps],
        *,
        request_context: ModelRequestContext,
        handler: WrapModelRequestHandler,
    ) -> ModelResponse:
        self.authored = []
        try:
            return await handler(request_context)
        finally:
            # 同一请求重试时只保留最终一次准备结果，失败时仍以 span 实录为准。
            try:
                span = get_current_span()
                if self.authored and span.is_recording() and ctx.trace_include_content:
                    marks = self._positions(ctx.run_id, request_context.messages)
                    span.add_event("mcbe.context", {"positions": json.dumps(marks)})
            except Exception as exc:
                logger.debug("audit_context_failed", error_type=type(exc).__name__)

    async def after_run(
        self,
        ctx: RunContext[AgentDeps],
        *,
        result: AgentRunResult[Any],
    ) -> AgentRunResult[Any]:
        # 根 span 成功时记录未渲染的历史。只在混合作者时附上玩家片段下标。
        try:
            span = get_current_span()
            if span.is_recording() and ctx.trace_include_content:
                players: list[int] = []
                offset = 0
                for message in result.new_messages():
                    if not isinstance(message, ModelRequest):
                        continue
                    for part in message.parts:
                        if isinstance(part, UserPromptPart):
                            size = _text_count(part)
                            players.extend(range(offset, offset + size))
                            offset += size
                        elif isinstance(
                            part, (CapabilityPart, RetryFeedbackPart, CompactionPart)
                        ) and not (
                            isinstance(part, InstructionCapabilityPart)
                            and isinstance(part.source, OperatorSource)
                        ):
                            offset += 1
                if offset != len(players):
                    span.add_event("mcbe.player_parts", {"count": offset, "players": players})
        except Exception as exc:
            logger.debug("audit_context_failed", error_type=type(exc).__name__)
        return result

    def _positions(self, run_id: str | None, prepared: list[ModelMessage]) -> dict[str, Any]:
        sources = _sources(self.authored)
        # 本项目的 SystemReminders 只有一个动态回调。多个候选无法定位时保留提醒大类。
        warnings = []
        if self.budget.has_warning:
            for source in sources.values():
                if source is None:
                    continue
                candidate_message, candidate = source
                if (
                    candidate_message.run_id == run_id
                    and isinstance(candidate, ReminderPart)
                    and isinstance(candidate.source, OperatorSource)
                    and candidate.scope == "request"
                    and candidate.capability_id in (None, "system_reminders")
                    and candidate.record_id not in self.records
                ):
                    warnings.append(candidate.record_id)
        warning = warnings[0] if len(warnings) == 1 else None
        # OTel 会合并、拆分消息。按 user/system 的普通文本片段计数，包含不可见项；
        # 读取时在同一 span 核对总数、范围、角色和可见性，再还原原始二维下标。
        offset = 0
        turn = None
        items: list[dict[str, Any]] = []
        groups: dict[str, dict[str, Any]] = {}
        for message in prepared:
            if not isinstance(message, ModelRequest):
                continue
            for part in message.parts:
                first = offset
                if isinstance(part, CompactionPart) and part.content:
                    offset += 1
                    items.append({"first": first, "last": first, "kind": "summary"})
                    continue
                if not isinstance(part, (UserPromptPart, SystemPromptPart)):
                    continue
                offset += _text_count(part)
                if offset == first:
                    continue
                source = sources.get(id(part.timestamp))
                if source is None:
                    # 适配器在引用标签旁新增的说明使用请求本身的标识，玩家原件有独立来源。
                    if (
                        part.timestamp is message.timestamp
                        and id(part.timestamp) not in sources
                        and type(part) not in (UserPromptPart, SystemPromptPart)
                    ):
                        items.append({"first": first, "last": offset - 1, "kind": "note"})
                    continue
                original, typed = source
                current = bool(run_id and original.run_id == run_id)
                if turn is None and current:
                    turn = first
                mark: dict[str, Any] = {"first": first, "last": offset - 1, "current": current}
                if isinstance(typed, InstructionDeltaPart):
                    if (
                        typed.id is not None
                        and isinstance(typed.source, OperatorSource)
                        and part.content
                        in (typed.render(), f"<system>{typed.render(inline_system=False)}</system>")
                    ):
                        items.append(dict(mark, kind="delta"))
                elif isinstance(typed, CompactionPart):
                    body = isinstance(part, UserPromptPart) and not isinstance(part.content, str)
                    items.append(dict(mark, kind="summary" if body else "note"))
                elif isinstance(typed, (RetryFeedbackPart, RetryPromptPart)):
                    items.append(dict(mark, kind="retry"))
                elif isinstance(typed, CapabilityPart):
                    record = typed.record_id
                    previous = groups.get(record)
                    if previous and previous["last"] == first - 1:
                        previous["last"] = offset - 1
                        continue
                    if previous:
                        # 说明与数据之间可能另插入了框架提示，绝不把间隔内容吞进同一范围。
                        previous["kind"] = "note"
                        current = previous["current"]
                    else:
                        current = (
                            current
                            and record not in self.records
                            and typed.origin_run_id in (None, run_id)
                        )
                    if record == warning:
                        self.records[record] = (
                            "combined" if self.budget.has_turn_reminder else "budget"
                        )
                    kind = self.records.setdefault(record, _kind(typed))
                    mark.update(
                        kind=kind,
                        current=current,
                        scope="request" if kind == "script_fault" else typed.scope,
                    )
                    groups[record] = mark
                    items.append(mark)
        return {"count": offset, "turn": turn, "items": items}
