"""摘要式上下文自动压缩（compaction）。

当载入的历史估算 token 超过预算时，用 harness 的 ``compact_now`` 把最旧的整轮摘要成
一条 ``CompactionPart`` 消息，保留最近 ``max_history_turns`` 轮原文；更早的内容折叠进
增量摘要。摘要失败 / 超时 / 返回空时降级为确定性裁剪，绝不把一轮变成失败。

本模块只做纯计算与一次摘要模型调用，**不碰磁盘**：成功时返回压缩后的历史与元数据，
由 :class:`services.agent.application.AgentApplication` 决定是否落 ``summary`` 行。
``turn`` 行永远不改写。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

from pydantic_ai import ModelSettings
from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior
from pydantic_ai.messages import (
    CompactionPart,
    ModelMessage,
    ModelRequest,
    UserPromptPart,
)
from pydantic_ai.models import Model
from pydantic_ai.usage import RunUsage
from pydantic_ai_harness.compaction import (
    CompactionStrategy,
    FallbackCompaction,
    SlidingWindowCompaction,
    SummarizingCompaction,
    compact_now,
)

from config.logging import get_logger
from config.settings import CompactionConfig
from services.agent.context import estimate_text_tokens, estimate_tokens, split_turns, token_budget

logger = get_logger(__name__)

CompactionStatus = Literal["skipped", "summarized", "failed"]

#: 摘要模型失败时退化到滑动窗口（仍无 CompactionPart，最终按“失败降级”处理）。
#: ``BaseException``（含 ``CancelledError``）不会被这里捕获，取消语义原样向上传播。
_FALLBACK_ON: tuple[type[Exception], ...] = (ModelAPIError, UnexpectedModelBehavior, Exception)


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
# 轮次与保留后缀
# ---------------------------------------------------------------------------


def _flatten(turns: Sequence[Sequence[ModelMessage]]) -> list[ModelMessage]:
    return [message for turn in turns for message in turn]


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


def plan_keep_messages(
    history: Sequence[ModelMessage],
    *,
    max_history_turns: int,
    budget: int,
    summary_max_tokens: int,
) -> int:
    """选择保留为原文的尾部消息条数（按整轮），至少保留最新一轮。

    尾部自身估算超过 ``budget - summary_max_tokens`` 时，从最旧开始丢弃整轮，给摘要
    留出空间。返回的是消息条数，供 ``SummarizingCompaction.keep_messages`` 使用。
    """

    turns = split_turns(history)
    if not turns:
        return 0
    tail: list[list[ModelMessage]] = (
        [list(turn) for turn in turns[-max_history_turns:]]
        if max_history_turns > 0
        else [list(turns[-1])]
    )
    if not tail:
        tail = [list(turns[-1])]
    allowance = max(0, budget - summary_max_tokens)
    while len(tail) > 1 and estimate_tokens(_flatten(tail)) > allowance:
        tail.pop(0)
    return sum(len(turn) for turn in tail)


# ---------------------------------------------------------------------------
# 策略构造
# ---------------------------------------------------------------------------


def build_strategy(
    *,
    budget: int,
    keep_messages: int,
    summary_model: Model | None,
    summary_settings: ModelSettings | None,
) -> CompactionStrategy[Any]:
    """摘要优先、滑动窗口兜底的压缩策略。

    ``preserve_first_user_message=False`` 等开关保证压缩结果恒为「摘要 + 后缀」，
    这样落盘只存摘要前缀 + ``kept_messages`` 即可精确重建。
    """

    return FallbackCompaction(
        fallback_chain=[
            SummarizingCompaction(
                max_tokens=budget,
                keep_messages=keep_messages,
                model=summary_model,
                model_settings=summary_settings,
                incremental=True,
                preserve_first_user_message=False,
                keep_user_messages=False,
                receipts=False,
                bridge_prefix=False,
                tool_return_max_chars=500,
            ),
            SlidingWindowCompaction(max_tokens=budget, keep_messages=keep_messages),
        ],
        fallback_on=_FALLBACK_ON,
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
        new_parts = []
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
    enabled: bool,
    context_window: int,
    output_reserve: int,
    instructions: str,
    max_history_turns: int,
    summary_max_tokens: int,
) -> int | None:
    """返回本次压缩要保留的尾部消息数；不该压缩时返回 ``None``。

    触发条件（全部满足）：开关开启、历史非空、估算超过预算、且确实存在可折叠的更早
    轮次（保留后缀严格短于全量）。是 :func:`maybe_compact` 与调用方的唯一触发源。
    """

    if not enabled or not history:
        return None
    budget = token_budget(
        context_window=context_window,
        output_reserve=output_reserve,
        instructions=instructions,
    )
    if budget <= 0:
        # 没有可用的历史预算（窗口极小 / 输出预留过大）：压缩也无处安放，交给最终裁剪。
        return None
    if estimate_tokens(history) <= budget:
        return None
    keep = plan_keep_messages(
        history,
        max_history_turns=max_history_turns,
        budget=budget,
        summary_max_tokens=summary_max_tokens,
    )
    if keep <= 0 or keep >= len(history):
        return None
    return keep


async def maybe_compact(
    history: Sequence[ModelMessage],
    *,
    model: Model,
    model_settings: ModelSettings | None,
    config: CompactionConfig,
    context_window: int,
    output_reserve: int,
    instructions: str,
    max_history_turns: int,
    conversation_id: str,
    summary_model: Model | None = None,
    summary_settings: ModelSettings | None = None,
    previous_covered_turns: int = 0,
) -> CompactionOutcome:
    """惰性压缩：仅当历史估算超过预算时才调用摘要模型。

    成功返回 ``status="summarized"`` 的历史（摘要前缀 + 尾部原文）；未触发返回
    ``status="skipped"`` 与原历史；失败 / 超时返回 ``status="failed"`` 与原历史。
    ``CancelledError`` 原样向上抛出（不写摘要、不改历史）。
    """

    history = list(history)
    budget = token_budget(
        context_window=context_window,
        output_reserve=output_reserve,
        instructions=instructions,
    )
    keep_messages = compaction_plan(
        history,
        enabled=config.enabled,
        context_window=context_window,
        output_reserve=output_reserve,
        instructions=instructions,
        max_history_turns=max_history_turns,
        summary_max_tokens=config.summary_max_tokens,
    )
    if keep_messages is None:
        return CompactionOutcome(history=history, status="skipped")

    # 预算 = context_window - 输出预留 - 指令；极小窗口或大输出预留时可能 ≤ 0。
    # harness 要求 max_tokens 为正，这里用非负预算构造策略（触发已被 keep_messages==None
    # 提前拦下，走到这里预算通常充裕；此处仅防御构造参数）。
    strategy = build_strategy(
        budget=max(1, budget),
        keep_messages=keep_messages,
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
    if index is None:
        logger.warning("compaction_no_summary", conversation_id=conversation_id)
        return CompactionOutcome(
            history=history,
            status="failed",
            code="NO_SUMMARY",
            message="摘要模型未返回摘要",
        )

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
    "CompactionStatus",
    "build_strategy",
    "compaction_plan",
    "count_user_turns",
    "maybe_compact",
    "plan_keep_messages",
    "truncate_summary",
]
