"""确定性的上下文裁剪。

规则刻意保持简单、可测试：

* 一轮从包含 ``UserPromptPart`` 的 ``ModelRequest`` 开始，工具调用与工具结果
  属于同一轮；
* 只按整轮裁剪，永不拆散工具调用与工具结果的配对；
* 预算 = ``context_window - output_reserve - estimate(instructions) - estimate(reserve_text)``；
* 预算不足时至少保留最新一轮。

``trim_history`` 是纯函数；``trim_history_with_model`` 在模型实现了
``count_tokens`` 时做一次尽力而为的校准，任何异常都退回字符估算，不额外发起
摘要 LLM 调用。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from pydantic_ai import ModelSettings
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import Model, ModelRequestParameters

_MESSAGE_OVERHEAD_TOKENS = 4
_ASCII_CHARS_PER_TOKEN = 4


# ---------------------------------------------------------------------------
# 估算
# ---------------------------------------------------------------------------


def estimate_text_tokens(text: str) -> int:
    """ASCII 约 4 字符/token，非 ASCII 约 1 字符/token。"""

    if not text:
        return 0
    ascii_chars = 0
    non_ascii_chars = 0
    for char in text:
        if ord(char) < 128:
            ascii_chars += 1
        else:
            non_ascii_chars += 1
    return math.ceil(ascii_chars / _ASCII_CHARS_PER_TOKEN) + non_ascii_chars


def _part_text(part: Any) -> str:
    content = getattr(part, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        chunks: list[str] = []
        for item in content:
            if isinstance(item, str):
                chunks.append(item)
            else:
                text = getattr(item, "text", None)
                chunks.append(text if isinstance(text, str) else str(item))
        return " ".join(chunks)
    args = getattr(part, "args", None)
    if args is None:
        return ""
    return args if isinstance(args, str) else str(args)


def _message_tokens(message: ModelMessage) -> int:
    total = _MESSAGE_OVERHEAD_TOKENS
    for part in getattr(message, "parts", ()):
        total += estimate_text_tokens(_part_text(part))
    return total


def estimate_tokens(messages: Sequence[ModelMessage]) -> int:
    """保守估算一组消息的 token 数。"""

    return sum(_message_tokens(message) for message in messages)


def token_budget(
    *,
    context_window: int,
    output_reserve: int,
    instructions: str = "",
    reserve_text: str = "",
) -> int:
    """本轮可用于历史消息的 token 预算。

    ``reserve_text`` 是为最终 prompt 追加的文本（例如 ``<system_remind>``）预留的
    额度：它只参与预算计算，不改变裁剪算法。
    """

    return (
        context_window
        - output_reserve
        - estimate_text_tokens(instructions)
        - estimate_text_tokens(reserve_text)
    )


# ---------------------------------------------------------------------------
# 分轮
# ---------------------------------------------------------------------------


def _is_user_request(message: ModelMessage) -> bool:
    if not isinstance(message, ModelRequest):
        return False
    return any(isinstance(part, UserPromptPart) for part in message.parts)


def split_turns(messages: Sequence[ModelMessage]) -> list[list[ModelMessage]]:
    """把消息切成整轮；工具返回与后续响应跟随当前轮。"""

    turns: list[list[ModelMessage]] = []
    current: list[ModelMessage] = []
    for message in messages:
        if _is_user_request(message):
            if current:
                turns.append(current)
            current = [message]
        else:
            current.append(message)
    if current:
        turns.append(current)
    return turns


def _starts_with_tool_return(message: ModelMessage) -> bool:
    if not isinstance(message, ModelRequest):
        return False
    parts = message.parts
    return bool(parts) and isinstance(parts[0], ToolReturnPart)


def _flatten(turns: Sequence[Sequence[ModelMessage]]) -> list[ModelMessage]:
    flattened = [message for turn in turns for message in turn]
    # 绝不从孤立的工具结果开始；这只可能出现在被裁剪过的前导片段里。
    while flattened and _starts_with_tool_return(flattened[0]):
        flattened.pop(0)
    return flattened


def _keep_within_budget(
    turns: Sequence[Sequence[ModelMessage]], budget: int
) -> list[list[ModelMessage]]:
    if not turns:
        return []
    if budget <= 0:
        return [list(turns[-1])]

    kept: list[list[ModelMessage]] = []
    used = 0
    for turn in reversed(turns):
        cost = estimate_tokens(turn)
        if kept and used + cost > budget:
            break
        kept.append(list(turn))
        used += cost
    kept.reverse()
    return kept or [list(turns[-1])]


def trim_history(
    messages: Sequence[ModelMessage],
    *,
    context_window: int,
    output_reserve: int,
    instructions: str = "",
    reserve_text: str = "",
) -> list[ModelMessage]:
    """按整轮裁剪历史，保留最新完整轮次与工具配对。"""

    turns = split_turns(messages)
    if not turns:
        return []
    budget = token_budget(
        context_window=context_window,
        output_reserve=output_reserve,
        instructions=instructions,
        reserve_text=reserve_text,
    )
    return _flatten(_keep_within_budget(turns, budget))


def bound_turns(
    messages: Sequence[ModelMessage], *, max_turns: int
) -> list[ModelMessage]:
    """只保留最近 ``max_turns`` 整轮，用于内存中的 prompt 轮数上限。

    磁盘 JSONL 保留完整记录；本函数只裁剪送入模型的上下文。
    """

    if max_turns <= 0:
        return []
    turns = split_turns(messages)
    if not turns:
        return []
    return _flatten(turns[-max_turns:])


# ---------------------------------------------------------------------------
# 模型 tokenizer（尽力而为）
# ---------------------------------------------------------------------------


def _supports_count_tokens(model: Model | None) -> bool:
    if model is None:
        return False
    return type(model).count_tokens is not Model.count_tokens


async def _count_tokens(
    model: Model,
    messages: Sequence[ModelMessage],
    model_settings: ModelSettings | None,
) -> int | None:
    try:
        usage = await model.count_tokens(
            list(messages), model_settings, ModelRequestParameters()
        )
    except Exception:
        # 网络 tokenizer 不可用（或实现抛错）时静默退回估算。
        return None
    total = getattr(usage, "total_tokens", None)
    return int(total) if isinstance(total, int) else None


async def trim_history_with_model(
    messages: Sequence[ModelMessage],
    *,
    model: Model | None = None,
    model_settings: ModelSettings | None = None,
    context_window: int,
    output_reserve: int,
    instructions: str = "",
    reserve_text: str = "",
) -> list[ModelMessage]:
    """先按估算裁剪；模型支持 ``count_tokens`` 时再校准一次。"""

    trimmed = trim_history(
        messages,
        context_window=context_window,
        output_reserve=output_reserve,
        instructions=instructions,
        reserve_text=reserve_text,
    )
    if not trimmed or model is None or not _supports_count_tokens(model):
        return trimmed

    budget = token_budget(
        context_window=context_window,
        output_reserve=output_reserve,
        instructions=instructions,
        reserve_text=reserve_text,
    )
    if budget <= 0:
        return trimmed

    turns = split_turns(trimmed)
    if len(turns) <= 1:
        # 最新一轮不可再裁；不必为了一个注定超限的请求调用 tokenizer。
        return trimmed

    total = await _count_tokens(model, trimmed, model_settings)
    if total is None or total <= budget:
        return trimmed

    kept = list(turns)
    while len(kept) > 1:
        kept.pop(0)
        candidate = _flatten(kept)
        total = await _count_tokens(model, candidate, model_settings)
        if total is None:
            # tokenizer 中途失败：回到纯估算结果。
            return trimmed
        if total <= budget:
            return candidate
    return _flatten(kept)
