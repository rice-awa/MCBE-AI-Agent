"""确定性的上下文裁剪。

规则刻意保持简单、可测试：

* 一轮从包含 ``UserPromptPart`` 的 ``ModelRequest`` 开始，工具调用与工具结果
  属于同一轮；
* 只按整轮裁剪，永不拆散工具调用与工具结果的配对；
* 预算 = ``context_window - output_reserve - estimate(instructions) - estimate(reserve_text)
  - reserve_tokens``；
* 预算不足时至少保留最新一轮。

``reserve_tokens`` 给独立于历史的结构化预留（脚本故障诊断的实际渲染文本）占位：它
在裁剪前就已知上限，不需要先渲染。普通提醒文本继续走 ``reserve_text``。

``trim_history`` 是纯函数，在压缩失败或摘要过期时按预算裁剪请求副本：不落盘、不改写
JSONL，下一轮仍从全量历史重新尝试压缩。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    RetryPromptPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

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
    if isinstance(part, ToolReturnPart):
        return str(part.content)
    if isinstance(part, ToolCallPart):
        return str(part.args or "")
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
    reserve_tokens: int = 0,
) -> int:
    """本轮可用于历史消息的 token 预算。

    ``reserve_text`` 是为最终 prompt 追加的文本（例如 ``<system-reminder>``）预留的
    额度；``reserve_tokens`` 是已经知道上限的结构化预留（脚本故障诊断）。
    两者都只参与预算计算，不改变裁剪算法。
    """

    return (
        context_window
        - output_reserve
        - estimate_text_tokens(instructions)
        - estimate_text_tokens(reserve_text)
        - max(0, reserve_tokens)
    )


# ---------------------------------------------------------------------------
# 分轮
# ---------------------------------------------------------------------------


def is_user_request(message: ModelMessage) -> bool:
    if not isinstance(message, ModelRequest):
        return False
    # 修复后的工具回执可能与补充或中断标记合并，不能在调用与回执之间切开。
    return any(isinstance(part, UserPromptPart) for part in message.parts) and not any(
        isinstance(part, (ToolReturnPart, RetryPromptPart)) for part in message.parts
    )


def split_turns(messages: Sequence[ModelMessage]) -> list[list[ModelMessage]]:
    """把消息切成整轮；工具返回与后续响应跟随当前轮。"""

    turns: list[list[ModelMessage]] = []
    current: list[ModelMessage] = []
    for message in messages:
        if is_user_request(message):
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
    reserve_tokens: int = 0,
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
        reserve_tokens=reserve_tokens,
    )
    return _flatten(_keep_within_budget(turns, budget))

