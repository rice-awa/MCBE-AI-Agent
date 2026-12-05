"""审计 HTTP API / SSE / 静态页面测试（不依赖外部端口与网络）。"""

from __future__ import annotations

import http.client
import json
import threading
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from tools.audit.server import create_server, iter_event_payloads
from tools.audit.store import AuditStore


def _seed(store: AuditStore) -> tuple[int, int]:
    store.upsert_request(
        "req-1",
        {
            "trace_id": "trace-1",
            "agent_call_id": "req-1",
            "player": "Steve",
            "conversation": "conv-1",
            "provider": "function",
            "model": "test-model",
            "status": "ok",
            "started_at": 100.0,
            "ended_at": 101.0,
            "duration_ms": 321.0,
            "input_tokens": 100,
            "output_tokens": 9,
            "input_preview": "我现在在哪里？",
            "output_text": "你位于主世界。",
            "input_messages_json": [
                {"role": "user", "parts": [{"type": "text", "content": "我现在在哪里？"}]}
            ],
        },
    )
    store.upsert_span(
        {
            "trace_id": "trace-1",
            "span_id": "span-root",
            "request_id": "req-1",
            "parent_id": None,
            "name": "invoke_agent mcbe-ai-agent",
            "kind": "INTERNAL",
            "scope": "pydantic-ai",
            "operation": "invoke_agent",
            "status": "OK",
            "start_ns": 100_000_000_000,
            "end_ns": 100_321_000_000,
            "attributes_json": json.dumps(
                {"gen_ai.operation.name": "invoke_agent"}, ensure_ascii=False
            ),
            "events_json": "[]",
        }
    )
    store.upsert_span(
        {
            "trace_id": "trace-1",
            "span_id": "span-tool",
            "request_id": "req-1",
            "parent_id": "span-root",
            "name": "execute_tool get_player_snapshot",
            "kind": "INTERNAL",
            "scope": "pydantic-ai",
            "operation": "execute_tool",
            "status": "OK",
            "start_ns": 100_050_000_000,
            "end_ns": 100_100_000_000,
            "attributes_json": json.dumps(
                {
                    "gen_ai.tool.name": "get_player_snapshot",
                    "gen_ai.tool.call.arguments": "{}",
                    "gen_ai.tool.call.result": '{"status": "ok"}',
                }
            ),
            "events_json": "[]",
        }
    )
    first = store.record_event("req-1", "request.updated", {"root": False})
    second = store.record_event("req-1", "request.finished", {"root": True})
    return first, second


@pytest.fixture()
def audit_server(tmp_path: Path):
    store = AuditStore(tmp_path / "audit.sqlite3")
    _seed(store)
    server = create_server(store, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield store, f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        store.close()


def _get_json(url: str):
    with urlopen(url, timeout=5) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


def test_health_meta_requests_and_detail(audit_server) -> None:
    store, base = audit_server

    status, health = _get_json(f"{base}/api/health")
    assert status == 200 and health["ok"] is True

    status, meta = _get_json(f"{base}/api/meta")
    assert status == 200
    assert meta["facets"]["players"] == ["Steve"]
    assert meta["stats"]["total"] == 1

    status, listing = _get_json(f"{base}/api/requests?status=ok&q=Steve&limit=10")
    assert status == 200
    assert listing["total"] == 1
    assert listing["items"][0]["id"] == "req-1"

    status, empty = _get_json(f"{base}/api/requests?status=error")
    assert empty["total"] == 0

    status, detail = _get_json(f"{base}/api/requests/req-1")
    assert status == 200
    assert detail["request"]["player"] == "Steve"
    assert [span["span_id"] for span in detail["spans"]] == ["span-root", "span-tool"]
    assert detail["tools"][0]["name"] == "get_player_snapshot"
    assert detail["tools"][0]["result"] == {"status": "ok"}
    assert detail["messages"][0]["role"] == "user"
    assert [event["type"] for event in detail["events"]] == [
        "request.updated",
        "request.finished",
    ]

    status, spans = _get_json(f"{base}/api/requests/req-1/spans")
    assert len(spans["spans"]) == 2


def test_static_page_and_404(audit_server) -> None:
    _, base = audit_server
    with urlopen(f"{base}/", timeout=5) as response:
        body = response.read().decode("utf-8")
        assert response.status == 200
        assert "text/html" in response.headers["Content-Type"]
    assert "MCBE Agent Audit" in body
    assert "EventSource" in body

    with pytest.raises(HTTPError) as missing:
        urlopen(f"{base}/api/requests/nope", timeout=5)
    assert missing.value.code == 404


def test_iter_event_payloads_replays_after_cursor(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        store.upsert_request("r", {"trace_id": "t", "player": "Steve"})
        first = store.record_event("r", "request.updated", {"n": 1})
        second = store.record_event("r", "request.finished", {"n": 2})
        payloads = list(
            iter_event_payloads(store, first, poll_interval=0.01, max_events=1)
        )
        assert len(payloads) == 1
        assert payloads[0]["seq"] == second
        assert payloads[0]["event"] == "request.finished"
        assert payloads[0]["request"]["player"] == "Steve"
    finally:
        store.close()


def test_sse_resumes_from_last_event_id(audit_server) -> None:
    store, base = audit_server
    first = store.events_after(0)[0]["seq"]
    second = store.events_after(first)[0]["seq"]
    host, port = base.removeprefix("http://").split(":")

    connection = http.client.HTTPConnection(host, int(port), timeout=5)
    try:
        connection.request(
            "GET", "/api/events", headers={"Last-Event-ID": str(first)}
        )
        response = connection.getresponse()
        assert response.status == 200
        assert "text/event-stream" in response.getheader("Content-Type")
        collected = b""
        deadline = time.time() + 5
        while time.time() < deadline:
            line = response.readline()
            if not line:
                break
            collected += line
            if f'"seq": {second}'.encode() in collected:
                break
        assert f"id: {second}".encode() in collected
        assert b"request.finished" in collected
    finally:
        connection.close()
