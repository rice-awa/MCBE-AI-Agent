"""上一轮失败 / 取消的 ``volatile`` 提醒。

中断轨迹单独进入 JSONL。宿主把每轮的
终态记成 :class:`LastOutcome`，下一轮组装时转成一条 :class:`Reminder`，交给
``services/agent/reminders.py`` 的注入通道渲染成 ``<system-reminder>``。

条目固定为 ``durability="volatile"``：只对紧接的下一轮可见，不写 ``turn`` 行，也不进入
模型历史。本模块是纯函数，不做 I/O，也不抛异常。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from typing import Literal

from config.redaction import before_sensitive_field, redact_login
from services.agent.context import estimate_text_tokens
from services.agent.progress.store import summary
from services.agent.reminders import Reminder, build_reminder_text

OutcomeKind = Literal["ok", "failed", "cancelled", "timeout"]

#: 提醒条目在去重表里的 key；与 durable 条目共用同一命名空间。
ERROR_FEEDBACK_KEY = "prev_error"

#: 错误反馈比其他提醒更短暂也更要紧：预算不够时优先保留这一条。
ERROR_FEEDBACK_PRIORITY = 10

#: 注入文本里保留的错误摘要上限，避免异常消息撑爆提醒预算。
_MAX_MESSAGE_CHARS = 200


_TOKEN_UNIT = re.compile(r"(?i)(?<![\w-])tokens?[ \t]+(?=消耗|用量|预算|开销|上限|费用)")
_CREDENTIAL = re.compile(r"密码|密钥|凭据|口令|bearer\s|sk-[\w-]+|eyJ[\w-]+\.[\w-]+\.", re.I)


def interrupted_prompt(text: str) -> str:
    """保留原文和格式；凭据字段之后的内容不进入中断历史。"""
    safe = redact_login(text)
    # 等长遮住计量单位，避免误删“token 消耗”之后的玩家指令。
    masked = _TOKEN_UNIT.sub(lambda m: " " * len(m[0]), safe)
    prefix = before_sensitive_field(_CREDENTIAL.split(masked, maxsplit=1)[0])
    return safe[:len(prefix)] + "[REDACTED]" if len(prefix) < len(safe) else safe


def request_hint(text: str) -> str:
    """沿用进度摘要的凭据、代码过滤；省略号也标明整条无法引用的情况。"""

    text = _TOKEN_UNIT.sub("词元", text)
    safe = summary(before_sensitive_field(text), limit=192)
    normalized = " ".join(text.split()).replace("<", "＜").replace(">", "＞")
    return safe if safe and safe == normalized else safe + "…"


@dataclass(frozen=True, slots=True)
class LastOutcome:
    """一次运行的终态摘要；``ok`` 表示没有待反馈的错误。"""

    kind: OutcomeKind
    code: str | None = None
    message: str | None = None
    hints: tuple[tuple[str, str], ...] = ()

    def with_request(
        self, previous: LastOutcome | None, text: str, delivered: tuple[str, ...],
    ) -> LastOutcome:
        if self.kind == "ok":
            return self
        hints = list(previous.hints) if previous else []
        # 折叠连续追问，不按口令推断意图。超限时只保留连续的近期消息，
        # 避免跳过中间的撤回或变更，却仍将最早的请求列为起点。
        for label, hint in [("请求", request_hint(text)), *(("补充", item) for item in delivered)]:
            if not hints or hints[-1][1] != hint:
                hints.append((label, hint))
        if len(hints) > 5:
            hints = [("省略", "…"), *hints[-4:]]
        return replace(self, hints=tuple(hints))

    @classmethod
    def from_error(
        cls, code: str | None, message: str | None
    ) -> LastOutcome:
        """把失败终态映射成缓存条目；``TIMEOUT`` / ``CANCELLED`` 有独立 kind。"""

        normalized = (code or "").strip().upper()
        if normalized in {"TIMEOUT", "IDLE_TIMEOUT", "REQUEST_TIMEOUT"}:
            kind: OutcomeKind = "timeout"
        elif normalized == "CANCELLED":
            kind = "cancelled"
        else:
            kind = "failed"
        return cls(kind=kind, code=code or None, message=message or None)

    @classmethod
    def cancelled(cls) -> LastOutcome:
        return cls(kind="cancelled", code="CANCELLED", message="本次请求已取消")

    @classmethod
    def ok(cls) -> LastOutcome:
        return cls(kind="ok")


def render_outcome(outcome: LastOutcome) -> str | None:
    """渲染面向模型的一句话摘要；``ok`` 返回 ``None``。"""

    if outcome.kind == "ok":
        return None
    if outcome.kind == "cancelled":
        return "上一轮对话被中断(#stop/CANCELLED)，未完成。"
    if outcome.kind == "timeout":
        return f"上一轮对话因超时({outcome.code or 'TIMEOUT'})中断。"

    code = outcome.code or "LLM_ERROR"
    message = (outcome.message or "").strip().rstrip("。") or "模型调用失败"
    if len(message) > _MAX_MESSAGE_CHARS:
        message = message[:_MAX_MESSAGE_CHARS].rstrip() + "…"
    return f"上一轮对话失败({code})：{message}。"


def feedback_reminder(
    outcome: LastOutcome | None, *, max_tokens: int = 2048, can_read_progress: bool = False,
) -> Reminder | None:
    """把终态转成一条 volatile 提醒；没有可反馈内容时返回 ``None``。"""

    if outcome is None:
        return None
    text = render_outcome(outcome)
    if text is None:
        return None
    reason = Reminder(
        key=ERROR_FEEDBACK_KEY,
        text=text,
        priority=ERROR_FEEDBACK_PRIORITY,
        durability="volatile",
    )

    if not outcome.hints:
        if can_read_progress:
            return replace(reason, text=text + " 续做前可用 todo(read) 核对相关回执。")
        return reason
    check = "现场或 todo(read) 中的相关回执" if can_read_progress else "现场"
    guidance = (
        "以下是中断前玩家消息的摘录（按时间顺序），仅作背景，以本轮消息为准。"
        "新问题不要续做旧任务。若要续做，先核对" + check + "，操作可能已部分生效，不要盲目重放。"
        "省略号表示内容不全；有省略或目标、授权不清时，续做前先向玩家确认。"
    )
    # 通道总会保留优先级最高的条目；因此扩展前须连同标签一起计费。
    for limit in (None, 32):
        lines = []
        for label, hint in outcome.hints:
            if limit is not None and len(hint) > limit:
                hint = hint[:limit] + "…"
            lines.append(f"{label}：{json.dumps(hint, ensure_ascii=False)}")
        candidate = replace(reason, text="\n".join([text, guidance, *lines]))
        rendered = build_reminder_text([candidate], max_tokens=max_tokens)
        if rendered and estimate_text_tokens(rendered) <= max_tokens:
            return candidate
    return reason


__all__ = [
    "ERROR_FEEDBACK_KEY",
    "ERROR_FEEDBACK_PRIORITY",
    "LastOutcome",
    "OutcomeKind",
    "feedback_reminder",
    "render_outcome",
    "interrupted_prompt",
    "request_hint",
]
