"""Host ``ConnectionHook`` for MCBEWS/2.

The SDK calls these five hooks after protocol negotiation:

* ``on_connected``      – ``READY_V2`` reached; create host state, notify the
  addon and greet the players.
* ``on_disconnected``   – cancel in-flight Agent runs, close the event bus and
  drop the connection state.
* ``on_player_message`` – route in-game commands / free chat.
* ``on_command_response`` / ``on_error`` – observability only.

Hooks never await the model or a bridge round-trip: ``AgentApplication.submit``
enqueues work and returns immediately.  The agent streams results later.
"""

from __future__ import annotations

from typing import Any

from mcbe_ws_sdk import FlowControlSettings, NoOpHook
from mcbe_ws_sdk.command.registry import ParsedCommand
from mcbe_ws_sdk.gateway.connection import ConnectionState
from mcbe_ws_sdk.protocol.minecraft import (
    MinecraftCommandResponse,
    MinecraftErrorFrame,
    PlayerMessageEvent,
)

from _version import __version__
from config.logging import get_logger
from config.settings import Settings
from services.gateway.agent_gateway import V2SnapshotGateway
from services.gateway.command_handlers import HostCommandHandlers
from services.gateway.delivery import make_tellraw_sender
from services.gateway.events import EventBusRegistry
from services.gateway.session_store import HostSessionStore

logger = get_logger(__name__)

_EXTERNAL_SENDERS = frozenset({"外部", "External", "external"})
_AI_TAG = "@AI"


class HostConnectionHook(NoOpHook):
    """Wire host sessions, commands and the Agent application into the SDK."""

    def __init__(
        self,
        *,
        settings: Settings,
        sessions: HostSessionStore,
        buses: EventBusRegistry,
        handlers: HostCommandHandlers,
        agent_app: Any,
        snapshots: V2SnapshotGateway,
        flow: FlowControlSettings,
        log_raw: bool = False,
    ) -> None:
        self._settings = settings
        self._sessions = sessions
        self._buses = buses
        self._handlers = handlers
        self._agent_app = agent_app
        self._snapshots = snapshots
        self._flow = flow
        self._log_raw = log_raw

    # -- lifecycle ------------------------------------------------------------

    async def on_connected(self, state: ConnectionState) -> None:
        self._sessions.create(state.id)
        self._buses.get_or_create(state.id)

        await self._snapshots.notify_addon_ready(state.id)

        sender = make_tellraw_sender(
            state, self._flow, target="@a", log_raw=self._log_raw
        )
        await sender(self._welcome_text(state), self._settings.minecraft.info_color)

        if self._settings.dev_mode:
            logger.info(
                "dev_mode_auto_auth",
                connection_id=str(state.id),
                message="开发模式: 自动认证",
            )
        logger.info("client_connected", connection_id=str(state.id))

    async def on_disconnected(self, state: ConnectionState) -> None:
        try:
            await self._agent_app.cancel_connection(state.id)
        except Exception as exc:  # noqa: BLE001 - teardown must continue
            logger.warning(
                "agent_cancel_on_disconnect_failed",
                connection_id=str(state.id),
                error_type=type(exc).__name__,
            )
        self._buses.close(state.id)
        self._sessions.remove(state.id)
        logger.info("client_disconnected", connection_id=str(state.id))

    # -- inbound --------------------------------------------------------------

    async def on_player_message(
        self,
        state: ConnectionState,
        player_event: PlayerMessageEvent,
        parsed: ParsedCommand | None = None,
    ) -> None:
        if player_event.sender in _EXTERNAL_SENDERS:
            return
        await self._dispatch(state, player_event, parsed)

    async def on_command_response(
        self, state: ConnectionState, response: MinecraftCommandResponse
    ) -> None:
        logger.debug(
            "command_response",
            connection_id=str(state.id),
            request_id=response.request_id,
        )

    async def on_error(self, state: ConnectionState, error: MinecraftErrorFrame) -> None:
        logger.warning(
            "mcbe_protocol_error",
            connection_id=str(state.id),
            request_id=error.request_id,
        )

    # -- routing --------------------------------------------------------------

    async def _dispatch(
        self,
        state: ConnectionState,
        event: PlayerMessageEvent,
        parsed: ParsedCommand | None,
    ) -> None:
        player_name = event.sender

        if parsed is not None:
            if parsed.type == "login":
                await self._handlers.handle_login(
                    state, parsed.content, player_name=player_name
                )
                return
            if not self._handlers.check_auth(state):
                await self._handlers.reply_not_logged_in(
                    state, player_name=player_name
                )
                return
            await self._handlers.handle_command(
                state,
                parsed.type,
                parsed.content,
                player_name=player_name,
            )
            return

        if not self._handlers.check_auth(state):
            return

        message = event.message.strip()
        if not message:
            return

        tag_index = message.upper().find(_AI_TAG)
        if tag_index != -1:
            content = message[tag_index + len(_AI_TAG) :].strip()
            if content:
                await self._handlers.handle_chat(
                    state, content, player_name=player_name
                )
            return

        session = self._sessions.get(state.id)
        if session is not None and session.player(player_name).continuous_mode:
            await self._handlers.handle_chat(
                state, message, player_name=player_name
            )

    # -- helpers --------------------------------------------------------------

    def _welcome_text(self, state: ConnectionState) -> str:
        mc = self._settings.minecraft
        provider, model = self._settings.provider_label()
        help_prefix = self._help_prefix()
        try:
            return mc.welcome_message_template.format(
                version=__version__,
                connection_id=str(state.id)[:8],
                provider=provider,
                model=model,
                help_command=help_prefix,
            )
        except (KeyError, IndexError, ValueError):
            logger.warning("welcome_template_invalid", connection_id=str(state.id))
            return f"成功连接 MCBE AI Agent v{__version__}（{provider}/{model}）"

    def _help_prefix(self) -> str:
        for prefix, item in self._settings.minecraft.commands.items():
            if isinstance(item, str):
                if item == "help":
                    return prefix
            elif item.type == "help":
                return prefix
        return "帮助"


__all__ = ["HostConnectionHook"]
