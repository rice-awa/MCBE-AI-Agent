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

Chat is triggered by a ``chat_mentions`` marker (``@ai`` / full-width ``＠ai``,
case-insensitive) anywhere in the message, or by a configured chat prefix such
as ``AI`` / ``AI 聊天`` / ``Assistant chat``.  Ordinary chat that is neither a
mention nor a recognised command never reaches the model.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any
from uuid import UUID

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
from services.gateway.auth import token_renewal_interval
from services.gateway.command_handlers import HostCommandHandlers
from services.gateway.delivery import make_tellraw_sender
from services.gateway.events import EventBusRegistry
from services.gateway.session_store import HostSessionStore

logger = get_logger(__name__)

_EXTERNAL_SENDERS = frozenset({"外部", "External", "external"})


def _matches_token(message: str, token: str) -> bool:
    """Whole-word token match, mirroring the SDK ``CommandRegistry`` rule."""

    if message == token:
        return True
    if not message.startswith(token):
        return False
    return len(message) > len(token) and message[len(token)].isspace()


def chat_prefixes(settings: Settings) -> tuple[str, ...]:
    """All chat-trigger prefixes, longest first.

    The canonical shape is the ``ai`` root aliases plus the ``ai × chat`` child
    combinations (``AI``, ``Assistant``, ``AI 聊天``, ``Assistant chat``, …).
    If a custom tree has no ``ai`` root, every node typed ``chat`` contributes
    its aliases so mentions still strip a sensible prefix.
    """

    tree = settings.minecraft.command_tree
    prefixes: list[str] = []
    root = tree.get("ai")
    if root is not None:
        prefixes.extend(root.aliases)
        chat_child = root.children.get("chat")
        if chat_child is not None:
            prefixes.extend(
                f"{root_alias} {chat_alias}"
                for root_alias in root.aliases
                for chat_alias in chat_child.aliases
            )
    else:
        for node in tree.values():
            if node.type == "chat":
                prefixes.extend(node.aliases)

    unique = dict.fromkeys(prefixes)
    return tuple(sorted(unique, key=len, reverse=True))


def find_mention(
    message: str, mentions: list[str]
) -> tuple[int, str] | None:
    """Return ``(index, marker)`` of the earliest case-insensitive mention."""

    lowered = message.lower()
    best: tuple[int, str] | None = None
    for mention in mentions:
        if not mention:
            continue
        index = lowered.find(mention.lower())
        if index < 0:
            continue
        if best is None or index < best[0] or (
            index == best[0] and len(mention) > len(best[1])
        ):
            best = (index, mention)
    return best


def strip_mention(message: str, index: int, marker: str) -> str:
    """Remove the first occurrence of ``marker`` at ``index`` and trim."""

    return (message[:index] + message[index + len(marker) :]).strip()


def strip_chat_prefix(message: str, prefixes: tuple[str, ...]) -> str:
    """Strip the longest leading chat prefix that matches on a word boundary."""

    for prefix in prefixes:  # already longest-first
        if _matches_token(message, prefix):
            return message[len(prefix) :].strip()
    return message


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
        self._chat_prefixes = chat_prefixes(settings)
        self._renewal_tasks: dict[UUID, asyncio.Task[None]] = {}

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
        self._renewal_tasks[state.id] = asyncio.create_task(
            self._renew_online_tokens(state.id),
            name=f"auth-renewal:{state.id}",
        )
        logger.info("client_connected", connection_id=str(state.id))

    async def on_disconnected(self, state: ConnectionState) -> None:
        renewal = self._renewal_tasks.pop(state.id, None)
        if renewal is not None:
            renewal.cancel()
            with suppress(asyncio.CancelledError):
                await renewal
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

    async def _renew_online_tokens(self, connection_id: UUID) -> None:
        """在线期间周期换发临期令牌；失败只记日志，不影响连接。"""

        interval = token_renewal_interval(self._settings.jwt_expiration)
        while True:
            await asyncio.sleep(interval)
            try:
                self._handlers.renew_online_tokens(connection_id)
            except Exception as exc:  # noqa: BLE001 - 续期失败不打断连接
                logger.warning(
                    "auth_renewal_failed",
                    connection_id=str(connection_id),
                    error_type=type(exc).__name__,
                )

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
        message = event.message.strip()

        # 1. A chat mention always wins over command parsing.  ``@ai AI 对话
        # list`` becomes chat content ``对话 list``; it never runs the session
        # command.
        mention = find_mention(message, self._settings.minecraft.chat_mentions)
        if mention is not None:
            if not self._handlers.check_auth(state, player_name):
                await self._handlers.reply_not_logged_in(
                    state, player_name=player_name
                )
                return
            content = strip_mention(message, *mention)
            content = strip_chat_prefix(content, self._chat_prefixes)
            if content:
                await self._handlers.handle_chat(
                    state, content, player_name=player_name
                )
            else:
                await self._handlers.reply_chat_usage(
                    state, player_name=player_name
                )
            return

        # 2. Recognised commands.  ``login`` is the only unauthenticated action.
        if parsed is not None:
            if parsed.type == "login":
                await self._handlers.handle_login(
                    state, parsed.content, player_name=player_name
                )
                return
            if not self._handlers.check_auth(state, player_name):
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

        # 3. Ordinary chat never triggers the Agent.  Still run the restore
        # path so a persisted token slides forward on the first message.
        if message:
            self._handlers.check_auth(state, player_name)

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
        for node in self._settings.minecraft.command_tree.values():
            if node.type == "help":
                return node.aliases[0]
        return "帮助"


__all__ = [
    "HostConnectionHook",
    "chat_prefixes",
    "find_mention",
    "strip_chat_prefix",
    "strip_mention",
]
