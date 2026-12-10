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
from collections.abc import Callable
from dataclasses import dataclass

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

    @property
    def held(self) -> bool:
        return self.holder is not None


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

    def _state(self, now: float) -> LockState:
        if self._holder is None or self._expires_at is None:
            return LockState(holder=None, expires_in=None)
        return LockState(
            holder=self._holder,
            expires_in=max(0.0, self._expires_at - now),
        )

    async def acquire(self, player: str) -> LockAcquireResult:
        """获取或续期写锁；被其他玩家持有时不等待，直接返回当前持有人。"""

        async with self._mutex:
            now = self._clock()
            self._expire(now)
            if self._holder is None:
                self._holder = player
                self._expires_at = now + self._lease_seconds
                return LockAcquireResult(
                    acquired=True, renewed=False, state=self._state(now)
                )
            if self._holder == player:
                self._expires_at = now + self._lease_seconds
                return LockAcquireResult(
                    acquired=True, renewed=True, state=self._state(now)
                )
            return LockAcquireResult(
                acquired=False, renewed=False, state=self._state(now)
            )

    async def release(self, player: str, *, force: bool = False) -> bool:
        """释放锁；``force`` 允许管理员释放其他玩家的锁。

        断线与玩家离开使用非强制释放，只释放该玩家自己持有的锁。
        """

        async with self._mutex:
            now = self._clock()
            self._expire(now)
            if self._holder is None:
                return False
            if not force and self._holder != player:
                return False
            self._holder = None
            self._expires_at = None
            return True

    async def held_by(self, player: str) -> bool:
        """``player`` 当前是否持有未过期的锁。"""

        async with self._mutex:
            now = self._clock()
            self._expire(now)
            return self._holder == player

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


__all__ = [
    "DEFAULT_LEASE_SECONDS",
    "LockAcquireResult",
    "LockState",
    "WORKSPACE_LOCK_TOOL_NAMES",
    "WorkspaceLock",
]
