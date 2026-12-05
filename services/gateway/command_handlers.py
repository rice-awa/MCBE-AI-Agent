"""In-game command handling for the Agent gateway.

Only the commands that still have a product meaning are implemented:

``#登录``, ``AGENT 聊天``, ``AGENT 保存``, ``AGENT 对话``,
``AGENT 连续模式``, ``AGENT 上下文``, ``切换模型`` and ``帮助``.

Approval, templates, variables, MCP, wiki, broadcast and direct admin command
execution were removed with the legacy agent.  Their old command types answer
with an explicit "removed in the architecture refactor" error instead of
silently succeeding.
"""

from __future__ import annotations

from typing import Any

from mcbe_ws_sdk import FlowControlSettings
from mcbe_ws_sdk.command.registry import ParsedCommand
from mcbe_ws_sdk.gateway.connection import ConnectionState

from config.logging import get_logger
from config.settings import Settings
from core.session import (
    DEFAULT_CONVERSATION_ID,
    ConnectionRuntime,
    PlayerRuntime,
    normalize_conversation_id,
)
from services.auth.jwt_handler import JWTHandler
from services.gateway.delivery import TextDelivery, make_tellraw_sender
from services.gateway.events import EventBusRegistry
from services.gateway.session_store import HostSessionStore

logger = get_logger(__name__)

REMOVED_COMMAND_TYPES = frozenset(
    {
        "template",
        "setting",
        "settings",
        "variable",
        "variables",
        "mcp",
        "wiki",
        "mcwiki",
        "broadcast",
        "tool_approve",
        "tool_deny",
        "approve",
        "deny",
        "run_command",
        "command",
    }
)

_CONVERSATION_ALIASES = {
    "new": "new",
    "新建": "new",
    "新": "new",
    "switch": "switch",
    "切换": "switch",
    "clear": "clear",
    "清除": "clear",
    "清空": "clear",
    "status": "status",
    "状态": "status",
    "list": "list",
    "列表": "list",
    "save": "save",
    "保存": "save",
    "restore": "restore",
    "恢复": "restore",
    "delete": "delete",
    "删除": "delete",
    "saved": "saved",
}

_ON_VALUES = frozenset({"开启", "开", "on", "true", "1"})
_OFF_VALUES = frozenset({"关闭", "关", "off", "false", "0"})
_STATUS_VALUES = frozenset({"", "状态", "status"})


def _toggle_value(content: str) -> bool | None:
    """Return ``True``/``False`` for a toggle, ``None`` for status/unknown."""
    value = content.strip().lower()
    if value in _ON_VALUES:
        return True
    if value in _OFF_VALUES:
        return False
    return None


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
        log_raw: bool = False,
    ) -> None:
        self._settings = settings
        self._jwt = jwt_handler
        self._sessions = sessions
        self._buses = buses
        self._agent_app = agent_app
        self._flow = flow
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

        if not self.check_auth(state):
            await self._reply(state, player_name, "请先登录", level="error")
            return

        if cmd_type == "chat":
            await self.handle_chat(state, content, player_name=player_name)
        elif cmd_type == "save":
            await self.handle_save(state, player_name=player_name)
        elif cmd_type == "conversation":
            await self.handle_conversation(state, content, player_name=player_name)
        elif cmd_type == "continuous_mode":
            await self.handle_continuous_mode(state, content, player_name=player_name)
        elif cmd_type == "context":
            await self.handle_context(state, content, player_name=player_name)
        elif cmd_type == "switch_model":
            await self.handle_switch_model(state, content, player_name=player_name)
        elif cmd_type == "help":
            await self.handle_help(state, player_name=player_name)
        elif cmd_type == "chat_script":
            # ScriptEvent delivery is gone; the command still means "chat".
            await self.handle_chat(state, content, player_name=player_name)
        else:
            await self.handle_removed_command(state, cmd_type, player_name=player_name)

    # -- auth -----------------------------------------------------------------

    def check_auth(self, state: ConnectionState) -> bool:
        if self._settings.dev_mode:
            return True
        session = self._sessions.get(state.id)
        return session is not None and session.authenticated

    async def handle_login(
        self, state: ConnectionState, password: str, *, player_name: str
    ) -> None:
        password = password.strip()
        if not password:
            await self._reply(state, player_name, "请输入密码", level="error")
            return
        if not self._jwt.verify_password(password):
            await self._reply(state, player_name, "密码错误", level="error")
            return
        self._session(state).authenticated = True
        await self._reply(state, player_name, "登录成功", level="success")

    async def reply_not_logged_in(
        self, state: ConnectionState, *, player_name: str
    ) -> None:
        await self._reply(state, player_name, "请先登录", level="error")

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
        if not self.check_auth(state):
            await self._reply(state, player_name, "请先登录", level="error")
            return

        message = content.strip()
        if not message:
            await self._reply(state, player_name, "消息不能为空", level="error")
            return

        runtime = self._player(state, player_name)
        sink = self._build_sink(state, player_name, runtime.conversation())
        result = self._agent_app.submit(
            connection_id=state.id,
            player_name=player_name,
            conversation_id=runtime.conversation(),
            text=message,
            sink=sink,
            provider_name=runtime.current_provider,
            context_enabled=runtime.context_enabled,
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

    async def handle_save(
        self, state: ConnectionState, *, player_name: str
    ) -> None:
        runtime = self._player(state, player_name)
        result = await self._agent_app.session(
            connection_id=state.id,
            player_name=player_name,
            action="save",
            conversation_id=runtime.conversation(),
        )
        await self._reply_session(state, player_name, runtime, "save", result)

    async def handle_conversation(
        self, state: ConnectionState, content: str, *, player_name: str
    ) -> None:
        runtime = self._player(state, player_name)
        parts = content.strip().split(maxsplit=1)
        head = parts[0].lower() if parts else ""
        raw_action = _CONVERSATION_ALIASES.get(head) if head else "status"
        action = raw_action or "status"
        if head and raw_action is None:
            await self._reply(
                state,
                player_name,
                "用法: AGENT 对话 <new/switch/clear/status/list/save/restore/delete>",
                level="error",
            )
            return

        arg = parts[1].strip() if len(parts) > 1 else ""
        if action in {"switch", "restore", "delete"} and not arg:
            await self._reply(state, player_name, "请提供对话 ID", level="error")
            return

        conversation_arg: str | None
        session_arg: str | None = None
        if action == "new" or action in {"list", "saved"}:
            conversation_arg = None
        elif action == "switch":
            conversation_arg = arg
        elif action == "restore":
            # Restore a saved session into the currently active conversation.
            conversation_arg = runtime.conversation()
            session_arg = arg
        elif action == "delete" and arg.startswith("s-"):
            # Saved-session identifier rather than a conversation id.
            conversation_arg = None
            session_arg = arg
        elif action == "delete":
            conversation_arg = arg
        else:  # clear / save / status
            conversation_arg = runtime.conversation()

        result = await self._agent_app.session(
            connection_id=state.id,
            player_name=player_name,
            action=action,
            conversation_id=conversation_arg,
            session_id=session_arg,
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
            runtime.active_conversation_id = normalize_conversation_id(updated)
        elif action == "delete":
            deleted = data.get("deleted_conversation_id")
            if isinstance(deleted, str) and deleted == runtime.conversation():
                runtime.active_conversation_id = DEFAULT_CONVERSATION_ID
        elif action in {"new", "switch", "restore", "clear"}:
            runtime.active_conversation_id = normalize_conversation_id(
                data.get("conversation_id") or runtime.active_conversation_id
            )

        if action in {"list", "saved"}:
            await self._reply(state, player_name, self._format_conversations(data))
        elif action == "status":
            await self._reply(state, player_name, self._format_status(runtime))
        elif action == "clear":
            await self._reply(state, player_name, "已清空当前对话", level="success")
        elif action == "save":
            await self._reply(state, player_name, "已保存当前对话", level="success")
        elif action == "delete":
            await self._reply(state, player_name, "已删除对话", level="success")
        elif action == "new":
            await self._reply(
                state,
                player_name,
                f"已新建对话: {runtime.conversation()}",
                level="success",
            )
        else:
            await self._reply(
                state,
                player_name,
                f"已切换到对话: {runtime.conversation()}",
                level="success",
            )

    @staticmethod
    def _format_conversations(data: dict[str, object]) -> str:
        items = data.get("conversations")
        is_saved = False
        if not isinstance(items, list) or not items:
            items = data.get("sessions")
            is_saved = True
        if not isinstance(items, list) or not items:
            return "暂无存档" if is_saved else "暂无对话"
        lines = ["存档列表:" if is_saved else "对话列表:"]
        for item in items:
            if isinstance(item, dict):
                ident = (
                    item.get("session_id")
                    or item.get("conversation_id")
                    or item.get("id")
                    or "?"
                )
                title = item.get("title") or ""
                active = (
                    " (当前)"
                    if item.get("active") or item.get("is_active")
                    else ""
                )
                lines.append(f"• {ident}{active} {title}".rstrip())
            else:
                lines.append(f"• {item}")
        return "\n".join(lines)

    def _format_status(self, runtime: PlayerRuntime) -> str:
        context_text = (
            self._settings.minecraft.context_enabled_text
            if runtime.context_enabled
            else self._settings.minecraft.context_disabled_text
        )
        provider = runtime.current_provider or self._settings.providers.default
        return (
            f"当前对话: {runtime.conversation()}\n"
            f"上下文: {context_text}\n"
            f"模型实例: {provider}"
        )

    # -- switches -------------------------------------------------------------

    async def handle_continuous_mode(
        self, state: ConnectionState, content: str, *, player_name: str
    ) -> None:
        runtime = self._player(state, player_name)
        value = _toggle_value(content)
        if value is None and content.strip().lower() not in _STATUS_VALUES:
            await self._reply(
                state, player_name, "用法: AGENT 连续模式 <开启/关闭/状态>", level="error"
            )
            return
        if value is None:
            status = "开启" if runtime.continuous_mode else "关闭"
            await self._reply(state, player_name, f"连续模式: {status}")
            return
        runtime.continuous_mode = value
        await self._reply(
            state,
            player_name,
            f"连续模式已{'开启' if value else '关闭'}",
            level="success",
        )

    async def handle_context(
        self, state: ConnectionState, content: str, *, player_name: str
    ) -> None:
        runtime = self._player(state, player_name)
        value = _toggle_value(content)
        if value is None and content.strip().lower() not in _STATUS_VALUES:
            await self._reply(
                state, player_name, "用法: AGENT 上下文 <开启/关闭/状态>", level="error"
            )
            return
        if value is None:
            status = (
                self._settings.minecraft.context_enabled_text
                if runtime.context_enabled
                else self._settings.minecraft.context_disabled_text
            )
            await self._reply(state, player_name, f"上下文: {status}")
            return
        runtime.context_enabled = value
        text = (
            self._settings.minecraft.context_enabled_text
            if value
            else self._settings.minecraft.context_disabled_text
        )
        await self._reply(state, player_name, f"上下文已{text}", level="success")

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

    async def handle_help(
        self, state: ConnectionState, *, player_name: str
    ) -> None:
        lines = ["可用命令:"]
        for prefix, item in self._settings.minecraft.commands.items():
            if isinstance(item, str):
                lines.append(f"• {prefix}")
            else:
                usage = f" {item.usage}" if item.usage else ""
                description = f" - {item.description}" if item.description else ""
                lines.append(f"• {prefix}{usage}{description}")
        await self._reply(state, player_name, "\n".join(lines))

    async def handle_removed_command(
        self, state: ConnectionState, cmd_type: str, *, player_name: str
    ) -> None:
        await self._reply(
            state,
            player_name,
            f"该功能已在架构重构中移除: {cmd_type}",
            level="error",
        )

    # -- helpers --------------------------------------------------------------

    def _session(self, state: ConnectionState) -> ConnectionRuntime:
        return self._sessions.require(state.id)

    def _player(self, state: ConnectionState, player_name: str) -> PlayerRuntime:
        return self._session(state).player(player_name)

    def _build_sink(
        self, state: ConnectionState, player_name: str, conversation_id: str
    ) -> TextDelivery:
        tellraw = make_tellraw_sender(
            state,
            self._flow,
            target=player_name or "@a",
            log_raw=self._log_raw,
        )
        bus = self._buses.get_or_create(state.id)
        return TextDelivery(
            player_name=player_name,
            conversation_id=conversation_id,
            bus=bus,
            tellraw=tellraw,
            agent_color=self._settings.minecraft.agent_color,
            error_color=self._settings.minecraft.error_color,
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
    "REMOVED_COMMAND_TYPES",
]
