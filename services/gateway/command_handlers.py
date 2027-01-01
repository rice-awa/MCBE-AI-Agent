"""执行已匹配的游戏命令，并向当前玩家交付结果。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
from typing import Any
from uuid import UUID, uuid4

from mcbe_ws_sdk import FlowControlSettings
from mcbe_ws_sdk.command.registry import ParsedCommand
from mcbe_ws_sdk.gateway.connection import ConnectionState

from config.logging import get_logger
from config.observability import record_step_event
from config.settings import Settings
from core.session import PlayerRuntime
from services.auth.jwt_handler import JWTHandler
from services.gateway.auth import (
    ensure_authenticated,
    token_renewal_window,
)
from services.gateway.broadcast import (
    BroadcastPolicy,
    BroadcastState,
    BroadcastStateWriteError,
    format_broadcast_state,
    normalize_player,
    submit_chat,
)
from services.gateway.commands import LOGIN_USAGE, Access, build_commands
from services.gateway.commands.permissions import PERMISSIONS_HELP, execute_permissions
from services.gateway.delivery import make_tellraw_sender
from services.gateway.events import EventBusRegistry
from services.gateway.session_store import HostSessionStore
from services.permissions import PermissionConfigError, PermissionService

logger = get_logger(__name__)


class HostCommandHandlers:
    """Route parsed in-game commands to the host session + Agent application."""

    def __init__(
        self,
        *,
        settings: Settings,
        jwt_handler: JWTHandler,
        sessions: HostSessionStore,
        buses: EventBusRegistry,
        agent_app: Any,
        flow: FlowControlSettings,
        broadcast_policy: BroadcastPolicy | None = None,
        log_raw: bool = False,
        permissions: PermissionService | None = None,
    ) -> None:
        self._settings = settings
        self._jwt = jwt_handler
        self._sessions = sessions
        self._buses = buses
        self._agent_app = agent_app
        self._flow = flow
        self._broadcast = broadcast_policy
        self._log_raw = log_raw
        self._permissions = permissions if permissions is not None else PermissionService(settings)
        self.commands = build_commands(self)

    # -- dispatching -----------------------------------------------------------

    async def handle_command(
        self,
        state: ConnectionState,
        parsed: ParsedCommand,
        *,
        player_name: str,
    ) -> None:
        command, remainder = self.commands.match(parsed)
        public = command is not None and command.access is Access.PUBLIC
        authenticated = not public and self.check_auth(state, player_name)

        def has_node(node: str) -> bool:
            world = self._agent_app.world_id_nowait(state.id)
            return self._permissions.allows(player_name, world, node)

        if command is None:
            if not authenticated:
                await self.reply_not_logged_in(state, player_name=player_name)
                return
            visible = self.commands.visible(
                parsed.prefix.removeprefix("#"), authenticated=authenticated, has_node=has_node
            )
            usage = "用法: " + "\n".join(item.usage for item in visible) if visible else "无权限"
            await self._reply(state, player_name, usage, level="error")
            return
        if not command.access.allows(authenticated, has_node):
            if authenticated:
                world = self._agent_app.world_id_nowait(state.id)
                decision = self._permissions.check(player_name, world, command.access.value)
                self._record_denial(state.id, player_name, world, command.access, decision.source)
                reason = "世界身份尚未就绪，请稍后重试" if decision.pending else "无权限"
                await self._reply(state, player_name, reason, level="error")
            else:
                await self.reply_not_logged_in(state, player_name=player_name)
            return
        arguments = command.args.parse(remainder)
        if arguments is None:
            if public:
                await self.reply_login_usage(state, player_name=player_name)
                return
            await self._reply(state, player_name, command.usage_error, level="error")
            return
        await command.callback(state, player_name=player_name, **arguments)

    def _record_denial(
        self, connection_id: UUID, actor: str, world: str | None, access: Access, reason: str
    ) -> None:
        fields = {
            "connection_id": str(connection_id), "player_name": actor, "world_id": world,
            "node": access.value, "version": self._permissions.version, "reason": reason,
        }
        logger.warning("gateway_command_denied", **fields)
        record_step_event(f"permissions-{uuid4().hex}", "gateway_command_denied", fields)

    # -- auth -----------------------------------------------------------------

    def check_auth(self, state: ConnectionState, player_name: str) -> bool:
        runtime = self._player(state, player_name)
        return ensure_authenticated(
            settings=self._settings,
            jwt_handler=self._jwt,
            runtime=runtime,
            player_name=player_name,
        )

    def renew_online_tokens(self, connection_id: UUID) -> int:
        """为在线且已登录的玩家换发临期令牌，返回换发数量。

        由连接钩子的后台任务周期调用：玩家在线期间保持持久化令牌新鲜，避免
        长时间在线后断线重连被要求重新 ``#login``。
        """

        runtime = self._sessions.get(connection_id)
        if runtime is None:
            return 0
        window = token_renewal_window(self._settings.jwt_expiration)
        renewed = 0
        for player in runtime.players.values():
            if not player.authenticated:
                continue
            if self._jwt.renew_if_due(player.player_name, min_remaining=window):
                renewed += 1
        return renewed

    async def handle_login(
        self, state: ConnectionState, password: str, *, player_name: str
    ) -> None:
        runtime = self._player(state, player_name)
        # 本连接已登录，或缓存令牌仍有效：直接告知，不重复签发令牌。
        if self.check_auth(state, player_name):
            await self._reply(
                state, player_name, "你已登录，无需重复登录", level="info"
            )
            return

        if not self._jwt.verify_password(password):
            await self._reply(state, player_name, "密码错误", level="error")
            return

        runtime.authenticated = True
        token = self._jwt.issue(player_name)
        if self._jwt.remember(player_name, token):
            await self._reply(state, player_name, "登录成功", level="success")
            return
        # 当前连接仍保持登录，但令牌没有落盘，重连后无法自动恢复。
        await self._reply(
            state,
            player_name,
            "登录成功，但登录状态无法保存；重连后需要重新 #login",
            level="error",
        )

    async def reply_not_logged_in(
        self, state: ConnectionState, *, player_name: str
    ) -> None:
        await self._reply(state, player_name, f"请先登录: {LOGIN_USAGE}", level="error")

    async def reply_login_usage(self, state: ConnectionState, *, player_name: str) -> None:
        self.check_auth(state, player_name)
        await self._reply(state, player_name, f"用法: {LOGIN_USAGE}", level="error")

    # -- chat -----------------------------------------------------------------

    async def handle_chat(
        self,
        state: ConnectionState,
        content: str,
        *,
        player_name: str,
    ) -> None:
        runtime = self._player(state, player_name)
        try:
            conversation_id = await self._agent_app.ensure_session(
                state.id, player_name
            )
        except Exception:  # noqa: BLE001 - 存储失败转为可行动提示
            await self._reply(
                state, player_name, "无法创建对话，请稍后重试", level="error"
            )
            return
        runtime.active_conversation_id = conversation_id
        result = await submit_chat(
            self._agent_app, connection_id=state.id, state=state, player_name=player_name,
            conversation_id=conversation_id, text=content, player=runtime,
            permissions=self._permissions,
            policy=self._broadcast, bus=self._buses.get_or_create(state.id),
            flow=self._flow, minecraft=self._settings.minecraft, log_raw=self._log_raw,
        )
        if not result.accepted:
            await self._reply(
                state,
                player_name,
                self._rejection_text(result.reason),
                level="error",
            )

    @staticmethod
    def _rejection_text(reason: str) -> str:
        if reason in {"BUSY", "QUEUE_FULL"}:
            return "上一条消息还在处理，请稍候"
        if reason == "MODEL_PERMISSION_DENIED":
            return "模型切换权限已失效，本次请求未受理，请重新提问。"
        if reason == "UNAUTHORIZED":
            return "请先登录"
        return f"消息未受理: {reason or 'UNKNOWN'}"

    # -- conversation management ----------------------------------------------

    async def handle_conversation(
        self,
        state: ConnectionState,
        *,
        player_name: str,
        action: str,
        conversation_id: str | None = None,
    ) -> None:
        runtime = self._player(state, player_name)
        result = await self._agent_app.session(
            connection_id=state.id,
            player_name=player_name,
            action=action,
            conversation_id=conversation_id,
            session_id=None,
        )
        await self._reply_session(state, player_name, runtime, action, result)

    async def _reply_session(
        self,
        state: ConnectionState,
        player_name: str,
        runtime: PlayerRuntime,
        action: str,
        result: Any,
    ) -> None:
        if not result.ok:
            await self._reply(
                state,
                player_name,
                result.error_message or f"操作失败: {result.error_code or action}",
                level="error",
            )
            return

        data = result.data or {}
        updated = data.get("conversation_id")
        if isinstance(updated, str) and updated:
            runtime.active_conversation_id = updated

        if action in {"new", "resume"}:
            # 游戏内切换会话也要通知 DDUI；history/list 不发布，避免同步回环。
            bus = self._buses.get(state.id)
            if bus is not None:
                event: dict[str, object] = {
                    "type": "session.changed",
                    "player_name": player_name,
                    "conversation_id": runtime.active_conversation_id,
                    "data": dict(data),
                }
                numeric_id = data.get("numeric_id")
                if numeric_id is not None:
                    event["numeric_id"] = numeric_id
                title = data.get("title")
                if isinstance(title, str) and title:
                    event["title"] = title
                bus.publish(event)

        label = self._conversation_label(
            runtime.active_conversation_id or "", data
        )
        if action == "list":
            await self._reply(state, player_name, self._format_conversations(data))
        elif action == "new":
            await self._reply(
                state, player_name, f"已新建对话: {label}", level="success"
            )
        elif action == "resume":
            await self._reply(
                state, player_name, f"已切换到对话: {label}", level="success"
            )
        else:
            await self._reply(state, player_name, f"操作完成: {action}")

    @staticmethod
    def _conversation_label(conversation_id: str, data: Mapping[str, object]) -> str:
        numeric = data.get("numeric_id")
        if numeric is not None:
            return f"#{numeric}"
        return conversation_id

    @staticmethod
    def _format_conversations(data: Mapping[str, object]) -> str:
        items = data.get("conversations")
        if not isinstance(items, list) or not items:
            return "暂无对话"
        lines = ["对话列表:"]
        for item in items:
            if not isinstance(item, dict):
                lines.append(f"• {item}")
                continue
            numeric = item.get("numeric_id")
            ident = (
                f"#{numeric}"
                if numeric is not None
                else item.get("conversation_id") or item.get("id") or "?"
            )
            active = " [当前]" if item.get("active") or item.get("is_active") else ""
            title = item.get("title") or ""
            details: list[str] = []
            turns = item.get(
                "message_count", item.get("turn_count", item.get("turns"))
            )
            if isinstance(turns, int):
                details.append(f"{turns} 轮")
            updated = item.get("updated_at", item.get("last_active_at"))
            if isinstance(updated, str) and updated:
                details.append(updated)
            suffix = f" · {' · '.join(details)}" if details else ""
            heading = f"• {ident}{active}"
            if title:
                heading += f" {title}"
            lines.append(f"{heading}{suffix}".rstrip())
        return "\n".join(lines)

    # -- switches -------------------------------------------------------------

    async def list_models(self, state: ConnectionState, *, player_name: str) -> None:
        providers = self._settings.providers
        current = self._player(state, player_name).current_provider or providers.default
        lines = ["可用模型实例:"]
        for instance in providers.names():
            marker = " (当前)" if instance == current else ""
            lines.append(f"• {instance}{marker}")
        await self._reply(state, player_name, "\n".join(lines))

    async def use_model(self, state: ConnectionState, *, player_name: str, name: str) -> None:
        runtime = self._player(state, player_name)
        providers = self._settings.providers
        if name not in providers.instances:
            available = ", ".join(providers.names())
            await self._reply(
                state, player_name, f"未知的模型实例: {name}；可用: {available}", level="error"
            )
            return
        runtime.current_provider = name
        await self._reply(state, player_name, f"已切换到模型实例: {name}", level="success")

    async def handle_stop(
        self, state: ConnectionState, *, player_name: str
    ) -> None:
        """取消发起者自己在本连接上正在运行的 Agent 轮次。

        只作用于 ``(state.id, player_name)``：同连接的其他玩家与其他连接都不受
        影响。取消是同步触发的，不等待 Agent 任务结束；被取消的轮次由它自己
        以 ``CANCELLED`` 收尾（审计 ``error_code=CANCELLED``、保留已流出的文本）。
        重复调用是幂等的：没有运行中的轮次时只给一条 info 提示。
        """

        if self._agent_app.request_stop(state.id, player_name):
            await self._reply(
                state, player_name, "已停止。", level="success"
            )
            return
        await self._reply(state, player_name, "当前没有正在运行的请求")

    def _guard(
        self, state: ConnectionState, player_name: str, world_id: str | None
    ) -> Callable[[], bool]:
        """等待写锁后只认原连接上的已登录玩家，不重建断开的会话。"""
        runtime = self._player(state, player_name)

        def valid() -> bool:
            connection = self._sessions.get(state.id)
            return (
                connection is not None
                and connection.players.get(player_name.strip()) is runtime
                and runtime.authenticated
                and (world_id is None or self._agent_app.world_id_nowait(state.id) == world_id)
            )

        return valid

    async def handle_permissions(
        self, state: ConnectionState, *, player_name: str, text: str
    ) -> None:
        world = self._agent_app.world_id_nowait(state.id)
        try:
            reply = await execute_permissions(
                self._permissions, self._settings, player_name, world, text,
                guard_for=partial(self._guard, state, player_name),
            )
        except PermissionConfigError as exc:
            await self._reply(state, player_name, str(exc), level="error")
            return
        await self._reply(state, player_name, reply)

    async def broadcast_status(self, state: ConnectionState, *, player_name: str) -> None:
        world_id = self._agent_app.world_id_nowait(state.id)
        if self._broadcast is None or not world_id:
            await self._reply(state, player_name, "世界身份尚未就绪，请稍后重试", level="error")
            return
        current = self._broadcast.state_for(world_id)
        await self._reply(state, player_name, format_broadcast_state(current))

    async def broadcast_all(
        self, state: ConnectionState, *, player_name: str, enabled: bool
    ) -> None:
        updated = await self._update_broadcast(
            state, player_name,
            lambda current: BroadcastState(all=enabled, players=list(current.players)),
        )
        if updated is not None:
            await self._reply(
                state, player_name,
                format_broadcast_state(updated),
                level="success",
            )

    async def broadcast_player(
        self, state: ConnectionState, *, player_name: str, name: str, enabled: bool
    ) -> None:
        updated = await self._update_broadcast(
            state, player_name, lambda current: _with_player(current, name, enabled)
        )
        if updated is not None:
            action = "加入" if enabled else "移出"
            reply = f"已{action}广播名单: {name}"
            if not enabled and updated.all:
                reply += "\n全员广播已开启，该玩家的问答仍会广播。"
            await self._reply(
                state, player_name, f"{reply}\n" + format_broadcast_state(updated),
                level="success",
            )

    async def broadcast_reset(self, state: ConnectionState, *, player_name: str) -> None:
        updated = await self._update_broadcast(state, player_name, lambda _: BroadcastState())
        if updated is not None:
            await self._reply(
                state, player_name, "已重置广播策略（全员关闭、名单清空）", level="success"
            )

    async def _update_broadcast(
        self,
        state: ConnectionState,
        player_name: str,
        mutate: Callable[[BroadcastState], BroadcastState],
    ) -> BroadcastState | None:
        """Apply one policy mutation; a persistence failure leaves state as-is."""
        policy = self._broadcast
        world_id = self._agent_app.world_id_nowait(state.id)
        if policy is None or not world_id:
            await self._reply(state, player_name, "世界身份尚未就绪，请稍后重试", level="error")
            return None
        valid = self._guard(state, player_name, world_id)

        def authorized_update(current: BroadcastState) -> BroadcastState:
            if not valid() or not self._permissions.allows(player_name, world_id, "mcai.broadcast"):
                raise PermissionError
            return mutate(current)

        try:
            before, after = await policy.update(world_id, authorized_update)
        except PermissionError:
            reason = "无权限或世界已变更，广播未修改"
            self._record_denial(state.id, player_name, world_id, Access.BROADCAST, reason)
            await self._reply(state, player_name, reason, level="error")
            return None
        except BroadcastStateWriteError:
            await self._reply(
                state, player_name, "广播状态保存失败，策略未改变", level="error"
            )
            return None

        if before.all != after.all or (before.players and not after.players and not after.all):
            if after.all:
                notice = "本世界已开启 AI 全员广播，提问和 AI 回复将公开显示。"
            elif after.players:
                notice = "本世界已关闭 AI 全员广播，名单内玩家的问答仍会公开。"
            else:
                notice = "本世界已关闭 AI 广播。"
            send = make_tellraw_sender(
                state, self._flow, target="@a", source="broadcast", log_raw=self._log_raw
            )
            await send(notice, self._settings.minecraft.info_color)
        return after

    async def handle_help(
        self, state: ConnectionState, *, player_name: str, group: str
    ) -> None:
        world = self._agent_app.world_id_nowait(state.id)
        visible = self.commands.visible(
            group, authenticated=self._player(state, player_name).authenticated,
            has_node=lambda node: self._permissions.allows(player_name, world, node),
        )
        if not visible:
            await self._reply(state, player_name, "没有可用的命令组，请用 #help 查看", level="error")
            return
        if group == "perms":
            await self._reply(state, player_name, PERMISSIONS_HELP)
            return
        lines = ["可用命令:", *(f"• {item.usage} — {item.description}" for item in visible)]
        await self._reply(state, player_name, "\n".join(lines))

    # -- helpers --------------------------------------------------------------

    def _player(self, state: ConnectionState, player_name: str) -> PlayerRuntime:
        return self._sessions.player(state.id, player_name)

    async def _reply(
        self,
        state: ConnectionState,
        player_name: str,
        text: str,
        *,
        level: str = "info",
    ) -> None:
        mc = self._settings.minecraft
        if level == "error":
            rendered = f"{mc.error_prefix}{text}"
            color = mc.error_color
        elif level == "success":
            rendered = f"{mc.success_prefix}{text}"
            color = mc.success_color
        else:
            rendered = f"{mc.info_prefix}{text}"
            color = mc.info_color
        sender = make_tellraw_sender(
            state,
            self._flow,
            target=player_name,
            source="command_reply",
            log_raw=self._log_raw,
        )
        await sender(rendered, color)


__all__ = ["HostCommandHandlers"]


def _with_player(
    state: BroadcastState, player_name: str, enabled: bool
) -> BroadcastState:
    """Add / remove one player by casefold-insensitive name, keeping input casing.

    Already-present players are left byte-for-byte untouched, so a repeated
    ``on`` stays idempotent instead of rewriting the administrator's casing.
    """
    name = player_name.strip()
    target = normalize_player(name)
    exists = any(normalize_player(entry) == target for entry in state.players)
    if enabled:
        if exists:
            return state
        return BroadcastState(all=state.all, players=[*state.players, name])
    if not exists:
        return state
    return BroadcastState(
        all=state.all,
        players=[
            entry
            for entry in state.players
            if normalize_player(entry) != target
        ],
    )
