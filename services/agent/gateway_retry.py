"""OpenAI 兼容网关：调整 SDK 的退避输入，只在下一次发请求时记录重试。"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

import httpx2

from config.logging import get_logger

logger = get_logger(__name__)
_Audit = Callable[[str, Mapping[str, Any]], None]
_audit: ContextVar[_Audit | None] = ContextVar("retry_audit", default=None)
_previous_status: ContextVar[int | None] = ContextVar("retry_status", default=None)


@asynccontextmanager
async def retry_audit(audit: _Audit | None) -> AsyncIterator[None]:
    """缓存客户端跨玩家共享，审计回调只绑定到当前轮。"""
    token = _audit.set(audit)
    try:
        yield
    finally:
        _audit.reset(token)


def install_retry_hooks(client: httpx2.AsyncClient, provider: str) -> None:
    async def before_send(request: httpx2.Request) -> None:
        status = _previous_status.get()
        _previous_status.set(None)
        count = int(request.headers.get("x-stainless-retry-count", "0"))
        audit = _audit.get()
        if not count or audit is None:
            return
        try:
            audit(
                "step.model_retry",
                {
                    "provider": provider,
                    "retry_count": count,
                    "status_code": status,
                    "t0": time.time(),
                },
            )
        except Exception:
            logger.debug("audit_model_retry_failed")

    async def after_response(response: httpx2.Response) -> None:
        status = response.status_code
        _previous_status.set(status)
        if status in (502, 503, 504):
            # 网关可能要求等待 60 秒。移除这两种提示，使用 SDK 自带的短指数退避和抖动。
            response.headers.pop("retry-after", None)
            response.headers.pop("retry-after-ms", None)
        elif status in (400, 401, 403):
            # SDK 优先处理显式重试提示，即使状态码本身不可重试。
            response.headers.pop("x-should-retry", None)

    client.event_hooks["request"].append(before_send)
    client.event_hooks["response"].append(after_response)
