"""读取不等待锁；文件监听、管理员重载和修改共用一把锁与同一份快照。"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Callable
from contextlib import suppress
from uuid import uuid4

from config.logging import get_logger
from config.observability import record_step_event
from config.redaction import before_sensitive_field, redact_login, truncate_for_log
from config.settings import Settings

from . import store
from .rules import (
    MANAGE,
    NODES,
    PRESETS,
    Decision,
    Entry,
    PermissionConfigError,
    Policy,
    parse,
    player_key,
    world_key,
)

logger = get_logger(__name__)
Guard = Callable[[], bool]
_POLL_SECONDS = 0.5


def _audit(event: str, **fields: object) -> None:
    log = logger.warning if event.endswith(("failed", "rejected")) else logger.info
    log(event, **fields)
    record_step_event(f"permissions-{uuid4().hex}", event, fields)


def _identity(name: str) -> str:
    if not name.isprintable() or re.search(r"eyJ[\w-]+\.[\w-]+\.[\w-]+|sk-[\w-]{8,}", name):
        return "[REDACTED]"
    return truncate_for_log(before_sensitive_field(redact_login(name)), 64)


def _entry(entry: Entry | None) -> str:
    return (
        store.describe({"role": entry.role or "继承", "permissions": entry.permissions})
        if entry
        else "继承"
    )


class PermissionService:
    def __init__(self, settings: Settings) -> None:
        self._admins = frozenset(player_key(n) for n in settings.auth.admins)
        self._dev = settings.dev_mode
        self._path = settings.permissions.path
        self._watch = settings.permissions.watch_files
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._stopped = False
        self._error: str | None = None
        try:
            self._data = store.read(self._path)
            self._policy = parse(self._data, 1)
        except PermissionConfigError as exc:
            raise PermissionConfigError(f"permissions.file ({self._path.name}): {exc}") from None

    @property
    def version(self) -> int:
        return self._policy.version

    def summary(self) -> str:
        source = "内置预设" if self._data is None else "已加载差异"
        watch = "开" if self._watch else "关"
        status = "，外部文件异常，保留上版" if self._error else ""
        return f"{source} ({self._path.name})，v{self.version}，{len(self._policy.worlds)} 个世界，自动重载：{watch}{status}"

    def _check(self, policy: Policy, key: str, world_id: str | None, node: str) -> Decision:
        if node not in NODES:
            raise PermissionConfigError("未知权限节点")
        if key in self._admins or node == MANAGE:
            return Decision(key in self._admins, False, "auth.admins", policy.version)
        if self._dev:
            return Decision(True, False, "dev_mode", policy.version)
        if world_id is not None:
            return policy.resolve(key, policy.worlds.get(world_id.lower()), node)
        base = policy.resolve(key, None, node)
        for layer in policy.worlds.values():
            if policy.resolve(key, layer, node).allowed != base.allowed:
                return Decision(False, True, "世界身份尚未就绪", policy.version)
        return base

    def check(self, player_name: str, world_id: str | None, node: str) -> Decision:
        return self._check(self._policy, player_key(player_name), world_id, node)

    def check_global(self, player_name: str, node: str) -> Decision:
        """比较世界覆盖时只看全局规则，区别于存档身份未知。"""
        return self._check(self._policy, player_key(player_name), "", node)

    def allows(self, player_name: str, world_id: str | None, *nodes: str) -> bool:
        policy, key = self._policy, player_key(player_name)
        return all(self._check(policy, key, world_id, node).allowed for node in nodes)

    def capabilities(self, player_name: str, world_id: str | None) -> frozenset[str]:
        policy, key = self._policy, player_key(player_name)
        return frozenset(node for node in NODES if self._check(policy, key, world_id, node).allowed)

    def roles(self) -> tuple[str, ...]:
        return (*self._policy.parents, "admin")

    def role_info(self, role: str) -> str:
        if role == "admin":
            return "admin：仅 auth.admins，允许全部节点，不可分配"
        policy = self._policy
        chain = policy.chain(role)
        lines = [" → ".join(chain)]
        for name in chain:
            entry = policy.base.roles.get(name)
            if entry and entry.permissions:
                lines.append(
                    f"{name}："
                    + "，".join(f"{k}={str(v).lower()}" for k, v in entry.permissions.items())
                )

        lines.append("内置允许：" + ("、".join(sorted(PRESETS[chain[-1]])) or "无"))
        return "\n".join(lines)

    def user_info(self, player_name: str, world_id: str | None) -> str:
        policy, key = self._policy, player_key(player_name)
        layer = policy.worlds.get(world_id.lower()) if world_id else None
        user = policy.base.users.get(key)
        local = layer.users.get(key) if layer else None
        role = (local and local.role) or (user and user.role) or "player"
        if key in self._admins:
            role = "admin（忽略普通规则）"
        elif self._dev:
            role += "（dev_mode 放行业务节点）"
        scope = f"{world_id}：{_entry(local)}" if world_id else "世界身份尚未就绪"
        return f"{player_name} · v{policy.version}\n全局：{_entry(user)}\n{scope}\n角色：{role}\n{self._effects(key, world_id)}"

    def _effects(self, key: str, world: str | None) -> str:
        groups: dict[str, list[str]] = {}
        for node in NODES:
            decision = self._check(self._policy, key, world, node)
            state = "等待世界" if decision.pending else "允许" if decision.allowed else "拒绝"
            groups.setdefault(state, []).append(node)
        return "；".join(f"{state}：{'、'.join(nodes)}" for state, nodes in groups.items())

    async def start(self) -> None:
        self._stopped = False
        if self._watch and self._task is None:
            self._task = asyncio.create_task(self._monitor(), name="permission-watch")

    async def stop(self) -> None:
        self._stopped = True
        if self._task:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        async with self._lock:
            pass  # 等待进行中的写入完成或清理临时文件

    async def _monitor(self) -> None:
        previous = None
        while True:
            await asyncio.sleep(_POLL_SECONDS)
            async with self._lock:
                try:
                    data = await asyncio.to_thread(store.read, self._path)
                    if data != self._data and data != previous:
                        previous = data
                        continue  # 连续两次内容相同才加载，合并编辑器保存事件
                    previous = None
                    self._load(data, "watch")
                except PermissionConfigError as exc:
                    self._failed(exc)

    def _failed(self, exc: PermissionConfigError) -> None:
        if self._error != str(exc):
            _audit(
                "permission_reload_failed",
                version=self.version,
                source="permissions.file",
                reason="文件无效或不可读，保留上版",
            )
        self._error = str(exc)

    def _load(self, data: bytes | None, source: str) -> bool:
        if data == self._data:
            if self._error:
                _audit("permission_file_recovered", version=self.version)
                self._error = None
            return False
        if data is None:
            raise PermissionConfigError("权限文件已丢失，保留上版；请恢复文件或保存 {}")
        policy = parse(data, self.version + 1)
        self._data, self._policy = data, policy
        self._error = None
        _audit(
            "permission_reloaded",
            source=source,
            version=self.version,
            users=len(policy.base.users),
            roles=len(policy.base.roles),
            worlds=len(policy.worlds),
        )
        return True

    def _authorize(self, actor: str, guard: Guard) -> None:
        if self._stopped or not guard():
            raise PermissionConfigError("服务已停止、连接失效或世界已变化")
        if player_key(actor) not in self._admins:
            raise PermissionConfigError("仅 auth.admins 可管理权限")

    def _sync(self, data: bytes | None, source: str, *, writing: bool) -> bool:
        try:
            changed = self._load(data, source)
        except PermissionConfigError as exc:
            self._failed(exc)
            raise PermissionConfigError(
                f"{self._path.name}：{exc}，仍使用 v{self.version}"
            ) from None
        if changed and writing:
            raise PermissionConfigError("权限文件已被外部修改，已加载新版本，请重试")
        return changed

    async def reload(self, actor: str, *, guard: Guard) -> str:
        async with self._lock:
            try:
                self._authorize(actor, guard)
                data = await asyncio.to_thread(store.read, self._path)
                self._authorize(actor, guard)
                changed = self._sync(data, "manual", writing=False)
            except PermissionConfigError as exc:
                _audit(
                    "permission_reload_rejected",
                    player_name=_identity(actor),
                    version=self.version,
                    reason="外部文件无效" if self._error else str(exc),
                )
                raise
            _audit(
                "permission_reload_requested",
                player_name=_identity(actor),
                changed=changed,
                version=self.version,
            )
            return ("重载成功" if changed else "权限无变化") + f"，v{self.version}"

    async def update(
        self,
        actor: str,
        target: str,
        action: str,
        *,
        world_id: str | None = None,
        role: str | None = None,
        node: str | None = None,
        value: bool | None = None,
        guard: Guard,
    ) -> str:
        async with self._lock:
            audit = {"player_name": _identity(actor), "target": _identity(target)}
            try:
                self._authorize(actor, guard)
                key = player_key(target)
                if key in self._admins:
                    raise PermissionConfigError("不能修改管理员的权限")
                world = world_key(world_id) if world_id is not None else None
                audit["scope"] = world or "全局"
                data = await asyncio.to_thread(store.read, self._path)
                self._authorize(actor, guard)
                self._sync(data, "external", writing=True)
                candidate, old, new = store.edit(
                    data, self._policy, target, world, action, role, node, value
                )
                if candidate is not None:
                    policy = parse(candidate, self.version + 1)
                    await self._commit(candidate, policy, actor, guard)
            except PermissionConfigError as exc:
                reason = "外部文件无效" if self._error else str(exc)
                _audit("permission_update_rejected", **audit, reason=reason, version=self.version)
                raise
            result = "已保存" if candidate is not None else "无变化"
            _audit(
                "permission_updated",
                **audit,
                action=action,
                before=truncate_for_log(old, 512),
                after=truncate_for_log(new, 512),
                result=result,
                version=self.version,
            )
            # 空字符串在策略查找中不是 UUID；全局写入只解释全局，不猜测当前世界。
            effects = self._effects(key, world or "")
            return (
                f"{audit['scope']} · {target} · {result} v{self.version}\n{old} → {new}\n{effects}"
            )

    async def _commit(self, candidate: bytes, policy: Policy, actor: str, guard: Guard) -> None:
        try:
            task = asyncio.create_task(asyncio.to_thread(store.prepare, self._path, candidate))
            try:
                temp = await asyncio.shield(task)
            except asyncio.CancelledError:
                temp = await task
                temp.unlink(missing_ok=True)
                raise
            try:
                # 复核、替换与发布间没有 await，避免连接切换、取消或其他请求插入。
                self._sync(store.read(self._path), "external", writing=True)
                self._authorize(actor, guard)
                if self._data is None:
                    try:
                        os.link(temp, self._path)
                    except FileExistsError:
                        self._sync(store.read(self._path), "external", writing=True)
                        raise PermissionConfigError("权限文件创建冲突，请重试") from None
                else:
                    os.replace(temp, self._path)
                self._data, self._policy = candidate, policy
            finally:
                with suppress(OSError):
                    temp.unlink(missing_ok=True)
        except OSError:
            raise PermissionConfigError("权限文件保存失败，请检查目录与写入权限") from None
