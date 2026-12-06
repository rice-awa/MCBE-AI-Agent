"""审计 HTTP API / SSE / 静态页面测试（不依赖外部端口与网络）。"""

from __future__ import annotations

import http.client
import json
import threading
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import urlopen

import pytest

from tools.audit.server import _tool_view, create_server, iter_event_payloads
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


def test_tool_view_uses_structured_failure_over_span_status() -> None:
    base = {
        "span_id": "span-tool",
        "name": "execute_tool get_look_block",
        "start_ns": 0,
        "end_ns": 1_000_000,
        "status": "OK",
    }

    failed = _tool_view(
        {
            **base,
            "attributes": {
                "gen_ai.tool.call.result": '{"ok": false, "status": "failed"}'
            },
        }
    )
    assert failed["status"] == "ERROR"

    succeeded = _tool_view(
        {
            **base,
            "attributes": {"gen_ai.tool.call.result": '{"ok": true, "status": "ok"}'},
        }
    )
    assert succeeded["status"] == "OK"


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


def _add_session_requests(store: AuditStore) -> None:
    store.upsert_request(
        "req-2",
        {
            "trace_id": "trace-2",
            "agent_call_id": "req-2",
            "player": "Steve",
            "conversation": "conv-1",
            "status": "error",
            "started_at": 200.0,
            "ended_at": 201.0,
            "duration_ms": 500.0,
            "input_tokens": 5,
            "output_tokens": 1,
            "input_preview": "第二个问题",
            "output_text": "部分输出",
            "error_code": "TIMEOUT",
            "error_message": "请求超时",
        },
    )
    store.upsert_request(
        "req-3",
        {
            "trace_id": "trace-3",
            "agent_call_id": "req-3",
            "player": "Alex",
            "conversation": "conv-2",
            "status": "ok",
            "started_at": 300.0,
            "ended_at": 302.0,
            "duration_ms": 100.0,
            "input_tokens": 4,
            "output_tokens": 2,
            "input_preview": "另一个会话",
            "output_text": "回答",
        },
    )


def test_sessions_api_lists_filters_and_paginates(audit_server) -> None:
    store, base = audit_server
    _add_session_requests(store)

    status, listing = _get_json(f"{base}/api/sessions")
    assert status == 200
    assert listing["total"] == 2
    assert listing["limit"] == 50
    assert listing["offset"] == 0
    assert [
        (item["player"], item["conversation"]) for item in listing["items"]
    ] == [("Alex", "conv-2"), ("Steve", "conv-1")]

    steve = listing["items"][1]
    assert steve["title"] == "我现在在哪里？"
    assert steve["turn_count"] == 2
    assert steve["ok_count"] == 1
    assert steve["error_count"] == 1
    assert steve["input_tokens"] == 105
    assert steve["output_tokens"] == 10

    status, filtered = _get_json(
        f"{base}/api/sessions?player=Steve&limit=1&offset=0"
    )
    assert status == 200
    assert filtered["total"] == 1
    assert filtered["limit"] == 1
    assert [item["conversation"] for item in filtered["items"]] == ["conv-1"]

    status, second_page = _get_json(f"{base}/api/sessions?limit=1&offset=1")
    assert status == 200
    assert second_page["total"] == 2
    assert [item["conversation"] for item in second_page["items"]] == ["conv-1"]

    status, bounded = _get_json(f"{base}/api/sessions?limit=9999&offset=-3")
    assert status == 200
    assert bounded["limit"] == 200
    assert bounded["offset"] == 0

    # 原始按请求视图保持不变。
    status, requests = _get_json(f"{base}/api/requests?limit=10")
    assert status == 200
    assert requests["total"] == 3


def test_session_detail_url_encoded_and_default_conversation(audit_server) -> None:
    store, base = audit_server
    _add_session_requests(store)
    store.upsert_request(
        "req-cn",
        {
            "trace_id": "trace-cn",
            "player": "小明",
            "conversation": "c-测试",
            "status": "ok",
            "started_at": 400.0,
            "input_tokens": 3,
            "output_tokens": 4,
            "input_preview": "你好",
            "output_text": "你好！",
        },
    )
    store.upsert_request(
        "req-default",
        {
            "trace_id": "trace-default",
            "player": "Steve",
            "conversation": None,
            "status": "ok",
            "started_at": 50.0,
            "input_preview": "默认会话",
        },
    )

    player = quote("小明", safe="")
    conversation = quote("c-测试", safe="")
    status, detail = _get_json(f"{base}/api/sessions/{player}/{conversation}")
    assert status == 200
    assert detail["session"]["player"] == "小明"
    assert detail["session"]["conversation"] == "c-测试"
    assert detail["session"]["title"] == "你好"
    assert [turn["id"] for turn in detail["turns"]] == ["req-cn"]
    assert detail["turns"][0]["output_preview"] == "你好！"

    default_key = quote("(default)", safe="")
    status, default_detail = _get_json(
        f"{base}/api/sessions/Steve/{default_key}"
    )
    assert status == 200
    assert default_detail["session"]["conversation"] == "(default)"
    assert [turn["id"] for turn in default_detail["turns"]] == ["req-default"]

    status, session_detail = _get_json(f"{base}/api/sessions/Steve/conv-1")
    assert status == 200
    assert session_detail["session"]["turn_count"] == 2
    assert [turn["id"] for turn in session_detail["turns"]] == ["req-1", "req-2"]
    assert session_detail["turns"][1]["status"] == "error"
    assert session_detail["turns"][1]["output_preview"] == "部分输出"


def test_session_detail_404(audit_server) -> None:
    _, base = audit_server
    with pytest.raises(HTTPError) as missing:
        urlopen(f"{base}/api/sessions/Steve/missing", timeout=5)
    assert missing.value.code == 404
    body = json.loads(missing.value.read().decode("utf-8"))
    assert body["error"] == "session not found"

    with pytest.raises(HTTPError) as incomplete:
        urlopen(f"{base}/api/sessions/Steve", timeout=5)
    assert incomplete.value.code == 404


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
