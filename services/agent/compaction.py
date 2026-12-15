"""摘要式上下文自动压缩（compaction）。

当载入的历史估算 token 超过阈值时，用 harness 的 ``compact_now`` 把最旧的整轮摘要成
一条 ``CompactionPart`` 消息，并按 ``keep_tokens`` 保留逐字尾部；更早的内容折叠进增量
摘要。阈值由 ``trigger_tokens`` / ``trigger_ratio`` / 真实预算三者之一决定，并与真实预算
取 ``min``。摘要失败 / 超时 / 没有可折叠内容时策略原样返回，由调用方决定紧急兜底。

本模块只做纯计算与一次摘要模型调用，**不碰磁盘**：成功时返回压缩后的历史与元数据，
由 :class:`services.agent.application.AgentApplication` 决定是否落 ``summary`` 行。
``turn`` 行永远不改写。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal, cast

from pydantic_ai import ModelSettings
from pydantic_ai.messages import (
    CompactionPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import Model
from pydantic_ai.usage import RunUsage
from pydantic_ai_harness.compaction import (
    CompactionStrategy,
    SummarizingCompaction,
    compact_now,
)

from config.logging import get_logger
from config.settings import CompactionConfig
from services.agent.context import estimate_text_tokens, estimate_tokens, token_budget

logger = get_logger(__name__)

CompactionStatus = Literal["skipped", "summarized", "failed"]


@dataclass(frozen=True, slots=True)
class CompactionPlan:
    """一次压缩的预算分解；``threshold`` 已与真实预算取 ``min``。"""

    threshold: int
    keep_tokens: int


@dataclass(frozen=True, slots=True)
class CompactionOutcome:
    """``maybe_compact`` 的结果。``history`` 始终可直接送入下一轮。"""

    history: list[ModelMessage]
    status: CompactionStatus
    kept_messages: int = 0
    covered_turns: int = 0
    summary_text: str = ""
    usage: dict[str, int] | None = None
    code: str | None = None
    message: str | None = None
    #: 本次摘要覆盖的轮次数（不含历史累计），用于审计。
    summarized_turns: int = 0


# ---------------------------------------------------------------------------
# 阈值与保留量
# ---------------------------------------------------------------------------


def resolve_threshold(
    *,
    config: CompactionConfig,
    context_window: int,
    output_reserve: int,
    instructions: str,
    reserve_tokens: int = 0,
) -> int | None:
    """本次压缩的触发阈值；``None`` 表示没有可用预算，不触发。

    配置值只允许提前压缩：最终阈值始终与 ``token_budget(...)`` 取 ``min``，不会越过
    真实窗口。
    """

    budget = token_budget(
        context_window=context_window,
        output_reserve=output_reserve,
        instructions=instructions,
        reserve_tokens=reserve_tokens,
    )
    if budget <= 0:
        return None
    if config.trigger_tokens is not None:
        requested = config.trigger_tokens
    elif config.trigger_ratio is not None:
        requested = max(1, math.floor(context_window * config.trigger_ratio))
    else:
        return budget
    return min(requested, budget)


def resolve_keep_tokens(*, threshold: int, config: CompactionConfig) -> int:
    """压缩后保留的逐字尾部内容 token 下限（harness ``keep_tokens`` 口径）。

    压缩后总量 ≈ ``summary_max_tokens + keep_tokens ≈ threshold × keep_ratio``，严格小于
    阈值，保证下一轮不会立刻再次触发。
    """

    target = math.floor(threshold * config.keep_ratio)
    return max(1, target - config.summary_max_tokens)


# ---------------------------------------------------------------------------
# 轮次计数
# ---------------------------------------------------------------------------


def count_user_turns(messages: Sequence[ModelMessage]) -> int:
    """含 ``UserPromptPart`` 的 ``ModelRequest`` 数，即真实用户轮次数。

    摘要消息（``CompactionPart``）不是用户轮次，因此审计轮次口径必须用它而不是
    ``split_turns`` 的长度。
    """

    return sum(
        1
        for message in messages
        if isinstance(message, ModelRequest)
        and any(isinstance(part, UserPromptPart) for part in message.parts)
    )


# ---------------------------------------------------------------------------
# 策略构造
# ---------------------------------------------------------------------------


def build_strategy(
    *,
    threshold: int,
    keep_tokens: int,
    summary_model: Model | None,
    summary_settings: ModelSettings | None,
) -> CompactionStrategy[Any]:
    """纯摘要策略：把阈值之前的整轮折叠成一条摘要，尾部按 ``keep_tokens`` 保留原文。

    ``max_tokens`` 是策略自述的触发口径（``require_trigger`` 与 ``before_model_request``
    使用）；``compact_now`` 不读它，触发完全由 :func:`compaction_plan` 决定。
    ``preserve_first_user_message=False`` 等开关保证压缩结果恒为「摘要 + 后缀」，
    这样落盘只存摘要前缀 + ``kept_messages`` 即可精确重建。
    """

    return SummarizingCompaction(
        max_tokens=threshold,
        keep_tokens=keep_tokens,
        model=summary_model,
        model_settings=summary_settings,
        incremental=True,
        preserve_first_user_message=False,
        keep_user_messages=False,
        receipts=False,
        bridge_prefix=False,
        tool_return_max_chars=500,
    )


# ---------------------------------------------------------------------------
# 摘要提取与截断
# ---------------------------------------------------------------------------


def _find_summary_index(messages: Sequence[ModelMessage]) -> int | None:
    """最后一个含 ``CompactionPart`` 的消息下标；没有则 ``None``。"""

    index: int | None = None
    for position, message in enumerate(messages):
        if isinstance(message, ModelRequest) and any(
            isinstance(part, CompactionPart) for part in message.parts
        ):
            index = position
    return index


def _summary_text(messages: Sequence[ModelMessage]) -> str:
    chunks: list[str] = []
    for message in messages:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, CompactionPart) and isinstance(part.content, str):
                    chunks.append(part.content)
    return "\n".join(chunk for chunk in chunks if chunk)


def _truncate_text_to_tokens(text: str, token_budget: int) -> str:
    """按 ``estimate_text_tokens`` 同口径把文本截到 ``token_budget`` token 以内。"""

    if token_budget <= 0:
        return ""
    if estimate_text_tokens(text) <= token_budget:
        return text
    ascii_chars = 0
    non_ascii_chars = 0
    kept: list[str] = []
    for char in text:
        if ord(char) < 128:
            ascii_chars += 1
        else:
            non_ascii_chars += 1
        if math.ceil(ascii_chars / 4) + non_ascii_chars > token_budget:
            break
        kept.append(char)
    return "".join(kept) + "…"


def compact_request(
    messages: list[ModelMessage], threshold: int, config: CompactionConfig
) -> list[ModelMessage]:
    """轮内只压缩请求副本，不调用第二个模型，也不改变历史分界。

    优先保留玩家输入、决策文本、未决写入和最后一组工具原文。老工具的
    调用与结果仍成对存在，按调用 ID 引用原文；只要达到目标就停止折叠。
    """
    used = estimate_tokens(messages)
    if used < threshold:
        return messages
    target = max(1, int(threshold * config.keep_ratio))
    result = list(messages)
    protected = {
        part.tool_call_id
        for message in messages
        for part in message.parts
        if isinstance(part, ToolReturnPart) and (
            message is messages[-1]
            or part.tool_name == "todo"
            or (isinstance(part.content, dict) and part.content.get("status") in (
                "unknown", "partial", "pending", "in_progress"
            ))
        )
    }
    for index, message in enumerate(messages):
        if used <= target:
            break
        if isinstance(message, ModelRequest):
            parts = list(message.parts)
            for i, part in enumerate(parts):
                if type(part) is ToolReturnPart and part.tool_call_id not in protected:
                    preview = _truncate_text_to_tokens(str(part.content), 80)
                    if preview.endswith("…"):
                        parts[i] = replace(
                            cast(ToolReturnPart, part),
                            content=f"{preview} [原结果 {part.tool_call_id}]",
                        )
            result[index] = replace(message, parts=parts)
        elif isinstance(message, ModelResponse):
            response_parts = list(message.parts)
            for j, item in enumerate(response_parts):
                if type(item) is ToolCallPart and item.tool_call_id not in protected:
                    if estimate_text_tokens(str(item.args)) > 80:
                        response_parts[j] = replace(
                            cast(ToolCallPart, item), args={"原参数引用": item.tool_call_id}
                        )
                elif isinstance(item, ThinkingPart) and not item.signature:
                    response_parts[j] = replace(item, content=_truncate_text_to_tokens(item.content, 40))
            result[index] = replace(message, parts=response_parts)
        used -= estimate_tokens([message]) - estimate_tokens([result[index]])
    return result


def truncate_summary(
    prefix: Sequence[ModelMessage], *, max_tokens: int
) -> list[ModelMessage]:
    """把摘要前缀压到 ``max_tokens`` 以内，保留 ``CompactionPart.metadata``。

    只截断 ``CompactionPart.content``（harness 靠 metadata 识别摘要，弄丢会让增量摘要
    退化成全量摘要）；其余消息按原样保留。
    """

    prefix = list(prefix)
    if estimate_tokens(prefix) <= max_tokens:
        return prefix
    content_tokens = sum(
        estimate_text_tokens(part.content)
        for message in prefix
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, CompactionPart) and isinstance(part.content, str)
    )
    overhead = estimate_tokens(prefix) - content_tokens
    remaining = max_tokens - overhead
    rebuilt: list[ModelMessage] = []
    for message in prefix:
        if not isinstance(message, ModelRequest):
            rebuilt.append(message)
            continue
        has_compaction = any(
            isinstance(part, CompactionPart) for part in message.parts
        )
        if not has_compaction:
            rebuilt.append(message)
            continue
        new_parts: list[Any] = []
        for part in message.parts:
            if isinstance(part, CompactionPart) and isinstance(part.content, str):
                remaining = max(0, remaining)
                new_content = _truncate_text_to_tokens(part.content, remaining)
                # 截断后这部分内容已用掉 remaining 的全部预算，后续不再分配。
                remaining -= estimate_text_tokens(new_content)
                new_parts.append(replace(part, content=new_content))
            else:
                new_parts.append(part)
        rebuilt.append(replace(message, parts=new_parts))
    return rebuilt


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------


def _sanitize(exc: BaseException) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text[:300]


def compaction_plan(
    history: Sequence[ModelMessage],
    *,
    config: CompactionConfig,
    context_window: int,
    output_reserve: int,
    instructions: str,
    reserve_tokens: int = 0,
) -> CompactionPlan | None:
    """返回本次压缩的阈值与尾部保留量；不该压缩时返回 ``None``。

    触发条件（全部满足）：开关开启、历史非空、估算超过阈值、且尾部目标严格短于全量
    历史（否则策略只会原样返回）。是 :func:`maybe_compact` 与调用方的唯一触发源。
    """

    if not config.enabled or not history:
        return None
    threshold = resolve_threshold(
        config=config,
        context_window=context_window,
        output_reserve=output_reserve,
        instructions=instructions,
        reserve_tokens=reserve_tokens,
    )
    if threshold is None:
        return None
    tokens = estimate_tokens(history)
    if tokens <= threshold:
        return None
    keep_tokens = resolve_keep_tokens(threshold=threshold, config=config)
    if keep_tokens >= tokens:
        return None
    return CompactionPlan(threshold=threshold, keep_tokens=keep_tokens)


def _unchanged(result: Sequence[ModelMessage], history: Sequence[ModelMessage]) -> bool:
    """策略是否原样返回了输入（没有可折叠内容）。"""

    return len(result) == len(history) and all(
        left is right for left, right in zip(result, history, strict=True)
    )


async def maybe_compact(
    history: Sequence[ModelMessage],
    *,
    plan: CompactionPlan,
    model: Model,
    model_settings: ModelSettings | None,
    config: CompactionConfig,
    conversation_id: str,
    summary_model: Model | None = None,
    summary_settings: ModelSettings | None = None,
    previous_covered_turns: int = 0,
) -> CompactionOutcome:
    """按 ``plan`` 执行一次压缩：调用摘要模型，返回摘要前缀 + 尾部原文。

    成功返回 ``status="summarized"``；策略原样返回（没有可折叠内容）时
    ``status="skipped"`` 并返回原历史；摘要异常 / 超时返回 ``status="failed"`` 与原历史。
    ``CancelledError`` 原样向上抛出（不写摘要、不改历史）。
    """

    history = list(history)
    strategy = build_strategy(
        threshold=plan.threshold,
        keep_tokens=plan.keep_tokens,
        summary_model=summary_model,
        summary_settings=summary_settings,
    )
    usage = RunUsage()
    compact_model = summary_model or model
    try:
        async with asyncio.timeout(config.timeout_seconds):
            result = await compact_now(
                strategy,
                history,
                model=compact_model,
                usage=usage,
                conversation_id=conversation_id,
            )
    except asyncio.CancelledError:
        raise
    except TimeoutError as exc:
        logger.warning(
            "compaction_timeout",
            conversation_id=conversation_id,
            timeout_seconds=config.timeout_seconds,
        )
        return CompactionOutcome(
            history=history,
            status="failed",
            code="TIMEOUT",
            message=f"压缩超时（{config.timeout_seconds:g}s）：{_sanitize(exc)}",
        )
    except Exception as exc:  # noqa: BLE001 - 摘要失败必须降级，不能影响本轮
        logger.warning(
            "compaction_failed",
            conversation_id=conversation_id,
            error_type=type(exc).__name__,
        )
        return CompactionOutcome(
            history=history,
            status="failed",
            code="LLM_ERROR",
            message=_sanitize(exc),
        )

    index = _find_summary_index(result)
    if index is None or _unchanged(result, history):
        # 没有可折叠内容不是失败：不提示、不写 summary 行、不改变历史。
        return CompactionOutcome(history=history, status="skipped")

    prefix = truncate_summary(list(result[: index + 1]), max_tokens=config.summary_max_tokens)
    tail = list(result[index + 1 :])
    kept_messages = len(tail)
    total_user = count_user_turns(history)
    kept_user = count_user_turns(tail)
    summarized = max(0, total_user - kept_user)
    return CompactionOutcome(
        history=prefix + tail,
        status="summarized",
        kept_messages=kept_messages,
        covered_turns=previous_covered_turns + summarized,
        summary_text=_summary_text(prefix),
        usage={"i": int(usage.input_tokens), "o": int(usage.output_tokens)},
        summarized_turns=summarized,
    )


__all__ = [
    "CompactionOutcome",
    "CompactionPlan",
    "CompactionStatus",
    "build_strategy",
    "compaction_plan",
    "count_user_turns",
    "maybe_compact",
    "resolve_keep_tokens",
    "resolve_threshold",
    "truncate_summary",
]
