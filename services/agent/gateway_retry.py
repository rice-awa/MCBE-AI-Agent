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


class ModelPermissionDenied(Exception):
    code = "MODEL_PERMISSION_DENIED"
    message = "当前已无权使用所选模型，本次请求已停止。请用默认模型重新提问。"


_guard: ContextVar[Callable[[], bool] | None] = ContextVar("model_guard", default=None)


def check_model_access() -> None:
    allowed = _guard.get()
    if allowed is not None and not allowed():
        raise ModelPermissionDenied


@asynccontextmanager
async def model_access(allowed: Callable[[], bool]) -> AsyncIterator[None]:
    """同一实例的客户端跨玩家复用，授权只随当前请求传播。"""
    token = _guard.set(allowed)
    try:
        yield
    finally:
        _guard.reset(token)


def install_access_hook(client: httpx2.AsyncClient) -> None:
    async def before_send(request: httpx2.Request) -> None:
        check_model_access()

    client.event_hooks["request"].append(before_send)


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
