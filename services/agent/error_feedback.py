"""上一轮失败 / 取消的 ``volatile`` 提醒。

失败、超时与取消的轮次不写 JSONL，模型在下一轮上下文里看不到这些反馈。宿主把每轮的
终态记成 :class:`LastOutcome`，下一轮组装时转成一条 :class:`Reminder`，交给
``services/agent/reminders.py`` 的注入通道渲染成 ``<system-reminder>``。

条目固定为 ``durability="volatile"``：只对紧接的下一轮可见，不写 ``turn`` 行，也不进入
模型历史。本模块是纯函数，不做 I/O，也不抛异常。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from services.agent.reminders import Reminder

OutcomeKind = Literal["ok", "failed", "cancelled", "timeout"]

#: 提醒条目在去重表里的 key；与 durable 条目共用同一命名空间。
ERROR_FEEDBACK_KEY = "prev_error"

#: 错误反馈比其他提醒更短暂也更要紧：预算不够时优先保留这一条。
ERROR_FEEDBACK_PRIORITY = 10

#: 注入文本里保留的错误摘要上限，避免异常消息撑爆提醒预算。
_MAX_MESSAGE_CHARS = 200


@dataclass(frozen=True, slots=True)
class LastOutcome:
    """一次运行的终态摘要；``ok`` 表示没有待反馈的错误。"""

    kind: OutcomeKind
    code: str | None = None
    message: str | None = None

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


def feedback_reminder(outcome: LastOutcome | None) -> Reminder | None:
    """把终态转成一条 volatile 提醒；没有可反馈内容时返回 ``None``。"""

    if outcome is None:
        return None
    text = render_outcome(outcome)
    if text is None:
        return None
    return Reminder(
        key=ERROR_FEEDBACK_KEY,
        text=text,
        priority=ERROR_FEEDBACK_PRIORITY,
        durability="volatile",
    )


__all__ = [
    "ERROR_FEEDBACK_KEY",
    "ERROR_FEEDBACK_PRIORITY",
    "LastOutcome",
    "OutcomeKind",
    "feedback_reminder",
    "render_outcome",
]
