"""世界级工作区写锁。

工作区是进程内共享的单个根目录，写锁同样是进程内单例：同一时间只允许一个玩家写，
读不阻塞。锁状态不写盘，重启即清空。租约到期后锁自动失效，``acquire`` 会顺带续期，
所以持有者持续获取即可保持锁。

锁的状态全部由 ``asyncio.Lock`` 保护；调用方都在事件循环内（工具调用与断线清理），
不需要线程锁。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import uuid4

#: 默认租约（秒）；与 ``agent.workspace.lock_lease_seconds`` 默认值一致。
DEFAULT_LEASE_SECONDS = 300.0

#: 三个锁工具的名字；文件工具隐藏时它们也必须一起隐藏。
WORKSPACE_LOCK_TOOL_NAMES: frozenset[str] = frozenset(
    {"workspace_lock", "workspace_unlock", "workspace_status"}
)


@dataclass(frozen=True, slots=True)
class LockState:
    """某一时刻的锁状态快照。"""

    holder: str | None
    expires_in: float | None
    lease_token: str | None = None
    generation: int = 0
    request_id: str | None = None

    @property
    def held(self) -> bool:
        return self.holder is not None

    def matches(self, player: str, token: str | None, request_id: str | None) -> bool:
        return (
            bool(token)
            and self.holder == player
            and self.lease_token == token
            and self.request_id == request_id
        )


@dataclass(frozen=True, slots=True)
class LockAcquireResult:
    """``acquire`` 的结果：是否成功、是否只是续期、以及当前状态。"""

    acquired: bool
    renewed: bool
    state: LockState


class WorkspaceLock:
    """单个世界级写锁：获取、续期、释放与查询。"""

    def __init__(
        self,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        self._lease_seconds = float(lease_seconds)
        self._clock = clock
        self._mutex = asyncio.Lock()
        self._holder: str | None = None
        self._expires_at: float | None = None
        self._lease_token: str | None = None
        self._request_id: str | None = None
        self._generation = 0

    @property
    def lease_seconds(self) -> float:
        return self._lease_seconds

    def _expire(self, now: float) -> None:
        if (
            self._holder is not None
            and self._expires_at is not None
            and now >= self._expires_at
        ):
            self._holder = None
            self._expires_at = None
            self._lease_token = None
            self._request_id = None

    def _state(self, now: float) -> LockState:
        if self._holder is None or self._expires_at is None:
            return LockState(
                holder=None, expires_in=None, generation=self._generation
            )
        return LockState(
            holder=self._holder,
            expires_in=max(0.0, self._expires_at - now),
            lease_token=self._lease_token,
            generation=self._generation,
            request_id=self._request_id,
        )

    async def acquire(
        self,
        player: str,
        lease_token: str | None = None,
        *,
        request_id: str | None = None,
    ) -> LockAcquireResult:
        """获取或续期写锁；被其他玩家持有时不等待，直接返回当前持有人。"""

        async with self._mutex:
            now = self._clock()
            self._expire(now)
            if self._holder is None and lease_token is None:
                self._holder = player
                self._expires_at = now + self._lease_seconds
                self._generation += 1
                self._lease_token = uuid4().hex
                self._request_id = request_id
                return LockAcquireResult(
                    acquired=True, renewed=False, state=self._state(now)
                )
            if self._state(now).matches(player, lease_token, request_id):
                self._expires_at = now + self._lease_seconds
                return LockAcquireResult(
                    acquired=True, renewed=True, state=self._state(now)
                )
            return LockAcquireResult(
                acquired=False, renewed=False, state=self._state(now)
            )

    async def renew(self, player: str, lease_token: str, request_id: str | None) -> bool:
        """只延长仍在生效的同一租约。超时或已释放时绝不重新获取。"""
        async with self._mutex:
            now = self._clock()
            self._expire(now)
            if not self._state(now).matches(player, lease_token, request_id):
                return False
            self._expires_at = now + self._lease_seconds
            return True

    async def release(
        self,
        player: str,
        *,
        lease_token: str | None = None,
        request_id: str | None = None,
    ) -> bool:
        """仅释放玩家与租约凭据都匹配的当前租约。"""

        async with self._mutex:
            now = self._clock()
            self._expire(now)
            if not self._state(now).matches(player, lease_token, request_id):
                return False
            self._holder = None
            self._expires_at = None
            self._lease_token = None
            self._request_id = None
            return True

    async def held_by(
        self, player: str, lease_token: str | None = None, request_id: str | None = None
    ) -> bool:
        """校验当前请求的写权限；仅查询持有人请用 status。"""

        return (await self.status()).matches(player, lease_token, request_id)

    @asynccontextmanager
    async def maintain(
        self, player: str, token: Callable[[], str | None], request_id: str | None
    ) -> AsyncIterator[None]:
        """轮次可在中途获取锁；导出始终只续期开始时取得的凭据。"""

        async def refresh() -> None:
            while True:
                await asyncio.sleep(self.lease_seconds / 3)
                current = token()
                if current:
                    await self.renew(player, current, request_id)

        task = asyncio.create_task(refresh())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def release_player(self, player: str) -> bool:
        """Host 清理指定玩家的租约，用于断线、取消和异常收尾。"""

        async with self._mutex:
            now = self._clock()
            self._expire(now)
            if self._holder != player or self._request_id is not None:
                return False
            self._holder = None
            self._expires_at = None
            self._lease_token = None
            self._request_id = None
            return True

    async def status(self) -> LockState:
        async with self._mutex:
            now = self._clock()
            self._expire(now)
            return self._state(now)

    async def clear(self) -> None:
        """无条件清空锁状态（停机时使用）。"""

        async with self._mutex:
            self._holder = None
            self._expires_at = None
            self._lease_token = None
            self._request_id = None


__all__ = [
    "DEFAULT_LEASE_SECONDS",
    "LockAcquireResult",
    "LockState",
    "WORKSPACE_LOCK_TOOL_NAMES",
    "WorkspaceLock",
]
