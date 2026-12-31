"""Map Agent events onto DDUI stream items and in-game tellraw.

``TextDelivery`` is the ``EventSink`` handed to ``AgentApplication.submit``.
It performs two independent jobs:

* publish compact dictionaries on the connection's :class:`ConnectionEventBus`
  for the DDUI ``host.events`` stream;
* stream each answer once to the player or the world via tellraw.

Tellraw flushes at sentence boundaries (or roughly every 80 characters) so a
long answer starts appearing before the model finishes, while the completion
event carries the committed answer exactly once.  No keys, secrets or full usage
dictionaries are published.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from mcbe_ws_sdk import FlowControlSettings
from mcbe_ws_sdk.gateway.connection import ConnectionState

from config.logging import get_logger
from services.agent.events import (
    AgentEvent,
    Notice,
    RunCompleted,
    RunFailed,
    TextDelta,
    ThinkingDelta,
    ToolStatus,
)
from services.gateway.events import ConnectionEventBus
from services.gateway.sink import build_outbound_delivery

logger = get_logger(__name__)

TellrawSender = Callable[[str, str], Awaitable[None]]


class DeliverySender(Protocol):
    async def __call__(self, text: str, color: str, source: str = ..., /) -> None: ...


_SENTENCE_BOUNDARIES = frozenset("。！？!?\n")
_FLUSH_THRESHOLD = 80
_DEFAULT_AGENT_COLOR = "§a"
_DEFAULT_ERROR_COLOR = "§c"
_TOOL_COLOR = "§e"
# 标记行用暗青，思考正文用浅灰，两者区分开。
_THINKING_COLOR = "§3"
_THINKING_TEXT_COLOR = "§7"
# 思考块用标记行包裹，方便客户端识别；不再加中文前缀。
_THINKING_START = "|thinking-start|"
_THINKING_END = "|thinking-end|"


def _format_tool_notice(tool_name: str, detail: str | None) -> str:
    """Render a started tool call as ``name + compact args``."""
    name = tool_name or "tool"
    return f"🔧 {name} {detail}" if detail else f"🔧 {name}"


def _compact_usage(usage: Any) -> dict[str, int]:
    """Reduce a usage dict to ``{"i": input, "o": output}``."""
    if not isinstance(usage, dict):
        return {"i": 0, "o": 0}
    input_tokens = usage.get("input_tokens")
    if input_tokens is None:
        input_tokens = usage.get("request_tokens", usage.get("i"))
    output_tokens = usage.get("output_tokens")
    if output_tokens is None:
        output_tokens = usage.get("response_tokens", usage.get("o"))
    return {"i": int(input_tokens or 0), "o": int(output_tokens or 0)}


def make_tellraw_sender(
    state: ConnectionState | None,
    flow: FlowControlSettings,
    *,
    target: str,
    source: str = "agent",
    log_raw: bool = False,
    require_submission: bool = False,
) -> DeliverySender:
    """Use the caller's source unless a delivery event supplies a more specific one."""

    async def send(text: str, color: str = "", event_source: str = source) -> None:
        delivery = build_outbound_delivery(state, flow, log_raw=log_raw) if state is not None else None
        if state is None or delivery is None:
            if require_submission:
                raise RuntimeError("private delivery unavailable")
            return
        try:
            count = await delivery.send_tellraw(
                text,
                color=color,
                source=event_source,
                target=target,
            )
            if require_submission and not count:
                raise RuntimeError("no private payload submitted")
        except Exception as exc:  # noqa: BLE001 - ordinary chat is best effort
            if require_submission:
                raise
            logger.warning(
                "agent_tellraw_failed",
                connection_id=str(state.id),
                error_type=type(exc).__name__,
            )

    return send


class TextDelivery:
    """Translate one Agent run's events into stream items and tellraw."""

    def __init__(
        self,
        *,
        player_name: str,
        conversation_id: str,
        bus: ConnectionEventBus | None = None,
        tellraw: Callable[[str, str, str], Awaitable[None]] | None = None,
        broadcast: TellrawSender | None = None,
        info_color: str = "§b",
        agent_color: str = _DEFAULT_AGENT_COLOR,
        error_color: str = _DEFAULT_ERROR_COLOR,
    ) -> None:
        self._player_name = player_name
        self._conversation_id = conversation_id
        self._bus = bus
        self._tellraw = tellraw
        self._broadcast = broadcast
        # 提交和模型分别在两个任务中发送，短回复不能插进长提问的 SDK 分片。
        self._broadcast_lock = asyncio.Lock()
        self._info_color = info_color
        self._agent_color = agent_color
        self._error_color = error_color
        self.reset()

    async def announce_question(self, text: str) -> None:
        if self._broadcast is not None:
            async with self._broadcast_lock:
                await self._broadcast(f"{self._player_name}§7 问 AI：§r{text}", self._info_color)

    async def _send_answer(self, text: str) -> None:
        if self._broadcast is None:
            self._sent_text = True
            await self._send_tellraw(text, self._agent_color, "agent")
            return
        async with self._broadcast_lock:
            # 换行、标点或长度触发的续发仍属于同一条回复。
            if not self._sent_text and text.strip():
                text = f"AI §7→ {self._info_color}{self._player_name}§7：{self._agent_color}{text}"
                self._sent_text = True
            await self._broadcast(text, self._agent_color)

    def reset(self) -> None:
        """Clear the previous run's streaming state before a queued follow-up."""

        self._pending = ""
        self._sent_text = False
        self._thinking_pending = ""
        self._thinking_open = False

    async def __call__(self, event: AgentEvent) -> None:
        await self.handle(event)

    async def handle(self, event: AgentEvent) -> None:
        if isinstance(event, TextDelta):
            await self._on_delta(event)
        elif isinstance(event, ThinkingDelta):
            await self._on_thinking(event)
        elif isinstance(event, ToolStatus):
            await self._on_tool(event)
        elif isinstance(event, RunCompleted):
            await self._on_completed(event)
        elif isinstance(event, RunFailed):
            await self._on_failed(event)
        elif isinstance(event, Notice):
            await self._on_notice(event)

    async def _on_delta(self, event: TextDelta) -> None:
        # 正文开始前先收尾思考块，避免答案被包在标记里面。
        await self._finish_thinking()
        self._pending += event.text
        self._publish(
            {
                "type": "text.delta",
                "player_name": event.player_name,
                "conversation_id": event.conversation_id,
                "response_id": event.response_id,
                "text": event.text,
            }
        )
        if self._should_flush(event.text, self._pending):
            await self._flush()

    async def _on_thinking(self, event: ThinkingDelta) -> None:
        # 思考内容只出现在游戏内 tellraw，不进入 DDUI 事件流。
        self._thinking_pending += event.text
        if self._should_flush(event.text, self._thinking_pending):
            await self._flush_thinking()

    async def _on_tool(self, event: ToolStatus) -> None:
        await self._finish_thinking()
        await self._flush()
        self._publish(
            {
                "type": "tool.status",
                "player_name": event.player_name,
                "conversation_id": event.conversation_id,
                "response_id": event.response_id,
                "tool_name": event.tool_name,
                "state": event.state,
                "detail": event.detail,
            }
        )
        if event.state == "started":
            # 工具前的说明不算下一次模型回复的流式正文。
            self._sent_text = False
            await self._send_tellraw(
                _format_tool_notice(event.tool_name, event.detail), _TOOL_COLOR
            )

    async def _on_completed(self, event: RunCompleted) -> None:
        await self._finish_thinking()
        await self._flush()
        if not self._sent_text and event.text:
            # Some non-streaming paths only surface the text on the final
            # result; make sure the in-game answer is not lost.
            await self._send_answer(event.text)
        self._publish(
            {
                "type": "text.done",
                "player_name": event.player_name,
                "conversation_id": event.conversation_id,
                "response_id": event.response_id,
                # 流式预览可能包含改口前的内容；完成帧与已落盘的答复一致。
                "text": event.text,
                "usage": _compact_usage(event.usage),
            }
        )

    async def _on_failed(self, event: RunFailed) -> None:
        await self._finish_thinking()
        await self._flush()
        self._publish(
            {
                "type": "text.failed",
                "player_name": event.player_name,
                "conversation_id": event.conversation_id,
                "response_id": event.response_id,
                "code": event.code,
                "message": event.message,
            }
        )
        # #stop 已向本人回复一次；每个取消的请求仍须独立结束 DDUI 文本流。
        if event.code != "CANCELLED":
            await self._send_tellraw(event.message, self._error_color, "agent_error")

    async def _on_notice(self, event: Notice) -> None:
        # 独立提示（压缩开始 / 降级等）：只发灰色 tellraw，不发布 DDUI 事件，
        # 也不进入答案流。
        await self._send_tellraw(event.text, _THINKING_TEXT_COLOR)

    def _should_flush(self, latest: str, pending: str) -> bool:
        if any(char in _SENTENCE_BOUNDARIES for char in latest):
            return True
        return len(pending) >= _FLUSH_THRESHOLD

    async def _flush(self) -> None:
        if not self._pending:
            return
        text, self._pending = self._pending, ""
        await self._send_answer(text)

    async def _flush_thinking(self) -> None:
        if not self._thinking_pending:
            return
        text, self._thinking_pending = self._thinking_pending, ""
        if not self._thinking_open:
            self._thinking_open = True
            await self._send_tellraw(_THINKING_START, _THINKING_COLOR)
        await self._send_tellraw(text, _THINKING_TEXT_COLOR)

    async def _finish_thinking(self) -> None:
        """Close an open thinking block, if one has content."""
        await self._flush_thinking()
        if not self._thinking_open:
            return
        self._thinking_open = False
        await self._send_tellraw(_THINKING_END, _THINKING_COLOR)

    async def _send_tellraw(self, text: str, color: str, source: str = "agent_notice") -> None:
        if self._tellraw is None:
            return
        await self._tellraw(text, color, source)

    def _publish(self, item: dict[str, object]) -> None:
        if self._bus is not None:
            self._bus.publish(item)


__all__ = ["TextDelivery", "make_tellraw_sender"]
