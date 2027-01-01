"""审计 SpanExporter：把 instrumentation 数据写入本地 SQLite。

默认用 ``BatchSpanProcessor``（250ms 调度）挂到 Logfire 的
``additional_span_processors`` 上，避免在 Agent 事件循环里同步写盘；
调用方也可以直接使用 ``AuditSpanExporter``（测试与离线演示）。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SpanExporter,
    SpanExportResult,
)

from tools.audit.ledger import load_ledger
from tools.audit.span_mapping import map_span, span_delta
from tools.audit.store import DEFAULT_DB_PATH, AuditStore


def _tool_call_id(span_row: dict[str, Any]) -> str | None:
    """``execute_tool`` span 的 ``gen_ai.tool.call.id``。

    前端按 ``${request_id}:tool:${call_id}`` 合并增量；``step.tool_started`` 产生
    的运行中行没有 span_id，只有带上 call_id 才能把 span 结束后的增量并回同一行，
    而不是新建一条重复的 tool 行。
    """

    attributes = span_row.get("attributes_json")
    if isinstance(attributes, str):
        try:
            attributes = json.loads(attributes)
        except (TypeError, ValueError):
            return None
    if not isinstance(attributes, dict):
        return None
    call_id = attributes.get("gen_ai.tool.call.id")
    return call_id if isinstance(call_id, str) and call_id else None


class AuditSpanExporter(SpanExporter):
    """把 Pydantic AI span 落库；按 trace 归并成一条请求。"""

    def __init__(self, store: AuditStore) -> None:
        self._store = store

    @property
    def store(self) -> AuditStore:
        return self._store

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            changed: set[str] = set()
            for span in spans:
                mapped = map_span(span)
                if mapped is None:
                    continue
                span_row = dict(mapped.span)
                trace_id = str(span_row["trace_id"])
                request_id = mapped.request_id
                if request_id is None:
                    existing = self._store.get_request_by_trace(trace_id)
                    if existing is not None:
                        request_id = str(existing["id"])
                        span_row["request_id"] = request_id
                self._store.upsert_span(span_row)

                if request_id is None:
                    continue
                self._store.upsert_request(request_id, mapped.request_fields)
                self._store.attach_spans(request_id, trace_id)
                self._store.refresh_counts(request_id, trace_id)
                event_type = "request.finished" if mapped.is_root else "request.updated"
                # span 增量随事件一起落库，SSE 直接转发而不必再查 spans 表；
                # ``end_ns`` 为 None 表示 span 还没结束（运行中）。
                payload = {
                    "trace_id": trace_id,
                    "root": mapped.is_root,
                    **span_delta(span_row),
                    "scope": span_row.get("scope"),
                    "call_id": _tool_call_id(span_row),
                }
                self._store.record_event(request_id, event_type, payload)
                changed.add(request_id)
            # 同批子 span 到齐再拼一次，避免在 Host 的聊天线程里构建轨迹。
            for request_id in changed:
                load_ledger(self._store, request_id, finished_only=True)
        except Exception:  # noqa: BLE001 - 遥测失败不影响 Agent 运行
            return SpanExportResult.FAILURE
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True

    def close(self) -> None:
        self._store.close()


def build_audit_processor(
    db_path: str | Path = DEFAULT_DB_PATH,
    *,
    store: AuditStore | None = None,
    schedule_delay_millis: int = 250,
    max_export_batch_size: int = 512,
) -> BatchSpanProcessor:
    """构造可直接传给 ``logfire.configure(additional_span_processors=...)`` 的处理器。

    ``store`` 用于让宿主在请求开始时就能写入 ``running`` 行；不传时按
    ``db_path`` 新建。
    """

    store = store if store is not None else AuditStore(db_path)
    exporter = AuditSpanExporter(store)
    return BatchSpanProcessor(
        exporter,
        schedule_delay_millis=max(1, int(schedule_delay_millis)),
        max_export_batch_size=max(1, int(max_export_batch_size)),
    )


def ingest_spans(store: AuditStore, spans: Sequence[ReadableSpan]) -> dict[str, Any]:
    """同步摄入 span（测试和离线演示用）；返回简单的计数。"""

    exporter = AuditSpanExporter(store)
    before = store.latest_seq()
    result = exporter.export(spans)
    return {"result": result.name, "events": store.latest_seq() - before}


__all__ = [
    "AuditSpanExporter",
    "build_audit_processor",
    "ingest_spans",
]
