"""Host business capabilities registered on ``server.v2``.

The product addon calls these methods over MCBEWS/2:

* ``host.chat.submit``    – submit one chat turn; returns immediately
* ``host.session.request`` – conversation management
* ``host.events`` stream   – connection-scoped event feed for the DDUI

Handlers must stay fast.  They never await the model: ``AgentApplication.submit``
only enqueues work and returns a :class:`SubmitResult`.  LLM streaming arrives
later through the ``EventSink`` handed to the application.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from typing import Any
from uuid import UUID

from mcbe_ws_sdk import (
    CapabilityContext,
    CapabilityRegistry,
    ConnectionManager,
    FlowControlSettings,
    StreamRegistry,
)

from config.logging import get_logger
from config.settings import Settings
from core.session import DEFAULT_CONVERSATION_ID, normalize_conversation_id
from services.gateway.delivery import TextDelivery, make_tellraw_sender
from services.gateway.events import EventBusRegistry
from services.gateway.session_store import HostSessionStore

logger = get_logger(__name__)

SESSION_ACTIONS = frozenset(
    {"list", "new", "switch", "save", "restore", "delete", "clear", "status", "saved"}
)


def _error(code: str, message: str) -> dict[str, object]:
    return {"ok": False, "error": {"code": code, "message": message}}


def _connection_id(context: CapabilityContext) -> UUID | None:
    raw = context.connection_id
    if not raw:
        return None
    try:
        return UUID(raw)
    except (TypeError, ValueError):
        return None


def _text(payload: Mapping[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str):
        return ""
    return value.strip()


class HostBusiness:
    """Register and serve the host's MCBEWS/2 business surface."""

    def __init__(
        self,
        *,
        registry: CapabilityRegistry,
        streams: StreamRegistry,
        manager: ConnectionManager | None,
        sessions: HostSessionStore,
        buses: EventBusRegistry,
        agent_app: Any,
        settings: Settings,
        flow: FlowControlSettings,
        log_raw: bool = False,
    ) -> None:
        self._registry = registry
        self._streams = streams
        self._manager = manager
        self._sessions = sessions
        self._buses = buses
        self._agent_app = agent_app
        self._settings = settings
        self._flow = flow
        self._log_raw = log_raw

    def register(self) -> None:
        """Register capabilities and the ``host.events`` stream."""
        self._registry.register("host.chat.submit", self._handle_chat_submit)
        self._registry.register("host.session.request", self._handle_session_request)
        self._streams.register("host.events", self._handle_events_stream)

    # -- capabilities ---------------------------------------------------------

    async def _handle_chat_submit(
        self,
        _name: str,
        payload: Mapping[str, Any],
        context: CapabilityContext,
    ) -> dict[str, Any]:
        connection_id = _connection_id(context)
        if connection_id is None:
            return _error("INVALID_CONNECTION", "connection id is missing")

        player_name = _text(payload, "player_name")
        message = _text(payload, "message")
        if not player_name:
            return _error("INVALID_PARAMS", "player_name is required")
        if not message:
            return _error("INVALID_PARAMS", "message is required")

        session = self._sessions.get(connection_id)
        if session is None:
            return _error("UNKNOWN_CONNECTION", "connection is not registered")
        if not (session.authenticated or self._settings.dev_mode):
            return _error("UNAUTHORIZED", "login required")

        player = session.player(player_name)
        conversation_id = normalize_conversation_id(
            _text(payload, "conversation_id") or player.active_conversation_id
        )
        sink = self._build_sink(connection_id, player_name, conversation_id)

        result = self._agent_app.submit(
            connection_id=connection_id,
            player_name=player_name,
            conversation_id=conversation_id,
            text=message,
            sink=sink,
            provider_name=player.current_provider,
            context_enabled=player.context_enabled,
        )
        return {
            "ok": True,
            "accepted": bool(result.accepted),
            "reason": result.reason,
            "response_id": result.response_id,
        }

    async def _handle_session_request(
        self,
        _name: str,
        payload: Mapping[str, Any],
        context: CapabilityContext,
    ) -> dict[str, Any]:
        connection_id = _connection_id(context)
        if connection_id is None:
            return _error("INVALID_CONNECTION", "connection id is missing")

        player_name = _text(payload, "player_name")
        action = _text(payload, "action").lower()
        if not player_name:
            return _error("INVALID_PARAMS", "player_name is required")
        if action not in SESSION_ACTIONS:
            return _error("INVALID_PARAMS", f"unsupported session action: {action or '<empty>'}")

        session = self._sessions.get(connection_id)
        if session is None:
            return _error("UNKNOWN_CONNECTION", "connection is not registered")
        if not (session.authenticated or self._settings.dev_mode):
            return _error("UNAUTHORIZED", "login required")

        player = session.player(player_name)
        conversation_id = _text(payload, "conversation_id") or None
        session_id = _text(payload, "session_id") or None

        result = await self._agent_app.session(
            connection_id=connection_id,
            player_name=player_name,
            action=action,
            conversation_id=conversation_id,
            session_id=session_id,
        )
        if not result.ok:
            return {
                "ok": False,
                "action": action,
                "error": {
                    "code": result.error_code or "SESSION_FAILED",
                    "message": result.error_message or "session operation failed",
                },
            }

        data = result.data or {}
        updated_conversation = data.get("conversation_id") or data.get(
            "active_conversation_id"
        )
        if isinstance(updated_conversation, str) and updated_conversation:
            player.active_conversation_id = normalize_conversation_id(updated_conversation)
        elif action == "delete":
            deleted = data.get("deleted_conversation_id")
            if isinstance(deleted, str) and deleted == player.conversation():
                player.active_conversation_id = DEFAULT_CONVERSATION_ID
        self._publish(
            connection_id,
            {
                "type": "session.changed",
                "player_name": player_name,
                "conversation_id": player.conversation(),
                "data": data,
            },
        )
        return {"ok": True, "action": action, "data": data}

    # -- stream ---------------------------------------------------------------

    async def _handle_events_stream(
        self,
        _name: str,
        _params: Mapping[str, Any],
        context: CapabilityContext,
    ) -> AsyncIterator[dict[str, object]]:
        connection_id = _connection_id(context)
        if connection_id is None:
            return
        bus = self._buses.get(connection_id)
        if bus is None:
            return
        async for item in bus.subscribe():
            yield item

    # -- helpers --------------------------------------------------------------

    def _build_sink(
        self,
        connection_id: UUID,
        player_name: str,
        conversation_id: str,
    ) -> TextDelivery:
        state = (
            self._manager.get_connection(connection_id)
            if self._manager is not None
            else None
        )
        tellraw = make_tellraw_sender(
            state,
            self._flow,
            target=player_name or "@a",
            log_raw=self._log_raw,
        )
        return TextDelivery(
            player_name=player_name,
            conversation_id=conversation_id,
            bus=self._buses.get_or_create(connection_id),
            tellraw=tellraw,
            agent_color=self._settings.minecraft.agent_color,
            error_color=self._settings.minecraft.error_color,
        )

    def _publish(self, connection_id: UUID, item: dict[str, object]) -> None:
        bus = self._buses.get(connection_id)
        if bus is not None:
            bus.publish(item)


__all__ = ["HostBusiness", "SESSION_ACTIONS"]
