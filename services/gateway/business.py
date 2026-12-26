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

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import suppress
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
from services.agent.command_policy import find_denied_command
from services.agent.contracts import CommandExecutor, CommandStatus, WorldGateway
from services.agent.events import EventSink
from services.auth.jwt_handler import JWTHandler
from services.gateway.auth import ensure_authenticated, is_admin
from services.gateway.broadcast import (
    BroadcastPolicy,
    BroadcastSink,
    make_broadcast_sender,
)
from services.gateway.commands import LOGIN_USAGE, contains_login
from services.gateway.delivery import TextDelivery, make_tellraw_sender
from services.gateway.events import EventBusRegistry
from services.gateway.session_store import HostSessionStore

logger = get_logger(__name__)

# The DDUI only drives these actions.  ``resume`` replaced the old
# ``switch``; save/restore/delete/status/saved were removed with the session
# lifecycle refactor.
SESSION_ACTIONS = frozenset({"list", "new", "clear", "resume", "history"})
_SESSION_CHANGE_ACTIONS = frozenset({"new", "clear", "resume"})

# MCBEWS/2 fails a request stream once it waits 30 seconds for the next item.
# ``host.events`` is a connection-scoped feed that is usually silent, so it
# publishes a keepalive well inside that deadline; otherwise an idle DDUI loses
# its stream and the addon reports the bridge as disconnected while the
# WebSocket and chat channel remain healthy.
_EVENTS_KEEPALIVE_SECONDS = 10.0
_EVENTS_KEEPALIVE_ITEM: dict[str, object] = {"type": "heartbeat"}

# ``ctx.cmd`` runs while the Addon capability is still on the stack; bound the
# nested request so a stuck world command cannot pin the eval response forever.
_COMMAND_REQUEST_TIMEOUT_SECONDS = 5.0


def _error(code: str, message: str) -> dict[str, object]:
    return {"ok": False, "error": {"code": code, "message": message}}


def _command_failure(reason: str, message: str) -> dict[str, object]:
    """``ctx.cmd`` expects ``{ok, reason, message}`` instead of an error object."""

    return {"ok": False, "reason": reason, "message": message}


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
        jwt_handler: JWTHandler,
        flow: FlowControlSettings,
        broadcast_policy: BroadcastPolicy | None = None,
        log_raw: bool = False,
        world: WorldGateway | None = None,
    ) -> None:
        self._registry = registry
        self._streams = streams
        self._manager = manager
        self._sessions = sessions
        self._buses = buses
        self._agent_app = agent_app
        self._settings = settings
        self._jwt = jwt_handler
        self._flow = flow
        self._broadcast = broadcast_policy
        self._log_raw = log_raw
        # The SDK world gateway is created after ``McbeServer``; bind it later
        # instead of duplicating world-command handling here.
        self._world = world
        self._script_gateway: Any = None

    def bind_world(self, world: WorldGateway) -> None:
        self._world = world

    def bind_script_gateway(self, gateway: Any) -> None:
        self._script_gateway = gateway

    def build_private_sink(
        self, connection_id: UUID, player_name: str, conversation_id: str
    ) -> EventSink:
        """私聊交付（不含广播包装）：故障诊断只发给发布者本人。"""

        if not player_name.strip() or player_name.strip().startswith("@"):
            raise ValueError("private player target required")
        state = (
            self._manager.get_connection(connection_id)
            if self._manager is not None
            else None
        )
        # 诊断没有玩家发起的轮次，不向 DDUI 事件流补发新的 ``response_id``，
        # 只走私聊 tellraw；玩家正在看的界面状态保持原样。
        return TextDelivery(
            player_name=player_name,
            conversation_id=conversation_id,
            tellraw=make_tellraw_sender(
                state, self._flow, target=player_name, log_raw=False, require_submission=True
            ),
            agent_color=self._settings.minecraft.agent_color,
            error_color=self._settings.minecraft.error_color,
        )

    def script_fault_provider(
        self, connection_id: UUID, player_name: str
    ) -> str | None:
        """诊断沿用该玩家当前选择的 provider 实例；未选择时为默认实例。"""

        runtime = self._sessions.get(connection_id)
        player = runtime.players.get(player_name) if runtime is not None else None
        return player.current_provider if player is not None else None

    def script_fault_access(
        self, connection_id: UUID, player_name: str, conversation_id: str
    ) -> bool:
        """主动诊断的归属复核：连接在册、玩家已认证、仍是管理员、原会话未切换。"""

        runtime = self._sessions.get(connection_id)
        if runtime is None:
            return False
        player = runtime.players.get(player_name)
        if player is None:
            return False
        if not ensure_authenticated(
            settings=self._settings,
            jwt_handler=self._jwt,
            runtime=player,
            player_name=player_name,
        ):
            return False
        if not is_admin(self._settings, player_name):
            return False
        active = self._agent_app.active_conversation(connection_id, player_name)
        return bool(conversation_id) and active == conversation_id

    def register(self) -> None:
        """Register capabilities and the ``host.events`` stream."""
        self._registry.register("host.chat.submit", self._handle_chat_submit)
        self._registry.register("host.session.request", self._handle_session_request)
        self._registry.register("host.command.request", self._handle_command_request)
        self._registry.register("host.script.runtime_error", self._handle_script_runtime_error)
        self._streams.register("host.events", self._handle_events_stream)

    async def _handle_script_runtime_error(self, _name: str, payload: Mapping[str, Any],
                                          context: CapabilityContext) -> dict[str, Any]:
        connection_id = _connection_id(context)
        if connection_id is None or self._sessions.get(connection_id) is None:
            return _error("UNKNOWN_CONNECTION", "connection is not registered")
        # Addon 不提交玩家身份。仅由 Host 发布账本中的 execution_id 与
        # 当前连接/可信世界归属决定接收者。
        accepted = bool(self._script_gateway and self._script_gateway.receive_runtime_error(connection_id, payload))
        return {"ok": accepted}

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

        if self._sessions.get(connection_id) is None:
            return _error("UNKNOWN_CONNECTION", "connection is not registered")
        player = self._sessions.player(connection_id, player_name)
        if not ensure_authenticated(
            settings=self._settings,
            jwt_handler=self._jwt,
            runtime=player,
            player_name=player_name,
        ):
            return _error("UNAUTHORIZED", "login required")

        if contains_login(message):
            return _error("INVALID_PARAMS", f"请在游戏聊天栏使用 {LOGIN_USAGE} 登录")

        # The host owns the active session; a client-supplied conversation_id
        # is advisory only and must never select the conversation bucket.  The
        # session is materialised before building the sink so text.done and the
        # JSONL turn carry the same conversation id.
        try:
            conversation_id = await self._agent_app.ensure_session(
                connection_id, player_name
            )
        except Exception:  # noqa: BLE001 - 存储失败不泄露路径
            logger.warning(
                "ensure_session_failed",
                connection_id=str(connection_id),
                player_name=player_name,
            )
            return _error("SESSION_ERROR", "无法创建对话，请稍后重试")
        player.active_conversation_id = conversation_id
        sink = self._build_sink(
            connection_id, player_name, conversation_id, message
        )

        result = self._agent_app.submit(
            connection_id=connection_id,
            player_name=player_name,
            conversation_id=conversation_id,
            text=message,
            sink=sink,
            provider_name=player.current_provider,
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

        if self._sessions.get(connection_id) is None:
            return _error("UNKNOWN_CONNECTION", "connection is not registered")
        player = self._sessions.player(connection_id, player_name)
        if not ensure_authenticated(
            settings=self._settings,
            jwt_handler=self._jwt,
            runtime=player,
            player_name=player_name,
        ):
            return _error("UNAUTHORIZED", "login required")

        # ``resume`` and ``history`` may explicitly target a conversation; the
        # other actions operate on the host-owned active session.
        conversation_id = (
            _text(payload, "conversation_id") or None
            if action in {"resume", "history"}
            else None
        )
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
        if action in _SESSION_CHANGE_ACTIONS:
            updated = data.get("conversation_id")
            if isinstance(updated, str) and updated:
                player.active_conversation_id = updated
            self._publish(
                connection_id,
                self._session_changed_event(player_name, data),
            )
        elif action == "list":
            active = data.get("active_conversation_id")
            if isinstance(active, str) and active:
                player.active_conversation_id = active
        # ``history`` never mutates the active session and never emits
        # ``session.changed`` (that would make the DDUI re-sync in a loop).
        return {"ok": True, "action": action, "data": data}

    @staticmethod
    def _session_changed_event(
        player_name: str, data: Mapping[str, object]
    ) -> dict[str, object]:
        event: dict[str, object] = {
            "type": "session.changed",
            "player_name": player_name,
            "conversation_id": data.get("conversation_id"),
            "data": dict(data),
        }
        # The Addon reads these both top-level and under ``data``.
        numeric_id = data.get("numeric_id")
        if numeric_id is not None:
            event["numeric_id"] = numeric_id
        title = data.get("title")
        if isinstance(title, str) and title:
            event["title"] = title
        return event

    async def _handle_command_request(
        self,
        _name: str,
        payload: Mapping[str, Any],
        context: CapabilityContext,
    ) -> dict[str, Any]:
        """Serve ``ctx.cmd`` from the dynamic-JS executor.

        The request only runs for an already-authenticated administrator whose
        runtime belongs to this connection.  The host applies the same command
        denylist as ``run_command``; denial returns a structured error and never
        reaches the addon.
        """

        connection_id = _connection_id(context)
        if connection_id is None:
            return _command_failure("INVALID_CONNECTION", "connection id is missing")

        command = _text(payload, "command")
        player_name = _text(payload, "player")
        if not command:
            return _command_failure("INVALID_PARAMS", "command is required")
        if not player_name:
            return _command_failure("INVALID_PLAYER", "player is required")

        runtime = self._sessions.get(connection_id)
        if runtime is None:
            return _command_failure(
                "UNKNOWN_CONNECTION", "connection is not registered"
            )
        player = runtime.players.get(player_name)
        if player is None:
            # Never materialise an identity from an untrusted payload.
            return _command_failure(
                "UNAUTHORIZED", "player is not authenticated on this connection"
            )
        if not ensure_authenticated(
            settings=self._settings,
            jwt_handler=self._jwt,
            runtime=player,
            player_name=player_name,
        ):
            return _command_failure(
                "UNAUTHORIZED", "player is not authenticated on this connection"
            )
        if not is_admin(self._settings, player_name):
            return _command_failure("FORBIDDEN", "administrator role required")

        dynamic_js = self._settings.agent.dynamic_js
        if not dynamic_js.enabled or not dynamic_js.allow_commands:
            return _command_failure("DISABLED", "动态 JS 命令未启用，未执行。")

        denied = find_denied_command(
            command, self._settings.agent.command_denylist
        )
        if denied is not None:
            return _command_failure(
                "COMMAND_DENIED",
                f"命令 {denied} 被宿主策略拒绝，未执行。",
            )

        world = self._world
        if world is None:
            return _command_failure("UNAVAILABLE", "世界能力尚未就绪")
        try:
            async with asyncio.timeout(_COMMAND_REQUEST_TIMEOUT_SECONDS):
                outcome = await world.run_command(
                    connection_id,
                    player_name,
                    command=command,
                    executor=CommandExecutor.ADDON,
                )
        except TimeoutError:
            return _command_failure("TIMEOUT", "命令请求超时，未重试。")
        except Exception as exc:  # noqa: BLE001 - nested request is best effort
            logger.warning(
                "host_command_request_failed",
                connection_id=str(connection_id),
                player_name=player_name,
                error_type=type(exc).__name__,
            )
            return _command_failure(
                "FAILED", f"命令请求异常（{type(exc).__name__}）。"
            )

        ok = outcome.status is CommandStatus.OK
        result: dict[str, object] = {
            "ok": ok,
            "output": outcome.output,
            "success_count": outcome.success_count,
        }
        if not ok:
            result["reason"] = outcome.status.value
            result["message"] = outcome.message
        return result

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

        async def keepalive() -> None:
            while True:
                await asyncio.sleep(_EVENTS_KEEPALIVE_SECONDS)
                bus.publish(dict(_EVENTS_KEEPALIVE_ITEM))

        task = asyncio.create_task(
            keepalive(), name=f"host-events-keepalive:{connection_id}"
        )
        try:
            async for item in bus.subscribe():
                yield item
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    # -- helpers --------------------------------------------------------------

    def _build_sink(
        self,
        connection_id: UUID,
        player_name: str,
        conversation_id: str,
        question: str,
    ) -> EventSink:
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
        delivery = TextDelivery(
            player_name=player_name,
            conversation_id=conversation_id,
            bus=self._buses.get_or_create(connection_id),
            tellraw=tellraw,
            agent_color=self._settings.minecraft.agent_color,
            error_color=self._settings.minecraft.error_color,
        )
        # The DDUI path decides broadcast the same way as the in-game command
        # path: once, at submit time, from the shared policy snapshot.
        policy = self._broadcast
        if policy is None:
            return delivery
        mode = policy.mode_for(player_name)
        if mode is None:
            return delivery
        return BroadcastSink(
            delivery,
            player_name=player_name,
            question=question,
            sender=make_broadcast_sender(
                state, self._flow, log_raw=self._log_raw
            ),
            info_color=self._settings.minecraft.info_color,
            agent_color=self._settings.minecraft.agent_color,
            mode=mode,
        )

    def _publish(self, connection_id: UUID, item: dict[str, object]) -> None:
        bus = self._buses.get(connection_id)
        if bus is not None:
            bus.publish(item)


__all__ = ["HostBusiness", "SESSION_ACTIONS"]
