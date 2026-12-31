"""本地审计 HTTP API + SSE + 单页前端。

仅监听本机，默认端口 8765。API::

    GET  /                         单页前端
    GET  /api/meta                 数据库、facets、统计
    GET  /api/health
    GET  /api/stats
    GET  /api/usage                按时间、玩家、模型筛选的 Token 趋势与排名
    GET  /api/sessions             按 (player, conversation) 聚合的会话列表
    GET  /api/sessions/{player}/{conversation}
                                   会话概要 + 轮次时间线
    GET  /api/requests             分页 / 筛选（原始按请求视图）
    GET  /api/requests/{id}        请求详情（request + spans + events + tools）
    GET  /api/requests/{id}/trajectory
                                   有序轨迹步骤（Step[]，见 tools/audit/trajectory.py）
    GET  /api/requests/{id}/spans
    GET  /api/requests/{id}/events
    GET  /api/events               SSE 增量流（支持 Last-Event-ID 续传）

用 stdlib ``ThreadingHTTPServer``，不引入 Web 框架，也不占用产品端口 8080。
数据全部来自 Host 进程写入的真实 Agent trace，不生成任何示例请求。
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from tools.audit.context_semantics import TurnEvidence
from tools.audit.model_context import input_projection, model_context
from tools.audit.span_mapping import parse_json_value, span_delta
from tools.audit.store import AuditStore
from tools.audit.trajectory import (
    build_trajectory_response,
    chat_groups,
    chat_usage,
    model_payload,
    new_message_index,
    parse_messages,
    tool_channel,
    tool_status,
)
from tools.audit.usage import COST_KEY

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_INDEX_FILE = _STATIC_DIR / "index.html"
_SSE_POLL_SECONDS = 0.15
_SSE_HEARTBEAT_SECONDS = 10.0

#: 精简请求行的字段集合（``tools/audit/web/src/types.ts`` 的 ``RequestRecord``）。
#: 单帧 / 单页可达数百 KB 的大字段（消息、属性、系统提示词）只留在
#: ``/api/requests/{id}`` 详情里。
_SLIM_REQUEST_FIELDS = (
    "id",
    "trace_id",
    "player",
    "conversation",
    "provider",
    "model",
    "status",
    "started_at",
    "ended_at",
    "duration_ms",
    "input_tokens",
    "output_tokens",
    "error_code",
    "error_message",
    "input_preview",
    "output_text",
    "tool_call_count",
    "span_count",
    "updated_seq",
)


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
    """结构化失败优先于 span 状态（实现见 ``tools/audit/trajectory.py``）。"""

    return tool_status(span_status, result)


def _tool_view(span: dict[str, Any]) -> dict[str, Any]:
    attributes = span.get("attributes") or {}
    start = int(span.get("start_ns") or 0)
    end = int(span.get("end_ns") or start)
    result = parse_json_value(attributes.get("gen_ai.tool.call.result"))
    arguments = parse_json_value(attributes.get("gen_ai.tool.call.arguments"))
    name = attributes.get("gen_ai.tool.name") or str(
        span.get("name", "")
    ).removeprefix("execute_tool ")
    return {
        "span_id": span.get("span_id"),
        "name": name,
        "call_id": attributes.get("gen_ai.tool.call.id"),
        "channel": tool_channel(name, arguments, result),
        "status": _tool_status(span.get("status"), result),
        "duration_ms": max(0.0, (end - start) / 1_000_000),
        "arguments": arguments,
        "result": result,
    }


def _finish_reasons(attributes: dict[str, Any]) -> list[str] | None:
    reasons = attributes.get("gen_ai.response.finish_reasons")
    if isinstance(reasons, str):
        return [reasons] if reasons else None
    if isinstance(reasons, (list, tuple)):
        items = [str(item) for item in reasons if item]
        return items or None
    return None


def _chat_view(span: dict[str, Any]) -> dict[str, Any]:
    attributes = span.get("attributes") or {}
    usage = chat_usage(attributes) or {}
    start = int(span.get("start_ns") or 0)
    end = int(span.get("end_ns") or start)
    ttft = _optional_float_value(
        attributes.get("gen_ai.client.operation.time_to_first_chunk")
    )
    return {
        "span_id": span.get("span_id"),
        "model": attributes.get("gen_ai.request.model")
        or attributes.get("gen_ai.response.model"),
        "provider": attributes.get("gen_ai.provider.name")
        or attributes.get("gen_ai.system"),
        "input_tokens": usage.get("in", 0),
        "output_tokens": usage.get("out", 0),
        "reasoning_tokens": usage.get("reasoning"),
        "cache_read_tokens": usage.get("cache_read_tokens"),
        "cache_write_tokens": usage.get("cache_write_tokens"),
        "ttft_ms": None if ttft is None else ttft * 1_000,
        "cost": _optional_float_value(attributes.get(COST_KEY)),
        "finish_reasons": _finish_reasons(attributes),
        "response_id": attributes.get("gen_ai.response.id"),
        "duration_ms": max(0.0, (end - start) / 1_000_000),
        "status": span.get("status"),
    }


def _optional_float_value(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def slim_request(request: dict[str, Any] | None) -> dict[str, Any] | None:
    """请求行的精简投影；``None`` 原样返回。"""

    if request is None:
        return None
    return {key: request.get(key) for key in _SLIM_REQUEST_FIELDS}


def _span_delta(store: AuditStore, payload: dict[str, Any]) -> dict[str, Any] | None:
    """SSE 的 span 增量；旧事件的 payload 不完整时回查 spans 表。"""

    span_id = payload.get("span_id")
    if not span_id:
        return None
    if "name" not in payload:
        span = store.get_span(str(payload.get("trace_id") or ""), str(span_id))
        if span is not None:
            merged = dict(payload)
            merged.update(span_delta(span))
            # 旧事件（span 增量还是 7 个键的年代）没有 scope / call_id，回查 spans 表补上，
            # 否则重连重放旧帧时 SpanDelta 的形状和新帧不一致。
            merged.setdefault("scope", span.get("scope"))
            attributes = span.get("attributes") or {}
            if isinstance(attributes, str):
                attributes = parse_json_value(attributes) or {}
            merged.setdefault(
                "call_id",
                attributes.get("gen_ai.tool.call.id")
                if isinstance(attributes, dict)
                else None,
            )
            payload = merged
    return {
        "span_id": payload.get("span_id"),
        "parent_id": payload.get("parent_id"),
        "name": payload.get("name"),
        "operation": payload.get("operation"),
        "status": payload.get("status"),
        "start_ns": payload.get("start_ns"),
        "end_ns": payload.get("end_ns"),
        # 契约外补充（types.ts 的 SpanDelta 未列）：前端需要 scope 区分 httpx
        # 子调用行、call_id 把 span 增量并回 step.tool_started 产生的运行中行。
        "scope": payload.get("scope"),
        "call_id": payload.get("call_id"),
    }


def event_frame(store: AuditStore, event: dict[str, Any]) -> dict[str, Any]:
    """一条 events 行 → 一帧 SSE 负载。

    帧固定为 ``{seq, event, created_at, request, span, step, delta}``；
    ``request.*`` 带精简请求行（``request.updated`` 另带 span 增量），
    ``step.*`` 不带请求行（文本增量按 ~150ms 一条，不能每次都查请求表）。
    """

    event_type = str(event.get("type") or "")
    payload = event.get("payload") or {}
    if not isinstance(payload, dict):
        payload = {}
    frame: dict[str, Any] = {
        "seq": event["seq"],
        "event": event_type,
        "created_at": event.get("created_at"),
        "request": None,
        "span": None,
        "step": None,
        "delta": None,
    }
    if event_type in ("script.runtime_error", "step.script_feedback", "step.reminder", "step.error_feedback"):
        # 全局 SSE 只通知轨迹失效，提醒预览和脚本详情留在对应请求。
        frame["step"] = {"request_id": event["request_id"]}
        origin = payload.get("origin_request_id")
        if event_type == "step.script_feedback" and isinstance(origin, str) and origin:
            frame["step"]["origin_request_id"] = origin
        return frame
    if event_type.startswith("step."):
        if event_type == "step.text":
            frame["delta"] = {
                "request_id": event["request_id"],
                "kind": payload.get("kind") or "text",
                "index": _optional_int(payload.get("index"), 0) or 0,
                "delta": payload.get("delta") or "",
                "seq": event["seq"],
            }
        else:
            step = dict(payload)
            step.setdefault("request_id", event["request_id"])
            frame["step"] = step
        return frame
    frame["request"] = slim_request(store.get_request(event["request_id"]))
    if event_type == "request.updated":
        frame["span"] = _span_delta(store, payload)
    return frame


def request_spans(store: AuditStore, request: dict[str, Any]) -> list[dict[str, Any]]:
    trace_id = request.get("trace_id")
    if not trace_id:
        return []
    return [span for span in store.get_spans(trace_id)
            if span.get("request_id") in (None, request["id"])]


def build_context(
    store: AuditStore, request_id: str, span_id: str, *, inspector: bool = False,
) -> dict[str, Any] | None:
    request = store.get_request(request_id)
    if not request:
        return None
    spans = request_spans(store, request)
    events = store.get_events(request_id)
    chats, auxiliary = chat_groups(spans, events)
    proof = TurnEvidence(
        parse_messages(request.get("input_messages_json")) or [], new_message_index(spans), events,
        preview=request.get("input_preview"), failed=request.get("status") == "error",
    )
    for span in auxiliary:
        if span["span_id"] == span_id:
            if inspector:
                return model_payload(span["attributes"], request.get("input_preview"))
            return model_context([span], span_id, TurnEvidence(auxiliary=True))
    if inspector:
        for span in chats:
            if span["span_id"] == span_id:
                return model_payload(
                    span["attributes"], request.get("input_preview"), input_projection(span, proof),
                )
        return None
    return model_context(chats, span_id, proof)


def build_trajectory(store: AuditStore, request_id: str) -> dict[str, Any] | None:
    request = store.get_request(request_id)
    if request is None:
        return None
    spans = request_spans(store, request)
    events = store.trajectory_events(request_id)
    payload = build_trajectory_response(
        request, spans, request.get("input_messages_json"), events
    )
    # 概览条的 actual 投影要用服务端时间画运行中步骤的右边界；浏览器的
    # Date.now() 与服务端 t0 / t1 不可比。
    payload["server_time"] = time.time()
    return payload


def build_detail(store: AuditStore, request_id: str) -> dict[str, Any] | None:
    request = store.get_request(request_id)
    if request is None:
        return None
    spans = request_spans(store, request)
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
            yield event_frame(store, event)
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
                if path == "/api/usage":
                    try:
                        usage = store.usage(
                            start=_usage_time(query, "start"),
                            end=_usage_time(query, "end"),
                            bucket=_first(query, "bucket") or "day",
                            offset_minutes=int(_first(query, "offset_minutes") or "0"),
                            player=_first(query, "player"),
                            model=_first(query, "model"),
                        )
                    except ValueError as exc:
                        self._error(400, str(exc))
                    else:
                        self._json(usage)
                    return
                if path in ("/api/sessions", "/api/sessions/"):
                    self._json(
                        store.list_sessions(
                            limit=_optional_int(_first(query, "limit"), 50),
                            offset=_optional_int(_first(query, "offset"), 0),
                            player=_first(query, "player"),
                            query=_first(query, "q"),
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
                            # 与 trajectory 一致：服务端时间，概览条据此画右边界。
                            "server_time": time.time(),
                        }
                    )
                    return
                if path == "/api/requests":
                    listing = store.list_requests(
                        limit=_optional_int(_first(query, "limit"), 50),
                        offset=_optional_int(_first(query, "offset"), 0),
                        player=_first(query, "player"),
                        conversation=_first(query, "conversation"),
                        status=_first(query, "status"),
                        provider=_first(query, "provider"),
                        query=_first(query, "q"),
                        min_duration_ms=_optional_float(_first(query, "min_duration_ms")),
                        max_duration_ms=_optional_float(_first(query, "max_duration_ms")),
                        since=_optional_float(_first(query, "since")),
                        until=_optional_float(_first(query, "until")),
                    )
                    # 列表用精简行：与 types.ts 的 RequestRecord 一致，避免
                    # 50 行 × 72k 字符的 messages / attributes 撑爆响应。
                    listing["items"] = [
                        slim_request(item) for item in listing["items"]
                    ]
                    self._json(listing)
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
                    if len(segments) == 5 and segments[3] == "context":
                        context = build_context(
                            store, request_id, segments[4], inspector=_first(query, "format") == "inspector",
                        )
                        if context is None:
                            self._error(404, "model request not found")
                        else:
                            self._json(context)
                        return
                    if len(segments) == 4 and segments[3] == "trajectory":
                        trajectory = build_trajectory(store, request_id)
                        if trajectory is None:
                            self._error(404, "request not found")
                        else:
                            if _first(query, "format") == "ledger":
                                for step in trajectory["steps"]:
                                    if step["kind"] == "model":
                                        for field in (
                                            "input_messages", "tools", "system_instructions",
                                            "request_params", "injections", "instruction_meta", "semantics",
                                        ):
                                            step.pop(field, None)
                            self._json(trajectory)
                        return
                    if len(segments) == 4 and segments[3] == "spans":
                        request = store.get_request(request_id)
                        if request is None:
                            self._error(404, "request not found")
                        else:
                            self._json(
                                {"spans": request_spans(store, request)}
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
                        payload = event_frame(store, event)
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


def _usage_time(query: dict[str, list[str]], key: str) -> float | None:
    raw = _first(query, key)
    if raw is None:
        return None
    timestamp = _optional_float(raw)
    if timestamp is None or not math.isfinite(timestamp):
        raise ValueError(f"invalid {key}")
    return timestamp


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


__all__ = [
    "build_detail",
    "build_trajectory",
    "create_server",
    "event_frame",
    "iter_event_payloads",
    "slim_request",
]
