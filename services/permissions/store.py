"""保留原始差异；只改目标玩家的指定层，不把继承值写回。"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .rules import WRITABLE, PermissionConfigError, Policy, player_key


def read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        if not path.is_symlink():
            return None
        raise PermissionConfigError("权限文件链接失效") from None
    except OSError:
        raise PermissionConfigError("权限文件无法读取") from None


def prepare(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        except OSError:
            temp.unlink(missing_ok=True)
            raise
    return temp


def describe(user: dict[str, Any]) -> str:
    if not user:
        return "继承"
    values = [f"角色={user.get('role', '继承')}"]
    values.extend(f"{k}={str(v).lower()}" for k, v in user.get("permissions", {}).items())
    return "，".join(values)


def edit(
    data: bytes | None,
    policy: Policy,
    target: str,
    world: str | None,
    action: str,
    role: str | None,
    node: str | None,
    value: bool | None,
) -> tuple[bytes | None, str, str]:
    if action == "role" and role and node is None and value is None:
        policy.chain(role)
    elif action in ("set", "unset") and role is None:
        if node not in WRITABLE:
            raise PermissionConfigError("无效节点或禁止修改 mcai.permissions")
        if (action == "set" and type(value) is not bool) or (
            action == "unset" and value is not None
        ):
            raise PermissionConfigError("set 只接受 true 或 false，unset 不接受值")
    elif action != "reset" or role is not None or node is not None or value is not None:
        raise PermissionConfigError("无效的权限操作或参数")

    root = json.loads(data) if data is not None else {}
    layer = root
    if world:
        worlds = root.setdefault("worlds", {})
        world_name = next((w for w in worlds if w.lower() == world), world)
        layer = worlds.setdefault(world_name, {})
    users = layer.setdefault("users", {})
    key = player_key(target)
    name = next((n for n in users if player_key(n) == key), target.strip())
    user = users.setdefault(name, {})
    before = describe(user)
    previous = (user.get("role"), user.get("permissions", {}).copy())
    if action == "role":
        user["role"] = role
    elif action == "set":
        user.setdefault("permissions", {})[node] = value
    elif action == "unset":
        user.get("permissions", {}).pop(node, None)
    else:
        user.clear()
    after = describe(user)
    if previous == (user.get("role"), user.get("permissions", {})):
        return None, before, after
    if not user.get("permissions"):
        user.pop("permissions", None)
    if not user:
        del users[name]
    if not users:
        del layer["users"]
    if world and not layer:
        del worlds[world_name]
        if not worlds:
            del root["worlds"]
    return (json.dumps(root, ensure_ascii=False, indent=2) + "\n").encode(), before, after
