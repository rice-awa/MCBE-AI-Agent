"""In-game command handling for the Agent gateway.

The command surface is driven by ``settings.minecraft.command_tree``: the SDK
registry resolves command prefixes into typed actions, and this module maps
those actions onto per-player runtime state and the ``AgentApplication``.

Supported actions: ``login``, ``chat``, ``conversation`` (plus the
``conversation.new`` / ``conversation.clear`` / ``conversation.resume`` /
``conversation.list`` leaves), ``switch_model``, ``stop``, ``broadcast`` and
``help``.  Old command types (templates, variables, MCP, approvals, direct
command execution, save/context/continuous mode) are no longer registered.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

from mcbe_ws_sdk import FlowControlSettings
from mcbe_ws_sdk.command.registry import ParsedCommand
from mcbe_ws_sdk.gateway.connection import ConnectionState

from config.logging import get_logger
from config.settings import CommandNode, Settings
from core.session import PlayerRuntime
from services.agent.events import EventSink
from services.auth.jwt_handler import JWTHandler
from services.gateway.auth import (
    ensure_authenticated,
    is_admin,
    token_renewal_window,
)
from services.gateway.broadcast import (
    BroadcastPolicy,
    BroadcastSink,
    BroadcastState,
    BroadcastStateWriteError,
    format_broadcast_state,
    make_broadcast_sender,
    normalize_player,
)
from services.gateway.delivery import TextDelivery, make_tellraw_sender
from services.gateway.events import EventBusRegistry
from services.gateway.session_store import HostSessionStore

logger = get_logger(__name__)

_CONVERSATION_ALIASES = {
    "new": "new",
    "新建": "new",
    "新": "new",
    "clear": "clear",
    "清空": "clear",
    "清除": "clear",
    "resume": "resume",
    "恢复": "resume",
    "切换": "resume",
    "switch": "resume",
    "list": "list",
    "列表": "list",
}

_CONVERSATION_USAGE = "用法: AI 对话 <new|clear|resume|list>"
_CHAT_USAGE = "用法: AI <内容> 或 @ai <内容>"
_BROADCAST_USAGE = (
    "用法: #广播 [状态|全服 on|off|玩家 <名字> on|off|列表|重置]"
)
_BROADCAST_TOGGLE_ALIASES = {
    "on": True,
    "开": True,
    "true": True,
    "off": False,
    "关": False,
    "false": False,
}


# ---------------------------------------------------------------------------
# Help rendering (canonical paths only, not every alias combination)
# ---------------------------------------------------------------------------


def _command_text(path: str, node: CommandNode) -> str:
    usage = f" {node.usage}" if node.usage else ""
    return f"{path}{usage}"


def _render_node_help(path_parts: list[str], node: CommandNode) -> list[str]:
    path = " ".join([*path_parts, node.aliases[0]])
    lines: list[str] = []
    subtree_children = [child for child in node.children.values() if child.children]
    leaf_children = [child for child in node.children.values() if not child.children]

    if node.type is not None:
        parts = [_command_text(path, node)]
        # A chat leaf directly under the chat root shares the root's line, e.g.
        # ``AI <内容> / AI 聊天 <内容>``.
        for child in leaf_children:
            if child.type == "chat":
                parts.append(_command_text(f"{path} {child.aliases[0]}", child))
        description = f" - {node.description}" if node.description else ""
        lines.append("• " + " / ".join(parts) + description)
    elif leaf_children:
        options = "|".join(child.aliases[0] for child in leaf_children)
        description = f" - {node.description}" if node.description else ""
        lines.append(f"• {path} <{options}>{description}")

    for child in subtree_children:
        lines.extend(_render_node_help([path], child))
    return lines


def render_command_help(tree: Mapping[str, CommandNode]) -> list[str]:
    lines = ["可用命令:"]
    for node in tree.values():
        lines.extend(_render_node_help([], node))
    return lines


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
    ) -> None:
        self._settings = settings
        self._jwt = jwt_handler
        self._sessions = sessions
        self._buses = buses
        self._agent_app = agent_app
        self._flow = flow
        self._broadcast = broadcast_policy
        self._log_raw = log_raw

    # -- dispatching -----------------------------------------------------------

    async def handle_command(
        self,
        state: ConnectionState,
        cmd_type: str,
        content: str,
        *,
        player_name: str,
    ) -> None:
        if cmd_type == "login":
            await self.handle_login(state, content, player_name=player_name)
            return

        if not self.check_auth(state, player_name):
            await self._reply(state, player_name, "请先登录", level="error")
            return

        if cmd_type == "chat":
            await self.handle_chat(state, content, player_name=player_name)
        elif cmd_type == "conversation":
            await self.handle_conversation(state, content, player_name=player_name)
        elif cmd_type.startswith("conversation."):
            action = cmd_type.split(".", 1)[1]
            await self.handle_conversation(
                state, content, player_name=player_name, action=action
            )
        elif cmd_type == "switch_model":
            await self.handle_switch_model(state, content, player_name=player_name)
        elif cmd_type == "stop":
            await self.handle_stop(state, content, player_name=player_name)
        elif cmd_type == "broadcast":
            await self.handle_broadcast(state, content, player_name=player_name)
        elif cmd_type == "help":
            await self.handle_help(state, player_name=player_name)
        else:
            logger.warning(
                "unsupported_command_type",
                command_type=cmd_type,
                player_name=player_name,
            )
            await self._reply(
                state, player_name, f"不支持的命令: {cmd_type}", level="error"
            )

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
        长时间在线后断线重连被要求重新 ``#登录``。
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
        if ensure_authenticated(
            settings=self._settings,
            jwt_handler=self._jwt,
            runtime=runtime,
            player_name=player_name,
        ):
            await self._reply(
                state, player_name, "你已登录，无需重复登录", level="info"
            )
            return

        password = password.strip()
        if not password:
            await self._reply(state, player_name, "请输入密码", level="error")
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
            "登录成功，但登录状态无法保存；重连后需要重新 #登录",
            level="error",
        )

    async def reply_not_logged_in(
        self, state: ConnectionState, *, player_name: str
    ) -> None:
        await self._reply(state, player_name, "请先登录", level="error")

    async def reply_chat_usage(
        self, state: ConnectionState, *, player_name: str
    ) -> None:
        await self._reply(state, player_name, _CHAT_USAGE, level="error")

    # -- chat -----------------------------------------------------------------

    async def handle_chat(
        self,
        state: ConnectionState,
        content: str,
        *,
        player_name: str,
        delivery: str = "tellraw",
    ) -> None:
        del delivery  # the Agent always streams through tellraw
        if not self.check_auth(state, player_name):
            await self._reply(state, player_name, "请先登录", level="error")
            return

        message = content.strip()
        if not message:
            await self._reply(state, player_name, "消息不能为空", level="error")
            return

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
        sink = self._build_sink(state, player_name, conversation_id, message)
        result = self._agent_app.submit(
            connection_id=state.id,
            player_name=player_name,
            conversation_id=conversation_id,
            text=message,
            sink=sink,
            provider_name=runtime.current_provider,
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
        if reason == "UNAUTHORIZED":
            return "请先登录"
        return f"消息未受理: {reason or 'UNKNOWN'}"

    # -- conversation management ----------------------------------------------

    async def handle_conversation(
        self,
        state: ConnectionState,
        content: str,
        *,
        player_name: str,
        action: str | None = None,
    ) -> None:
        runtime = self._player(state, player_name)
        text = content.strip()

        if action is None:
            head, _, remainder = text.partition(" ")
            mapped = _CONVERSATION_ALIASES.get(head.lower()) if head else None
            if mapped is None:
                await self._reply(
                    state, player_name, _CONVERSATION_USAGE, level="error"
                )
                return
            action = mapped
            arg = remainder.strip()
        else:
            arg = text

        if action == "resume" and not arg:
            await self._reply(
                state,
                player_name,
                "请提供对话编号（可用 AI 对话 list 查看）",
                level="error",
            )
            return

        # Milestone 3 resolves numeric IDs to full conversation IDs; this layer
        # only forwards the raw token and never invents storage logic.
        conversation_arg = arg if action == "resume" else None
        result = await self._agent_app.session(
            connection_id=state.id,
            player_name=player_name,
            action=action,
            conversation_id=conversation_arg,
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

        if action in {"new", "clear", "resume"}:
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
        elif action == "clear":
            await self._reply(
                state, player_name, f"已清空当前对话，已开始新对话: {label}", level="success"
            )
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

    async def handle_switch_model(
        self, state: ConnectionState, content: str, *, player_name: str
    ) -> None:
        runtime = self._player(state, player_name)
        name = content.strip()
        providers = self._settings.providers
        if not name or name.lower() in {"list", "列表"}:
            current = runtime.current_provider or providers.default
            lines = ["可用模型实例:"]
            for instance in providers.names():
                marker = " (当前)" if instance == current else ""
                lines.append(f"• {instance}{marker}")
            await self._reply(state, player_name, "\n".join(lines))
            return
        if name not in providers.instances:
            available = ", ".join(providers.names())
            await self._reply(
                state, player_name, f"未知的模型实例: {name}；可用: {available}", level="error"
            )
            return
        runtime.current_provider = name
        await self._reply(state, player_name, f"已切换到模型实例: {name}", level="success")

    async def handle_stop(
        self, state: ConnectionState, content: str, *, player_name: str
    ) -> None:
        """取消发起者自己在本连接上正在运行的 Agent 轮次。

        只作用于 ``(state.id, player_name)``：同连接的其他玩家与其他连接都不受
        影响。取消是同步触发的，不等待 Agent 任务结束；被取消的轮次由它自己
        以 ``CANCELLED`` 收尾（审计 ``error_code=CANCELLED``、保留已流出的文本）。
        重复调用是幂等的：没有运行中的轮次时只给一条 info 提示。
        """

        del content  # stop 不接受参数
        if not self.check_auth(state, player_name):
            await self._reply(state, player_name, "请先登录", level="error")
            return

        if self._agent_app.request_stop(state.id, player_name):
            await self._reply(
                state, player_name, "已取消正在运行的请求", level="success"
            )
            return
        await self._reply(state, player_name, "当前没有正在运行的请求")

    async def handle_broadcast(
        self, state: ConnectionState, content: str, *, player_name: str
    ) -> None:
        """管理 AI 广播策略；非管理员只收到「无权限」，不改变任何状态。

        子命令在这里解析（``broadcast`` 是单个命令节点），未知子命令与非法
        开关值只回复用法。
        """

        if not is_admin(self._settings, player_name):
            await self._reply(state, player_name, "无权限", level="error")
            return
        policy = self._broadcast
        if policy is None:
            await self._reply(
                state, player_name, "广播策略不可用", level="error"
            )
            return

        command, _, remainder = content.strip().partition(" ")
        command = command.lower()
        argument = remainder.strip()

        if not command or command in {"状态", "status"}:
            if argument:
                await self._reply(
                    state, player_name, _BROADCAST_USAGE, level="error"
                )
                return
            await self._reply(
                state, player_name, format_broadcast_state(policy.state)
            )
            return

        if command in {"全服", "all"}:
            toggle = _BROADCAST_TOGGLE_ALIASES.get(argument.lower())
            if toggle is None:
                await self._reply(
                    state, player_name, _BROADCAST_USAGE, level="error"
                )
                return
            enabled = toggle
            updated = await self._update_broadcast(
                state,
                player_name,
                lambda current: BroadcastState(
                    all=enabled, players=list(current.players)
                ),
            )
            if updated is not None:
                await self._reply(
                    state,
                    player_name,
                    f"全服广播已{'开启' if toggle else '关闭'}\n"
                    + format_broadcast_state(updated),
                    level="success",
                )
            return

        if command in {"玩家", "player"}:
            parts = argument.split(None, 1)
            if len(parts) != 2:
                await self._reply(
                    state, player_name, _BROADCAST_USAGE, level="error"
                )
                return
            name = parts[0].strip()
            toggle = _BROADCAST_TOGGLE_ALIASES.get(parts[1].strip().lower())
            if not name or toggle is None:
                await self._reply(
                    state, player_name, _BROADCAST_USAGE, level="error"
                )
                return
            updated = await self._update_broadcast(
                state,
                player_name,
                lambda current: _with_player(current, name, toggle),
            )
            if updated is not None:
                action = "加入" if toggle else "移出"
                await self._reply(
                    state,
                    player_name,
                    f"已{action}广播名单: {name}\n"
                    + format_broadcast_state(updated),
                    level="success",
                )
            return

        if command in {"列表", "list"}:
            if argument:
                await self._reply(
                    state, player_name, _BROADCAST_USAGE, level="error"
                )
                return
            players = policy.state.players
            body = "、".join(players) if players else "无"
            await self._reply(state, player_name, f"广播玩家名单: {body}")
            return

        if command in {"重置", "reset"}:
            if argument:
                await self._reply(
                    state, player_name, _BROADCAST_USAGE, level="error"
                )
                return
            updated = await self._update_broadcast(
                state, player_name, lambda _current: BroadcastState()
            )
            if updated is not None:
                await self._reply(
                    state, player_name, "已重置广播策略（全服关闭、名单清空）",
                    level="success",
                )
            return

        await self._reply(state, player_name, _BROADCAST_USAGE, level="error")

    async def _update_broadcast(
        self,
        state: ConnectionState,
        player_name: str,
        mutate: Callable[[BroadcastState], BroadcastState],
    ) -> BroadcastState | None:
        """Apply one policy mutation; a persistence failure leaves state as-is."""
        policy = self._broadcast
        if policy is None:  # pragma: no cover - guarded by the caller
            return None
        try:
            return await policy.update(mutate)
        except BroadcastStateWriteError:
            await self._reply(
                state, player_name, "广播状态保存失败，策略未改变", level="error"
            )
            return None

    async def handle_help(
        self, state: ConnectionState, *, player_name: str
    ) -> None:
        lines = render_command_help(self._settings.minecraft.command_tree)
        await self._reply(state, player_name, "\n".join(lines))

    # -- helpers --------------------------------------------------------------

    def _player(self, state: ConnectionState, player_name: str) -> PlayerRuntime:
        return self._sessions.player(state.id, player_name)

    def _build_sink(
        self,
        state: ConnectionState,
        player_name: str,
        conversation_id: str,
        question: str,
    ) -> EventSink:
        tellraw = make_tellraw_sender(
            state,
            self._flow,
            target=player_name or "@a",
            log_raw=self._log_raw,
        )
        bus = self._buses.get_or_create(state.id)
        delivery = TextDelivery(
            player_name=player_name,
            conversation_id=conversation_id,
            bus=bus,
            tellraw=tellraw,
            agent_color=self._settings.minecraft.agent_color,
            error_color=self._settings.minecraft.error_color,
        )
        return self._wrap_broadcast(state, player_name, question, delivery)

    def _wrap_broadcast(
        self,
        state: ConnectionState,
        player_name: str,
        question: str,
        delivery: TextDelivery,
    ) -> EventSink:
        """Wrap ``delivery`` when the policy matches the player at submit time.

        The decision is made once here: a policy change mid-run applies to the
        next turn, and the wrapped sinks stay identical to ``TextDelivery`` for
        every event except a successful completion.
        """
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
            target=player_name or "@a",
            log_raw=self._log_raw,
        )
        await sender(rendered, color)


__all__ = [
    "HostCommandHandlers",
    "ParsedCommand",
    "render_command_help",
]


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
