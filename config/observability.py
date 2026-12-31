"""Pydantic Logfire 可观测性接入。

只在进程入口调用一次，且必须在 ``setup_logging()`` 之后、创建 HTTP 客户端之前。
没有 ``LOGFIRE_TOKEN`` 时 ``send_to_logfire="if-token-present"`` 不会上传任何数据，
服务仍可正常启动。

默认开启本地审计（``logfire.audit_db``，默认 ``data/audit.sqlite3``）：真实 Agent
运行产生的 span 会追加写入 SQLite，``tools/audit_viewer.py`` 可以实时读取。
把 ``audit_db`` 设为 ``null`` 或环境变量 ``MCBE_AUDIT_DB`` 指向空路径可关闭。

默认不采集对话内容、工具参数和 HTTP 正文；本地审计需要正文，因此只在审计开启时
强制 ``capture_content=True``。需要纯本地时把 ``logfire.send_to_logfire`` 设为
``"never"`` 或移除 ``LOGFIRE_TOKEN``。
"""

from __future__ import annotations

import functools
import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal

import logfire

from _version import __version__
from config.settings import Settings, secret_environment
from tools.audit.store import MAX_EVENT_PAYLOAD_CHARS, MAX_TEXT_CHARS, truncate

#: 步骤级事件里 ``result`` / ``args`` / ``delta`` 的字段级上限。
#:
#: ``store.record_event`` 对**整个** payload 做 ``truncate(safe_json(payload),
#: MAX_EVENT_PAYLOAD_CHARS)``；一旦超限，尾部会多出 ``…[truncated]`` 让外层 JSON
#: 非法，``events_after`` 的 ``parse_json`` 失败后返回 ``{}``，前端就整条丢失。
#: 所以 step 事件必须自己按字段限长，保证外层 JSON 永远合法。
STEP_RESULT_LIMIT = 8_000
STEP_ARGS_LIMIT = 4_000
STEP_TEXT_LIMIT = 8_000

# 原始传输/LLM 日志可能包含完整正文，不能被转发到外部可观测平台。
_RAW_LOGGER_PREFIXES = ("websocket.raw", "llm.raw")

_configured = False
_audit_store: Any | None = None


class _RawLoggerFilter(logging.Filter):
    """阻止原始 payload 日志进入 Logfire。"""

    def filter(self, record: logging.LogRecord) -> bool:
        return not record.name.startswith(_RAW_LOGGER_PREFIXES)


def local_audit_enabled() -> bool:
    """审计库已就绪；不依赖本轮是否需要上报流式步骤。"""

    return _audit_store is not None


def resolve_audit_db(settings: Settings) -> str | None:
    """``MCBE_AUDIT_DB``（``.env`` 或进程环境）优先于 ``config.json``。

    变量存在但值为空白时明确关闭本地审计；未设置时才回落到配置。
    """

    env = secret_environment()
    if "MCBE_AUDIT_DB" in env:
        return env["MCBE_AUDIT_DB"].strip() or None
    return settings.logfire.audit_db


def setup_logfire(
    settings: Settings,
    *,
    additional_span_processors: Sequence[Any] | None = None,
) -> bool:
    """配置 Logfire / 本地审计并注册 instrumentation；重复调用安全。

    Args:
        additional_span_processors: 额外 span 处理器，供本地查看器等工具接入；
            正常服务不需要传入。

    Returns:
        本次是否真正执行了配置。``enabled=False`` 且未开启本地审计，或已经
        配置过时返回 ``False``。
    """

    global _configured, _audit_store
    if _configured:
        return False

    cfg = settings.logfire
    audit_db = resolve_audit_db(settings)
    if not cfg.enabled and not audit_db:
        return False

    processors = list(additional_span_processors or [])
    capture_content = cfg.capture_content
    if audit_db:
        try:
            from tools.audit.exporter import build_audit_processor
            from tools.audit.store import AuditStore

            store = AuditStore(audit_db)
            processors.append(build_audit_processor(audit_db, store=store))
            _audit_store = store
            capture_content = True
        except Exception:  # noqa: BLE001 - 审计初始化失败不应阻止服务启动
            logging.getLogger(__name__).warning(
                "audit_store_init_failed db=%s", audit_db, exc_info=True
            )

    if not cfg.enabled:
        send_to_logfire: bool | Literal["if-token-present"] = False
    elif cfg.send_to_logfire == "always":
        send_to_logfire = True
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
        additional_span_processors=processors or None,
        advanced=(
            logfire.AdvancedOptions(base_url=cfg.base_url)
            if cfg.base_url
            else None
        ),
    )
    logfire.instrument_pydantic_ai(
        include_content=capture_content,
        include_binary_content=False,
    )
    logfire.instrument_httpx(
        capture_headers=False,
        capture_request_body=cfg.capture_http_bodies,
        capture_response_body=cfg.capture_http_bodies,
    )

    if cfg.send_logs and cfg.enabled:
        handler = logfire.LogfireLoggingHandler()
        handler.addFilter(_RawLoggerFilter())
        logging.getLogger().addHandler(handler)

    _configured = True
    return True


def record_request_start(
    *,
    request_id: str,
    player: str = "",
    conversation: str = "",
    provider: str = "",
    model: str = "",
    prompt: str = "",
) -> None:
    """在 Host 受理请求时立即写入 ``running`` 行，让查看器实时看到新请求。

    只在本地审计开启时生效；任何失败都静默降级，不影响聊天。
    """

    store = _audit_store
    if store is None or not request_id:
        return
    try:
        store.upsert_request(
            request_id,
            {
                "status": "running",
                "started_at": time.time(),
                "player": player or None,
                "conversation": conversation or None,
                "provider": provider or None,
                "model": model or None,
                "input_preview": truncate(prompt, 1_000),
            },
        )
        store.record_event(
            request_id,
            "request.started",
            {"player": player, "conversation": conversation},
        )
    except Exception:  # noqa: BLE001 - 审计失败不得影响业务
        logging.getLogger(__name__).debug(
            "audit_record_start_failed request_id=%s", request_id, exc_info=True
        )


def record_request_finished(
    *,
    request_id: str,
    success: bool,
    text: str = "",
    usage: dict[str, int] | None = None,
    code: str | None = None,
    message: str | None = None,
) -> None:
    """写入运行终态；span 导出较慢时也能保证请求不会停在 ``running``。"""

    store = _audit_store
    if store is None or not request_id:
        return
    try:
        now = time.time()
        existing = store.get_request(request_id) or {}
        started_at = existing.get("started_at")
        fields: dict[str, Any] = {
            "status": "ok" if success else "error",
            "ended_at": now,
        }
        if started_at:
            fields["duration_ms"] = max(0.0, (now - float(started_at)) * 1_000)
        if success:
            if text:
                fields["output_text"] = truncate(text, MAX_TEXT_CHARS)
            if usage:
                fields["input_tokens"] = int(usage.get("i", 0))
                fields["output_tokens"] = int(usage.get("o", 0))
        else:
            # 失败轮次不写会话历史，但已流出的部分输出仍要在审计里可见。
            if text:
                fields["output_text"] = truncate(text, MAX_TEXT_CHARS)
            fields["error_code"] = code or "LLM_ERROR"
            fields["error_message"] = message or "运行失败"
        store.upsert_request(request_id, fields)
        store.record_event(
            request_id,
            "request.finished" if success else "request.failed",
            {"code": code, "message": message},
        )
    except Exception:  # noqa: BLE001 - 审计失败不得影响业务
        logging.getLogger(__name__).debug(
            "audit_record_finish_failed request_id=%s", request_id, exc_info=True
        )


def _limited_field(value: Any, limit: int) -> Any:
    """把可能很大的结构压成 ``{"__truncated__", "size", "preview"}``。"""

    if value is None:
        return None
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(value)
    if len(text) <= limit:
        return value
    return {"__truncated__": True, "size": len(text), "preview": text[:limit]}


def _step_payload(request_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """字段级限长后的 step 事件 payload（外层 JSON 一定合法）。"""

    body = dict(payload)
    if "args" in body:
        body["args"] = _limited_field(body["args"], STEP_ARGS_LIMIT)
    if "result" in body:
        body["result"] = _limited_field(body["result"], STEP_RESULT_LIMIT)
    for field in ("delta", "text"):
        text = body.get(field)
        if isinstance(text, str) and len(text) > STEP_TEXT_LIMIT:
            body[field] = text[:STEP_TEXT_LIMIT]
    body["request_id"] = request_id
    try:
        size = len(json.dumps(body, ensure_ascii=False, default=str))
    except (TypeError, ValueError):
        size = MAX_EVENT_PAYLOAD_CHARS + 1
    if size > MAX_EVENT_PAYLOAD_CHARS:
        # 兜底：字段级限长后仍然超限（理论上不会发生），丢掉大字段保结构。
        for key in ("args", "result", "delta", "text"):
            body.pop(key, None)
    return body


def record_step_event(
    request_id: str, event_type: str, payload: Mapping[str, Any]
) -> None:
    """写入一条步骤级事件（``step.tool_started`` / ``step.text`` / …）。

    同步、不抛异常；审计关闭时是 no-op。事件写进既有 ``events`` 表，SSE 直接转发。
    """

    store = _audit_store
    if store is None or not request_id:
        return
    try:
        store.record_event(request_id, event_type, _step_payload(request_id, payload))
    except Exception:  # noqa: BLE001 - 审计失败不得影响业务
        logging.getLogger(__name__).debug(
            "audit_record_step_failed request_id=%s type=%s",
            request_id,
            event_type,
            exc_info=True,
        )


def step_event_recorder(
    request_id: str,
) -> Callable[[str, Mapping[str, Any]], None] | None:
    """绑定 ``request_id`` 的步骤级回调；审计关闭时返回 ``None``。

    ``AgentApplication`` 把它传给 ``run_agent(audit=...)``；``None`` 时 Agent 事件
    循环直接跳过，产品路径不受影响。
    """

    if _audit_store is None or not request_id:
        return None
    return functools.partial(record_step_event, request_id)


def shutdown_logfire() -> None:
    """刷新未导出的 span 并关闭 tracer provider；进程退出前调用一次。"""

    global _configured, _audit_store
    if not _configured:
        return
    try:
        logfire.shutdown(flush=True)
    except Exception:  # noqa: BLE001 - 退出阶段不再抛错
        logging.getLogger(__name__).debug("logfire_shutdown_failed", exc_info=True)
    finally:
        _configured = False
        _audit_store = None
