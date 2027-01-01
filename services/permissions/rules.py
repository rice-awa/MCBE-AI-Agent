"""严格解析差异，按单一角色和作用域解释节点。认证及功能开关由入口负责。"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any
from uuid import UUID

MANAGE = "mcai.permissions"
NODES = {
    "mcai.model": "查看和切换模型",
    "mcai.command": "执行游戏命令",
    "mcai.workspace": "共享工程读写与预检",
    "mcai.workspace.export": "导出工程（还需 mcai.workspace）",
    "mcai.script": "运行脚本、订阅与个人调度",
    "mcai.script.deploy": "管理世界部署（还需 mcai.script）",
    "mcai.broadcast": "管理本世界广播",
    MANAGE: "管理权限（仅 auth.admins）",
}
WRITABLE = (NODES.keys() - {MANAGE}) | {"mcai.*"}
_BUILDER = frozenset({"mcai.model", "mcai.command"})
PRESETS = {
    "player": frozenset(),
    "builder": _BUILDER,
    "developer": _BUILDER | {"mcai.workspace", "mcai.workspace.export", "mcai.script"},
}


class PermissionConfigError(ValueError):
    """可向管理员展示的错误；不包含绝对路径和未经校验的字段值。"""


def world_key(name: str) -> str:
    if not re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", name, re.I
    ):
        raise PermissionConfigError("worlds 的键必须是标准 UUIDv4")
    return str(UUID(name))


def player_key(name: str) -> str:
    if not name.strip() or not name.strip().isprintable():
        raise PermissionConfigError("玩家名不能为空或含控制字符")
    return name.strip().casefold()


class _Pairs(list[tuple[str, Any]]):
    """保留 JSON 对象的重复键，并与数组区分。"""


def _object(value: Any, path: str, fields: set[str] | None = None) -> dict[str, Any]:
    if not isinstance(value, _Pairs):
        raise PermissionConfigError(f"{path} 必须是对象")
    result = {}
    for key, item in value:
        if not key.isprintable() or "/" in key or "\\" in key or "#login" in key.casefold():
            raise PermissionConfigError(f"{path} 包含非法键")
        if key in result:
            raise PermissionConfigError(f"{path}.{key} 重复键")
        if fields is not None and key not in fields:
            raise PermissionConfigError(f"{path}.{key} 未知或禁止设置的字段")
        result[key] = item
    return result


@dataclass(frozen=True)
class Entry:
    name: str
    role: str | None
    permissions: Mapping[str, bool]


@dataclass(frozen=True)
class Layer:
    users: Mapping[str, Entry]
    roles: Mapping[str, Entry]


def _entries(
    layer: dict[str, Any], path: str, *, users: bool, roles: set[str], local: bool
) -> Mapping[str, Entry]:
    section = "users" if users else "roles"
    prefix = f"{path}.{section}"
    result: dict[str, Entry] = {}
    for name, raw in _object(layer.get(section, _Pairs()), prefix).items():
        loc = f"{prefix}.{name}"
        if users:
            key = player_key(name)
            if key in result:
                raise PermissionConfigError(f"{loc} 与 {result[key].name} 归一化后重名")
        else:
            key = name
            if name == "admin" or not re.fullmatch(r"[a-z][a-z0-9_-]*", name):
                raise PermissionConfigError(f"{loc} 非法或保留角色名")
            if local and name not in roles:
                raise PermissionConfigError(f"{loc} 未定义全局角色")
        custom = not users and not local and name not in PRESETS
        fields = {"permissions"}
        if users:
            fields.add("role")
        elif custom:
            fields.add("extends")
        item = _object(raw, loc, fields)
        ref = "role" if users else "extends"
        role = item.get(ref)
        if (custom or ref in item) and (
            not isinstance(role, str) or role not in roles or role == "admin"
        ):
            raise PermissionConfigError(f"{loc}.{ref} 必须指向已有非管理员角色")
        permissions = _object(item.get("permissions", _Pairs()), f"{loc}.permissions", WRITABLE)
        for node, value in permissions.items():
            if type(value) is not bool:
                raise PermissionConfigError(f"{loc}.permissions.{node} 必须是布尔值")
        result[key] = Entry(name, role, MappingProxyType(permissions))
    return MappingProxyType(result)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    pending: bool
    source: str
    version: int
    key: str | None = None
    chain: tuple[str, ...] = ()


@dataclass(frozen=True)
class Policy:
    version: int
    base: Layer
    worlds: Mapping[str, Layer]
    parents: Mapping[str, str | None]

    def chain(self, role: str) -> tuple[str, ...]:
        if role not in self.parents:
            raise PermissionConfigError("角色不存在或不可分配")
        path = [role]
        while parent := self.parents[path[-1]]:
            path.append(parent)
        return tuple(path)

    def resolve(self, key: str, world: Layer | None, node: str) -> Decision:
        local = world.users.get(key) if world else None
        user = self.base.users.get(key)
        role = (local and local.role) or (user and user.role) or "player"
        chain = self.chain(role)
        for scope, layer, personal in (("本世界", world, local), ("全局", self.base, user)):
            if layer is None:
                continue
            for index, entry in enumerate([personal, *(layer.roles.get(r) for r in chain)]):
                if not entry:
                    continue
                for match in (node, "mcai.*"):
                    if match in entry.permissions:
                        path = chain[:index]
                        subject = "角色 " + " → ".join(path) if index else f"个人 {entry.name}"
                        return Decision(
                            entry.permissions[match],
                            False,
                            f"{scope}{subject} · {match}",
                            self.version,
                            match,
                            path,
                        )
        allowed = node in PRESETS[chain[-1]]
        assignment = (
            "本世界指定" if local and local.role else "全局指定" if user and user.role else "默认"
        )
        source = assignment + "，内置预设 " + " → ".join(chain)
        return Decision(allowed, False, source, self.version, node, chain)


def parse(data: bytes | None, version: int) -> Policy:
    try:
        raw = json.loads(
            data.decode("utf-8") if data is not None else "{}", object_pairs_hook=_Pairs
        )
    except json.JSONDecodeError as exc:
        raise PermissionConfigError(f"JSON 无效，第 {exc.lineno} 行第 {exc.colno} 列") from None
    except (ValueError, RecursionError):
        raise PermissionConfigError("无效的 UTF-8 JSON 文件") from None
    root = _object(raw, "$", {"roles", "users", "worlds"})
    names = PRESETS.keys() | _object(root.get("roles", _Pairs()), "$.roles").keys()

    def layer(obj: dict[str, Any], path: str, local: bool) -> Layer:
        roles = _entries(obj, path, users=False, roles=names, local=local)
        users = _entries(obj, path, users=True, roles=names, local=local)
        return Layer(users, roles)

    base = layer(root, "$", False)
    parents: dict[str, str | None] = dict.fromkeys(PRESETS)
    parents.update({name: entry.role for name, entry in base.roles.items()})
    checked: set[str] = set()
    for role in parents:
        seen: dict[str, None] = {}
        current: str | None = role
        while current and current not in checked:
            if current in seen:
                raise PermissionConfigError("roles 继承环：" + " → ".join([*seen, current]))
            seen[current] = None
            current = parents[current]
        checked.update(seen)
    worlds = {}
    originals: dict[str, str] = {}
    for name, value in _object(root.get("worlds", _Pairs()), "$.worlds").items():
        key = world_key(name)
        path = f"$.worlds.{name}"
        if key in worlds:
            raise PermissionConfigError(f"{path} 与 {originals[key]} 归一化后重复")
        originals[key] = name
        worlds[key] = layer(_object(value, path, {"roles", "users"}), path, True)
    return Policy(version, base, MappingProxyType(worlds), MappingProxyType(parents))
