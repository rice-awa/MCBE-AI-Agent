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

import asyncio
import re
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
from services.gateway.commands import CHAT, HELP, LOGIN, contains_login
from services.gateway.delivery import make_tellraw_sender
from services.gateway.events import EventBusRegistry
from services.gateway.session_store import HostSessionStore

logger = get_logger(__name__)

_EXTERNAL_SENDERS = frozenset({"外部", "External", "external"})
_MENTION = re.compile(r"[@＠]ai", re.IGNORECASE | re.ASCII)


def mention_content(message: str) -> str | None:
    """移除首个提及和前导 AI 整词；其余内容一律按正文处理。"""
    content, count = _MENTION.subn("", message, count=1)
    if not count:
        return None
    content = content.strip()
    words = content.split(None, 1)
    if words and words[0] == CHAT:
        return words[1] if len(words) > 1 else ""
    return content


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
        self._renewal_tasks: dict[UUID, asyncio.Task[None]] = {}

    # -- lifecycle ------------------------------------------------------------

    async def on_connected(self, state: ConnectionState) -> None:
        self._sessions.create(state.id)
        self._buses.get_or_create(state.id)

        await self._snapshots.notify_addon_ready(state.id)
        self._agent_app.world_id_nowait(state.id)

        sender = make_tellraw_sender(
            state, self._flow, target="@a", source="welcome", log_raw=self._log_raw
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
        if not player_event.sender.strip() or player_event.sender in _EXTERNAL_SENDERS:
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

        if parsed is None or parsed.prefix != LOGIN:
            content = mention_content(message)
            if contains_login(message) or (content is not None and contains_login(content)):
                # 只返回用法，绝不把疑似密码交给模型或当作其他命令的参数。
                await self._handlers.reply_login_usage(state, player_name=player_name)
                return
            if content is not None:
                parsed = ParsedCommand(type=CHAT, prefix=CHAT, content=content, raw=message)

        if parsed is not None:
            await self._handlers.handle_command(state, parsed, player_name=player_name)
        elif message:
            # 普通消息也会恢复和续期 JWT。
            self._handlers.check_auth(state, player_name)

    # -- helpers --------------------------------------------------------------

    def _welcome_text(self, state: ConnectionState) -> str:
        mc = self._settings.minecraft
        provider, model = self._settings.provider_label()
        try:
            return mc.welcome_message_template.format(
                version=__version__,
                connection_id=str(state.id)[:8],
                provider=provider,
                model=model,
                login_hint="开发模式已自动登录" if self._settings.dev_mode else f"首次登录：{LOGIN} <密码>",
                help_command=HELP,
            )
        except (KeyError, IndexError, ValueError):
            logger.warning("welcome_template_invalid", connection_id=str(state.id))
            return f"成功连接 MCBE AI Agent v{__version__}（{provider}/{model}）"


__all__ = ["HostConnectionHook", "mention_content"]
