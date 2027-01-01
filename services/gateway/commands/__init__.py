"""游戏命令清单：SDK 只识别首词，Host 负责固定子词、参数和权限。"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from functools import partial
from typing import TYPE_CHECKING

from mcbe_ws_sdk import CommandRegistry
from mcbe_ws_sdk.command.registry import ParsedCommand

from config.redaction import LOGIN_MARKER

if TYPE_CHECKING:
    from services.gateway.command_handlers import HostCommandHandlers

LOGIN = "#login"
HELP = "#help"
CHAT = "AI"
MENTION = "@ai"


def contains_login(message: str) -> bool:
    """旧登录词也可能携带口令，只用于阻止误发送。"""
    return LOGIN_MARKER.search(message) is not None


class Access(Enum):
    PUBLIC = "public"
    PLAYER = "player"
    MODEL = "mcai.model"
    BROADCAST = "mcai.broadcast"
    PERMISSIONS = "mcai.permissions"

    def allows(self, authenticated: bool, has_node: Callable[[str], bool]) -> bool:
        return self is Access.PUBLIC or (
            authenticated and (self is Access.PLAYER or has_node(self.value))
        )


class Arguments(Enum):
    NONE = ""
    PASSWORD = "<password>"
    TEXT = "<text>"
    GROUP = "[group]"
    ID = "<id>"
    MODEL = "<name>"
    PLAYER = "<name> on|off"
    PERMISSIONS = "<user|world|check|role|tree|reload>"

    def parse(self, text: str) -> dict[str, str | bool] | None:
        """返回回调的关键字参数；格式不符时不携带原文。"""
        if self is Arguments.NONE:
            return {} if not text else None
        if self is Arguments.GROUP:
            return {"group": text} if not text or re.fullmatch("[a-z]+", text) else None
        if self is Arguments.PERMISSIONS:
            return {"text": text}
        if not text:
            return None
        if self is Arguments.PASSWORD:
            return {"password": text}
        if self is Arguments.TEXT:
            return {"content": text}
        if self is Arguments.MODEL:
            return {"name": text}
        if self is Arguments.ID:
            return {"conversation_id": text} if re.fullmatch(r"0*[1-9][0-9]*", text) else None
        match = re.fullmatch(r'(?:"([^"\r\n]+)"|([^"\s]+))\s+(on|off)', text)
        if not match:
            return None
        name = (match[1] or match[2]).strip()
        return {"name": name, "enabled": match[3] == "on"} if name else None


LOGIN_USAGE = f"{LOGIN} {Arguments.PASSWORD.value}"


@dataclass(frozen=True, slots=True)
class Command:
    path: str
    description: str
    access: Access
    callback: Callable[..., Awaitable[None]]
    args: Arguments = Arguments.NONE
    shortcut: str | None = None

    @property
    def usage(self) -> str:
        paths = [self.shortcut, self.path] if self.shortcut else [self.path]
        if self.path == CHAT:
            paths.append(MENTION)
        return " / ".join(f"{path} {self.args.value}".rstrip() for path in paths)

    @property
    def usage_error(self) -> str:
        path = self.shortcut or self.path
        if self.args is Arguments.ID:
            return f"用法: 只输入正整数编号，不带 #，例如 {path} 2"
        if self.args is Arguments.GROUP:
            return f"用法: {self.usage}，组名不带 #，例如 {path} session"
        if self.args is Arguments.PLAYER:
            return f'用法: {self.usage}，名字含空格时用双引号，例如 {path} "Alex Wu" on'
        return f"用法: {self.usage}"


class Commands:
    def __init__(self, definitions: tuple[Command, ...]) -> None:
        self.definitions = definitions
        self._roots: dict[str, dict[tuple[str, ...], Command]] = {}
        for command in definitions:
            path = command.path
            if not isinstance(command.access, Access) or not callable(command.callback):
                raise ValueError(f"命令缺少权限或回调: {path}")
            if not re.fullmatch(r"(?:AI|#[a-z]+)(?: [a-z]+)*", path):
                raise ValueError(f"无效命令路径: {path}")
            root, *words = path.split()
            routes = self._roots.setdefault(root, {})
            suffix = tuple(words)
            for other, previous in routes.items():
                if suffix[: len(other)] == other or other[: len(suffix)] == suffix:
                    raise ValueError(f"命令路径冲突: {path} / {previous.path}")
            routes[suffix] = command
        for command in definitions:
            shortcut = command.shortcut
            if shortcut is not None:
                if not re.fullmatch("#[a-z]+", shortcut) or shortcut in self._roots:
                    raise ValueError(f"命令简写冲突或无效: {shortcut} / {command.path}")
                self._roots[shortcut] = {(): command}
        self.registry = CommandRegistry(commands_config={root: root for root in self._roots})

    def match(self, parsed: ParsedCommand) -> tuple[Command | None, str]:
        for suffix, command in self._roots[parsed.prefix].items():
            parts = parsed.content.split(None, len(suffix))
            if tuple(parts[: len(suffix)]) == suffix:
                return command, parts[-1] if len(parts) > len(suffix) else ""
        return None, ""

    def visible(
        self, group: str, *, authenticated: bool, has_node: Callable[[str], bool]
    ) -> list[Command]:
        return [
            command
            for command in self.definitions
            if (not group or command.path.split()[0] == f"#{group}")
            and command.access.allows(authenticated, has_node)
        ]


def build_commands(handlers: HostCommandHandlers) -> Commands:
    session = handlers.handle_conversation
    player, broadcast = Access.PLAYER, Access.BROADCAST
    return Commands(
        (
            Command(LOGIN, "登录", Access.PUBLIC, handlers.handle_login, Arguments.PASSWORD),
            Command(CHAT, "发送消息", player, handlers.handle_chat, Arguments.TEXT),
            Command(HELP, "查看命令，例如 #help session", player, handlers.handle_help, Arguments.GROUP),
            Command(
                "#session new",
                "新建对话，保留历史，取消未完成的请求",
                player,
                partial(session, action="new"),
                shortcut="#new",
            ),
            Command(
                "#session list",
                "查看自己的对话",
                player,
                partial(session, action="list"),
                shortcut="#list",
            ),
            Command(
                "#session resume",
                "按编号恢复对话，取消未完成的请求",
                player,
                partial(session, action="resume"),
                Arguments.ID,
                "#resume",
            ),
            Command(
                "#model list", "查看模型实例", Access.MODEL, handlers.list_models, shortcut="#models"
            ),
            Command(
                "#model use", "切换模型实例", Access.MODEL, handlers.use_model, Arguments.MODEL, "#use"
            ),
            Command(
                "#perms", "管理权限，详见 #help perms", Access.PERMISSIONS,
                handlers.handle_permissions, Arguments.PERMISSIONS,
            ),
            Command("#stop", "停止本人的运行和排队请求", player, handlers.handle_stop),
            Command(
                "#broadcast status", "查看广播开关与名单", broadcast, handlers.broadcast_status
            ),
            Command(
                "#broadcast on", "开启本世界全员广播", broadcast,
                partial(handlers.broadcast_all, enabled=True),
            ),
            Command(
                "#broadcast off", "关闭全员广播，保留名单", broadcast,
                partial(handlers.broadcast_all, enabled=False),
            ),
            Command(
                "#broadcast player",
                "设置名单，含空格的名字用双引号",
                broadcast,
                handlers.broadcast_player,
                Arguments.PLAYER,
            ),
            Command(
                "#broadcast reset", "关闭广播并清空名单", broadcast, handlers.broadcast_reset
            ),
        )
    )
