"""Pydantic Logfire 可观测性接入。

只在进程入口调用一次，且必须在 ``setup_logging()`` 之后、创建 HTTP 客户端之前。
没有 ``LOGFIRE_TOKEN`` 时 ``send_to_logfire="if-token-present"`` 不会上传任何数据，
服务仍可正常启动。

默认不采集对话内容、工具参数和 HTTP 正文；需要排查问题时再显式打开
``logfire.capture_content`` / ``logfire.capture_http_bodies``。
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

import logfire

from _version import __version__
from config.settings import Settings, secret_environment

# 原始传输/LLM 日志可能包含完整正文，不能被转发到外部可观测平台。
_RAW_LOGGER_PREFIXES = ("websocket.raw", "llm.raw")

_configured = False


class _RawLoggerFilter(logging.Filter):
    """阻止原始 payload 日志进入 Logfire。"""

    def filter(self, record: logging.LogRecord) -> bool:
        return not record.name.startswith(_RAW_LOGGER_PREFIXES)


def setup_logfire(
    settings: Settings,
    *,
    additional_span_processors: Sequence[Any] | None = None,
) -> bool:
    """配置 Logfire 并注册 instrumentation；重复调用安全。

    Args:
        additional_span_processors: 额外 span 处理器，供本地查看器等工具接入；
            正常服务不需要传入。

    Returns:
        本次是否真正执行了配置。``enabled=False`` 或已经配置过时返回 ``False``。
    """

    global _configured
    if _configured or not settings.logfire.enabled:
        return False

    cfg = settings.logfire
    if cfg.send_to_logfire == "always":
        send_to_logfire: bool | str = True
    elif cfg.send_to_logfire == "never":
        send_to_logfire = False
    else:
        send_to_logfire = "if-token-present"

    logfire.configure(
        token=secret_environment().get("LOGFIRE_TOKEN") or None,
        service_name=cfg.service_name,
        service_version=__version__,
        environment=(
            cfg.environment
            or ("development" if settings.dev_mode else "production")
        ),
        send_to_logfire=send_to_logfire,
        console=None if cfg.console else False,
        additional_span_processors=additional_span_processors,
        advanced=(
            logfire.AdvancedOptions(base_url=cfg.base_url)
            if cfg.base_url
            else None
        ),
    )
    logfire.instrument_pydantic_ai(
        include_content=cfg.capture_content,
        include_binary_content=False,
    )
    logfire.instrument_httpx(
        capture_headers=False,
        capture_request_body=cfg.capture_http_bodies,
        capture_response_body=cfg.capture_http_bodies,
    )

    if cfg.send_logs:
        handler = logfire.LogfireLoggingHandler()
        handler.addFilter(_RawLoggerFilter())
        logging.getLogger().addHandler(handler)

    _configured = True
    return True
