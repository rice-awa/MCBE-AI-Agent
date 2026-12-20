"""工作区快照、编译和取消共用的资源边界。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractContextManager, asynccontextmanager, suppress
from pathlib import Path
from typing import TypeVar

T = TypeVar("T")


async def disk_io(operation: Callable[[], T]) -> T:
    """等待线程退出后再传播取消，避免调用方提前删除临时目录。"""
    worker = asyncio.create_task(asyncio.to_thread(operation))
    cancelled = False
    while not worker.done():
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:
            break
    if cancelled:
        if not worker.cancelled():
            worker.exception()
        raise asyncio.CancelledError
    return worker.result()


@asynccontextmanager
async def async_snapshot(context: AbstractContextManager[Path]) -> AsyncIterator[Path]:
    active = False

    def enter() -> Path:
        nonlocal active
        root = context.__enter__()
        active = True
        return root

    try:
        yield await disk_io(enter)
    finally:
        if active:
            await disk_io(lambda: context.__exit__(None, None, None))


async def compiler_output(
    process: asyncio.subprocess.Process, timeout: float
) -> tuple[bytes, bytes]:
    try:
        return await asyncio.wait_for(process.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError):
        with suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        raise
