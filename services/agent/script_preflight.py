"""按需启动本地 TypeScript 进程。运行期不联网、不读玩家配置、不执行脚本。"""

from __future__ import annotations

import asyncio
import atexit
import json
import os
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from uuid import uuid4

from services.agent.export.compiler import SCRIPT_SUFFIXES
from services.agent.preflight.prepare import NODE, RECOVERY, ROOT
from services.agent.workspace_io import disk_io

_NODE = ROOT / "node_modules" / NODE
_LIMIT = 8 * 1024 * 1024
_TIMEOUT = 15.0


def checker_status() -> dict[str, Any]:
    ready = _NODE.is_file() and (_NODE.parent / '.verified').is_file()
    return {'typecheck_prepared': ready, 'typecheck_recovery': None if ready else RECOVERY}


def _failure(reason: str, message: str, *, unavailable: bool = True) -> dict[str, Any]:
    return {
        'ok': False, 'status': 'unavailable' if unavailable else 'rejected',
        'typecheck_status': 'unavailable' if unavailable else 'failed', 'reason': reason,
        'execution_phase': 'not_started', 'side_effects': 'none', 'message': message,
        'diagnostics': [],
    }


class _Checker:
    """同一 Host 串行复用声明；超时或取消时仅销毁当前子进程。"""

    def __init__(self) -> None:
        self.process: asyncio.subprocess.Process | None = None
        self.stamp: int | None = None
        self.lock = asyncio.Lock()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.pending = 0

    def close(self) -> None:
        process, self.process = self.process, None
        if process and process.returncode is None:
            process.kill()

    async def close_async(self) -> None:
        process, self.process = self.process, None
        if process and process.returncode is None:
            process.kill()
            await process.wait()

    async def request(self, data: dict[str, Any]) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        if self.loop is not loop:
            # Pytest/CLI consumers may call us from successive asyncio.run loops.
            # Process streams and Lock are loop-bound, so kill the old child and
            # replace both before this loop can reuse the singleton.
            self.close()
            self.lock = asyncio.Lock()
            self.loop = loop
            self.pending = 0
        if self.pending >= 8:
            return _failure('TYPECHECK_BUSY', '预检队列已满，请稍后重试。')
        started = time.monotonic()
        self.pending += 1
        try:
            async with self.lock:
                try:
                    async with asyncio.timeout(_TIMEOUT):
                        return await self._request(data, started)
                except asyncio.CancelledError:
                    await self.close_async()
                    raise
                except TimeoutError:
                    await self.close_async()
                    return _failure('TYPECHECK_TIMEOUT', '类型检查超时，请缩小入口依赖后重试。')
                except (OSError, ValueError, KeyError):
                    await self.close_async()
                    return _failure('TYPECHECK_UNAVAILABLE', RECOVERY)
        finally:
            self.pending -= 1

    async def _request(self, data: dict[str, Any], started: float) -> dict[str, Any]:
        request_id = uuid4().hex
        payload = json.dumps({**data, 'id': request_id}, ensure_ascii=False).encode() + b'\n'
        if len(payload) > _LIMIT:
            return _failure('TYPECHECK_INPUT_LIMIT', '检查输入超过 8 MiB。', unavailable=False)
        marker = _NODE.parent / '.verified'
        stamp = marker.stat().st_mtime_ns
        if self.process and (self.process.returncode is not None or self.stamp != stamp):
            self.close()
        cold = self.process is None
        if not self.process:
            self.stamp = stamp
            self.process = await asyncio.create_subprocess_exec(
                str(_NODE), '--max-old-space-size=384', 'checker.cjs', cwd=ROOT,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env={k: v for k, v in os.environ.items() if k in ('SystemRoot', 'SYSTEMROOT')},
                limit=64 * 1024,
            )
        assert self.process.stdin and self.process.stdout
        self.process.stdin.write(payload)
        await self.process.stdin.drain()
        response = json.loads(await self.process.stdout.readline())
        if not isinstance(response, dict) or response.pop('id') != request_id:
            raise ValueError('mismatched response')
        if reason := response.get('reason'):
            response = {**_failure(reason, '请按诊断修正脚本，未下发执行。', unavailable=False), **response}
        else:
            response['typecheck_status'] = 'passed'
        response['typecheck_ms'] = round((time.monotonic() - started) * 1000)
        response['typecheck_cold'] = cold
        return response


_checker = _Checker()
atexit.register(_checker.close)


async def check_js(
    code: str, *, mode: str = 'function', signal: str | None = None,
    grants: Iterable[str] | None = None,
) -> dict[str, Any]:
    result = await _checker.request({
        'kind': 'js', 'code': code, 'mode': mode, 'signal': signal, 'grants': list(grants or ()),
    })
    result.pop('imports', None)
    result.pop('sources', None)
    return result


def _source_files(snapshot: Path) -> dict[str, str] | None:
    files = {}
    size = 0
    for path in snapshot.rglob('*'):
        if path.suffix not in SCRIPT_SUFFIXES or not path.is_file():
            continue
        size += path.stat().st_size
        if size > _LIMIT:
            return None
        files[path.relative_to(snapshot).as_posix()] = path.read_text(encoding='utf-8')
    return files


async def check_workspace(snapshot: Path, entry: str) -> dict[str, Any]:
    files = await disk_io(lambda: _source_files(snapshot))
    if files is None:
        return _failure('TYPECHECK_INPUT_LIMIT', '检查输入超过 8 MiB。', unavailable=False)
    return await _checker.request({'kind': 'workspace', 'files': files, 'entry': entry})
