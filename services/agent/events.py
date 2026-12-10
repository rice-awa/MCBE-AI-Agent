"""Agent 运行向宿主发出的事件。

Gateway 负责把它们映射到聊天 tellraw 与 MCBEWS/2 文本流；Agent 不导入
SDK DTO 或分片逻辑。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

ToolState = Literal["started", "completed", "failed"]


@dataclass(frozen=True, slots=True)
class TextDelta:
    player_name: str
    conversation_id: str
    response_id: str
    text: str


@dataclass(frozen=True, slots=True)
class ThinkingDelta:
    player_name: str
    conversation_id: str
    response_id: str
    text: str


@dataclass(frozen=True, slots=True)
class ToolStatus:
    player_name: str
    conversation_id: str
    response_id: str
    tool_name: str
    state: ToolState
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class RunCompleted:
    player_name: str
    conversation_id: str
    response_id: str
    text: str
    usage: dict[str, int]


@dataclass(frozen=True, slots=True)
class RunFailed:
    player_name: str
    conversation_id: str
    response_id: str
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class Notice:
    """不进入答案流的独立提示（如压缩开始 / 降级），由宿主渲染为灰色 tellraw。"""

    player_name: str
    conversation_id: str
    response_id: str
    text: str


AgentEvent = TextDelta | ThinkingDelta | ToolStatus | RunCompleted | RunFailed | Notice
EventSink = Callable[[AgentEvent], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class SubmitResult:
    """聊天提交的即时结果。"""

    accepted: bool
    reason: str = ""
    response_id: str | None = None

    @classmethod
    def ok(cls, response_id: str) -> SubmitResult:
        return cls(accepted=True, reason="ACCEPTED", response_id=response_id)

    @classmethod
    def steered(cls) -> SubmitResult:
        """已注入活跃 run；不创建新 task / response_id。"""

        return cls(accepted=True, reason="STEERED")

    @classmethod
    def busy(cls) -> SubmitResult:
        return cls(accepted=False, reason="BUSY")

    @classmethod
    def rejected(cls, reason: str) -> SubmitResult:
        return cls(accepted=False, reason=reason)


@dataclass(frozen=True, slots=True)
class SessionResult:
    """会话操作的统一结果。"""

    ok: bool
    action: str
    data: dict[str, object] | None = None
    error_code: str | None = None
    error_message: str | None = None
