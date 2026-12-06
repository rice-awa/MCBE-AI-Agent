"""本地审计 HTTP API + SSE + 单页前端。

仅监听本机，默认端口 8765。API::

    GET  /                         单页前端
    GET  /api/meta                 数据库、facets、统计
    GET  /api/health
    GET  /api/stats
    GET  /api/sessions             按 (player, conversation) 聚合的会话列表
    GET  /api/sessions/{player}/{conversation}
                                   会话概要 + 轮次时间线
    GET  /api/requests             分页 / 筛选（原始按请求视图）
    GET  /api/requests/{id}        请求详情（request + spans + events + tools）
    GET  /api/requests/{id}/spans
    GET  /api/requests/{id}/events
    GET  /api/events               SSE 增量流（支持 Last-Event-ID 续传）

用 stdlib ``ThreadingHTTPServer``，不引入 Web 框架，也不占用产品端口 8080。
数据全部来自 Host 进程写入的真实 Agent trace，不生成任何示例请求。
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from tools.audit.span_mapping import parse_json_value
from tools.audit.store import AuditStore

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_INDEX_FILE = _STATIC_DIR / "index.html"
_SSE_POLL_SECONDS = 0.35
_SSE_HEARTBEAT_SECONDS = 10.0


def _json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")


def _optional_float(value: str | None) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _optional_int(value: str | int | None, default: int) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _tool_status(span_status: Any, result: Any) -> Any:
    """结构化失败优先于 span 状态。

    Agent 工具刻意不抛异常：世界能力失败时返回 ``ok: false`` / 非 ``ok`` 的
    ``status``，因此 pydantic-ai 的 execute_tool span 仍是 ``OK``。审计要按
    工具实际返回的结果展示成败，而不是按是否抛异常。
    """

    if isinstance(result, dict):
        if result.get("ok") is False:
            return "ERROR"
        status = result.get("status")
        if isinstance(status, str) and status and status != "ok":
            return "ERROR"
    return span_status


def _tool_view(span: dict[str, Any]) -> dict[str, Any]:
    attributes = span.get("attributes") or {}
    start = int(span.get("start_ns") or 0)
    end = int(span.get("end_ns") or start)
    result = parse_json_value(attributes.get("gen_ai.tool.call.result"))
    return {
        "span_id": span.get("span_id"),
        "name": attributes.get("gen_ai.tool.name")
        or str(span.get("name", "")).removeprefix("execute_tool "),
        "call_id": attributes.get("gen_ai.tool.call.id"),
        "status": _tool_status(span.get("status"), result),
        "duration_ms": max(0.0, (end - start) / 1_000_000),
        "arguments": parse_json_value(attributes.get("gen_ai.tool.call.arguments")),
        "result": result,
    }


def _chat_view(span: dict[str, Any]) -> dict[str, Any]:
    attributes = span.get("attributes") or {}
    start = int(span.get("start_ns") or 0)
    end = int(span.get("end_ns") or start)
    return {
        "span_id": span.get("span_id"),
        "model": attributes.get("gen_ai.request.model")
        or attributes.get("gen_ai.response.model"),
        "provider": attributes.get("gen_ai.provider.name")
        or attributes.get("gen_ai.system"),
        "input_tokens": _optional_int(attributes.get("gen_ai.usage.input_tokens"), 0),
        "output_tokens": _optional_int(attributes.get("gen_ai.usage.output_tokens"), 0),
        "duration_ms": max(0.0, (end - start) / 1_000_000),
        "status": span.get("status"),
    }


def build_detail(store: AuditStore, request_id: str) -> dict[str, Any] | None:
    request = store.get_request(request_id)
    if request is None:
        return None
    spans = store.get_spans(str(request.get("trace_id") or ""))
    events = store.get_events(request_id)
    tools = [_tool_view(span) for span in spans if span.get("operation") == "execute_tool"]
    chats = [_chat_view(span) for span in spans if span.get("operation") == "chat"]
    messages = request.get("input_messages_json") or []
    if not isinstance(messages, list):
        messages = []
    return {
        "request": request,
        "spans": spans,
        "events": events,
        "messages": messages,
        "tools": tools,
        "chats": chats,
    }


def iter_event_payloads(
    store: AuditStore,
    last_seq: int,
    *,
    poll_interval: float = _SSE_POLL_SECONDS,
    max_events: int | None = None,
    stop: Callable[[], bool] | None = None,
) -> Any:
    """生成 SSE ``data:`` 负载；抽出来便于测试断线续传。"""

    emitted = 0
    while True:
        for event in store.events_after(last_seq):
            last_seq = event["seq"]
            request = store.get_request(event["request_id"])
            yield {
                "seq": event["seq"],
                "event": event["type"],
                "request": request,
            }
            emitted += 1
            if max_events is not None and emitted >= max_events:
                return
        if stop is not None and stop():
            return
        time.sleep(max(0.01, poll_interval))


def _handler_factory(store: AuditStore) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        # -- 编码 ---------------------------------------------------------
        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, payload: Any, status: int = 200) -> None:
            self._send(
                status,
                _json_bytes(payload),
                "application/json; charset=utf-8",
            )

        def _error(self, status: int, message: str) -> None:
            self._json({"error": message}, status=status)

        def _chunk(self, text: str) -> None:
            data = text.encode("utf-8")
            self.wfile.write(f"{len(data):X}\r\n".encode("ascii") + data + b"\r\n")
            self.wfile.flush()

        # -- 路由 ---------------------------------------------------------
        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            query = parse_qs(parsed.query)
            # 会话详情的 player / conversation 可能含中文或 ``/``：按原始
            # path 分段后逐段解码，避免先 unquote 再把 conversation 拆开。
            raw_segments = [segment for segment in parsed.path.split("/") if segment]
            decoded_segments = [unquote(segment) for segment in raw_segments]
            try:
                if path in ("/", "/index.html"):
                    self._send(200, _index_html().encode("utf-8"), "text/html; charset=utf-8")
                    return
                if path == "/api/health":
                    self._json({"ok": True, "time": time.time()})
                    return
                if path == "/api/meta":
                    self._json(
                        {
                            "db": str(store.path),
                            "facets": store.facets(),
                            "stats": store.stats(),
                        }
                    )
                    return
                if path == "/api/stats":
                    self._json(store.stats())
                    return
                if path in ("/api/sessions", "/api/sessions/"):
                    self._json(
                        store.list_sessions(
                            limit=_optional_int(_first(query, "limit"), 50),
                            offset=_optional_int(_first(query, "offset"), 0),
                            player=_first(query, "player"),
                        )
                    )
                    return
                if decoded_segments[:2] == ["api", "sessions"]:
                    if len(decoded_segments) < 4:
                        self._error(404, "session not found")
                        return
                    player = decoded_segments[2]
                    conversation = unquote("/".join(raw_segments[3:]))
                    session = store.get_session(player, conversation)
                    if session is None:
                        self._error(404, "session not found")
                        return
                    self._json(
                        {
                            "session": session,
                            "turns": store.get_session_turns(player, conversation),
                        }
                    )
                    return
                if path == "/api/requests":
                    self._json(
                        store.list_requests(
                            limit=_optional_int(_first(query, "limit"), 50),
                            offset=_optional_int(_first(query, "offset"), 0),
                            player=_first(query, "player"),
                            status=_first(query, "status"),
                            provider=_first(query, "provider"),
                            query=_first(query, "q"),
                            min_duration_ms=_optional_float(_first(query, "min_duration_ms")),
                            max_duration_ms=_optional_float(_first(query, "max_duration_ms")),
                            since=_optional_float(_first(query, "since")),
                            until=_optional_float(_first(query, "until")),
                        )
                    )
                    return
                if path == "/api/events":
                    last = _optional_int(
                        _first(query, "last_seq"), store.latest_seq()
                    )
                    header_last = self.headers.get("Last-Event-ID")
                    if header_last:
                        last = _optional_int(header_last, last)
                    self._stream_sse(last)
                    return
                if path.startswith("/api/requests/"):
                    segments = [item for item in path.split("/") if item]
                    if len(segments) < 3:
                        self._error(404, "request not found")
                        return
                    request_id = segments[2]
                    if len(segments) == 3:
                        detail = build_detail(store, request_id)
                        if detail is None:
                            self._error(404, "request not found")
                        else:
                            self._json(detail)
                        return
                    if len(segments) == 4 and segments[3] == "spans":
                        request = store.get_request(request_id)
                        if request is None:
                            self._error(404, "request not found")
                        else:
                            self._json(
                                {"spans": store.get_spans(str(request.get("trace_id") or ""))}
                            )
                        return
                    if len(segments) == 4 and segments[3] == "events":
                        if store.get_request(request_id) is None:
                            self._error(404, "request not found")
                        else:
                            self._json({"events": store.get_events(request_id)})
                        return
                if path.startswith("/api/traces/"):
                    trace_id = path.split("/api/traces/", 1)[1]
                    request = store.get_request_by_trace(trace_id)
                    self._json(
                        {
                            "request": request,
                            "spans": store.get_spans(trace_id),
                        }
                    )
                    return
                self._error(404, "not found")
            except (BrokenPipeError, ConnectionResetError):
                return
            except Exception as exc:  # noqa: BLE001 - API 不因单次查询崩溃
                self._error(500, f"{type(exc).__name__}: {exc}")

        # -- SSE ----------------------------------------------------------
        def _stream_sse(self, last_seq: int) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self._chunk("retry: 1000\n\n")
            last_ping = time.time()
            try:
                while True:
                    for event in store.events_after(last_seq):
                        last_seq = event["seq"]
                        payload = {
                            "seq": event["seq"],
                            "event": event["type"],
                            "request": store.get_request(event["request_id"]),
                        }
                        self._chunk(
                            f"id: {event['seq']}\n"
                            f"data: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
                        )
                    now = time.time()
                    if now - last_ping >= _SSE_HEARTBEAT_SECONDS:
                        self._chunk(": ping\n\n")
                        last_ping = now
                    time.sleep(_SSE_POLL_SECONDS)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

    return Handler


def _first(query: dict[str, list[str]], key: str) -> str | None:
    values = query.get(key)
    if not values:
        return None
    value = values[0].strip()
    return value or None


def _index_html() -> str:
    try:
        return _INDEX_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return (
            "<!doctype html><meta charset='utf-8'>"
            "<title>Audit</title><p>static/index.html 缺失。</p>"
        )


def create_server(
    store: AuditStore,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> ThreadingHTTPServer:
    handler = _handler_factory(store)
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


__all__ = ["build_detail", "create_server", "iter_event_payloads"]
