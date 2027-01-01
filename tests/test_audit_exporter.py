"""审计 exporter：使用真实 SDK span 对象验证字段映射、归并与幂等。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)
from opentelemetry.trace import Status, StatusCode

from tools.audit.exporter import AuditSpanExporter, ingest_spans
from tools.audit.span_mapping import map_span
from tools.audit.store import AuditStore


class RecordingExporter(SpanExporter):
    def __init__(self) -> None:
        self.spans: list[ReadableSpan] = []

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        self.spans.extend(spans)
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None


_MESSAGES = json.dumps(
    [
        {
            "role": "user",
            "parts": [{"type": "text", "content": "我现在在哪里？"}],
        }
    ],
    ensure_ascii=False,
)


def make_spans(*, success: bool = True) -> list[ReadableSpan]:
    provider = TracerProvider()
    recorder = RecordingExporter()
    provider.add_span_processor(SimpleSpanProcessor(recorder))
    tracer = provider.get_tracer("pydantic-ai")

    with tracer.start_as_current_span("invoke_agent mcbe-ai-agent") as root:
        root.set_attribute("gen_ai.operation.name", "invoke_agent")
        root.set_attribute("gen_ai.agent.name", "mcbe-ai-agent")
        root.set_attribute("gen_ai.agent.call.id", "req-1")
        root.set_attribute("gen_ai.conversation.id", "conv-1")
        root.set_attribute("metadata", json.dumps({"player_name": "Steve"}))
        root.set_attribute("pydantic_ai.all_messages", _MESSAGES)
        root.set_attribute("gen_ai.system_instructions", "[]")
        root.set_attribute("gen_ai.aggregated_usage.input_tokens", 100)
        root.set_attribute("gen_ai.aggregated_usage.output_tokens", 9)
        root.set_attribute("model_name", "demo-model")
        if success:
            root.set_attribute("final_result", "你位于主世界。")

        with tracer.start_as_current_span("chat demo-model") as chat:
            chat.set_attribute("gen_ai.operation.name", "chat")
            chat.set_attribute("gen_ai.agent.call.id", "req-1")
            chat.set_attribute("gen_ai.conversation.id", "conv-1")
            chat.set_attribute("gen_ai.provider.name", "function")
            chat.set_attribute("gen_ai.request.model", "demo-model")
            chat.set_attribute("gen_ai.input.messages", _MESSAGES)
            chat.set_attribute("gen_ai.usage.input_tokens", 50)
            chat.set_attribute("gen_ai.usage.output_tokens", 1)

        with tracer.start_as_current_span("execute_tool get_player_snapshot") as tool:
            tool.set_attribute("gen_ai.operation.name", "execute_tool")
            tool.set_attribute("gen_ai.agent.call.id", "req-1")
            tool.set_attribute("gen_ai.tool.name", "get_player_snapshot")
            tool.set_attribute("gen_ai.tool.call.id", "call_1")
            tool.set_attribute("gen_ai.tool.call.arguments", "{}")
            tool.set_attribute(
                "gen_ai.tool.call.result",
                json.dumps({"status": "ok", "target": "Steve"}),
            )

        if not success:
            root.set_status(Status(StatusCode.ERROR, "RuntimeError: boom"))
            root.record_exception(RuntimeError("boom"))

    return recorder.spans


def test_exporter_maps_successful_run(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        exporter = AuditSpanExporter(store)
        assert exporter.export(make_spans()).name == "SUCCESS"

        request = store.get_request("req-1")
        assert request is not None
        assert request["trace_id"]
        assert request["player"] == "Steve"
        assert request["conversation"] == "conv-1"
        assert request["provider"] == "function"
        assert request["model"] == "demo-model"
        assert request["status"] == "ok"
        assert request["input_tokens"] == 100
        assert request["output_tokens"] == 9
        assert request["tool_call_count"] == 1
        assert request["span_count"] == 3
        assert request["input_preview"] == "我现在在哪里？"
        assert request["output_text"] == "你位于主世界。"
        assert request["duration_ms"] >= 0
        assert request["input_messages_json"][0]["role"] == "user"

        spans = store.get_spans(request["trace_id"])
        assert {span["operation"] for span in spans} == {
            "invoke_agent",
            "chat",
            "execute_tool",
        }
        assert all(span["request_id"] == "req-1" for span in spans)
    finally:
        store.close()


def test_exporter_maps_failure(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        ingest_spans(store, make_spans(success=False))
        request = store.get_request("req-1")
        assert request is not None
        assert request["status"] == "error"
        assert request["error_code"] == "RuntimeError"
        assert request["error_message"] == "boom"
        assert request["output_text"] is None
    finally:
        store.close()


def test_exporter_is_idempotent(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        spans = make_spans()
        exporter = AuditSpanExporter(store)
        exporter.export(spans)
        first = store.get_request("req-1")
        exporter.export(spans)
        second = store.get_request("req-1")
        assert store.list_requests()["total"] == 1
        assert second is not None and first is not None
        assert second["span_count"] == first["span_count"] == 3
        assert len(store.get_spans(first["trace_id"])) == 3
    finally:
        store.close()


def test_child_span_cannot_overwrite_root_messages_or_started_at(tmp_path: Path) -> None:
    """导出顺序不能影响轨迹：messages / started_at 只由根 span 写。"""

    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        spans = make_spans()
        root = next(span for span in spans if span.name.startswith("invoke_agent"))
        children = [span for span in spans if span is not root]

        exporter = AuditSpanExporter(store)
        exporter.export([root])
        revision, initial = store.get_ledger("req-1")
        assert revision is not None and initial is not None
        assert not any(step["kind"] == "model" for step in initial["steps"])
        after_root = store.get_request("req-1")
        assert after_root is not None
        started_at = after_root["started_at"]
        messages = after_root["input_messages_json"]
        assert messages is not None and messages[0]["role"] == "user"

        # 子 span 晚于根 span 导出（chat span 带 gen_ai.input.messages，
        # tool span 的 start_time 更晚）。
        exporter.export(children)
        store.save_ledger("req-1", revision, initial)  # 较慢的查看器晚到，不能覆盖新轨迹。
        _, saved = store.get_ledger("req-1")
        assert saved and any(step["kind"] == "model" for step in saved["steps"])
        assert "server_time" not in saved
        after_children = store.get_request("req-1")
        assert after_children is not None
        assert after_children["started_at"] == started_at
        assert after_children["input_messages_json"] == messages
        assert after_children["input_preview"] == "我现在在哪里？"
        # 根 span 写过的终态字段也不被子 span 降级。
        assert after_children["status"] == "ok"
    finally:
        store.close()


def test_request_updated_event_carries_span_delta(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        ingest_spans(store, make_spans())
        events = store.events_after(0)

        tool_event = next(
            event
            for event in events
            if event["type"] == "request.updated"
            and event["payload"].get("operation") == "execute_tool"
        )
        payload = tool_event["payload"]
        assert payload["span_id"]
        assert payload["name"] == "execute_tool get_player_snapshot"
        assert payload["parent_id"]
        assert payload["status"] == "UNSET"
        assert payload["start_ns"] > 0
        assert payload["end_ns"] >= payload["start_ns"]
        assert payload["scope"] == "pydantic-ai"
        # call_id 让前端把 span 增量并回 step.tool_started 产生的运行中行。
        assert payload["call_id"] == "call_1"

        root_event = next(
            event for event in events if event["payload"].get("root") is True
        )
        assert root_event["type"] == "request.finished"
    finally:
        store.close()


def test_map_span_ignores_logfire_internal_spans() -> None:
    provider = TracerProvider()
    recorder = RecordingExporter()
    provider.add_span_processor(SimpleSpanProcessor(recorder))
    tracer = provider.get_tracer("logfire")
    with tracer.start_as_current_span("logfire.configure"):
        pass
    assert map_span(recorder.spans[0]) is None


def test_map_span_without_call_id_is_stored_but_not_a_request(tmp_path: Path) -> None:
    provider = TracerProvider()
    recorder = RecordingExporter()
    provider.add_span_processor(SimpleSpanProcessor(recorder))
    tracer = provider.get_tracer("opentelemetry.instrumentation.httpx")
    with tracer.start_as_current_span("HTTP POST"):
        pass

    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        ingest_spans(store, recorder.spans)
        assert store.list_requests()["total"] == 0
        trace_id = format(recorder.spans[0].context.trace_id, "032x")
        assert len(store.get_spans(trace_id)) == 1
    finally:
        store.close()
