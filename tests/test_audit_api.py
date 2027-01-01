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


def test_usage_filter_time_zone_and_validation(audit_server) -> None:
    store, base = audit_server
    for rid, player, model, started in [
        ("second", "Steve", "test-model", 1800.0),
        ("boundary", "Steve", "test-model", 5400.0),
        ("player", "Alex", "test-model", 900.0),
        ("model", "Steve", "other", 900.0),
    ]:
        store.upsert_request(
            rid,
            {
                "started_at": started,
                "player": player,
                "model": model,
                "input_tokens": 30,
                "output_tokens": 10,
            },
        )

    status, usage = _get_json(
        f"{base}/api/usage?bucket=hour&offset_minutes=330&start=100&end=5400"
        "&player=Steve&model=test-model"
    )
    assert status == 200
    assert usage["input_tokens"] == 130
    assert usage["output_tokens"] == 19
    assert usage["reasoning_tokens"] is None and usage["cost"] is None
    missing = {"cache_read_tokens": None, "cache_write_tokens": None}
    assert usage["series"] == [
        {**missing, "time": -1800, "input_tokens": 100, "output_tokens": 9},
        {**missing, "time": 1800, "input_tokens": 30, "output_tokens": 10},
    ]
    assert usage["filters"] == {"players": ["Alex", "Steve"], "models": ["other", "test-model"]}
    assert usage["models"] == [
        {**missing, "name": "test-model", "input_tokens": 130, "output_tokens": 19}
    ]
    assert usage["players"] == [{**missing, "name": "Steve", "input_tokens": 130, "output_tokens": 19}]
    assert [row["conversation"] for row in usage["sessions"]] == ["conv-1", "(default)"]

    _, empty = _get_json(f"{base}/api/usage?start=5401")
    assert empty["series"] == [] and empty["input_tokens"] == 0
    for invalid in ("bucket=week", "start=3&end=2", "end=NaN", "start=x", "offset_minutes=900"):
        with pytest.raises(HTTPError) as exc:
            _get_json(f"{base}/api/usage?{invalid}")
        assert exc.value.code == 400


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
    assert abs(session_detail["server_time"] - time.time()) < 2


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


def test_trajectory_endpoint_returns_ordered_steps(audit_server) -> None:
    _, base = audit_server

    status, trajectory = _get_json(f"{base}/api/requests/req-1/trajectory")
    assert status == 200
    assert trajectory["turn_count"] == 1
    assert trajectory["has_new_message_index"] is False
    # 概览条用服务端时间画运行中步骤的右边界。
    assert abs(trajectory["server_time"] - time.time()) < 2
    kinds = [step["kind"] for step in trajectory["steps"]]
    assert kinds == ["user", "answer", "tool"]
    assert [step["n"] for step in trajectory["steps"]] == [1, 2, 3]
    assert all(step["turn"] == 1 for step in trajectory["steps"])
    # 种子数据没有 chat span，answer 用轮次 started_at 兜底（与 user 同 t0，
    # 排在 user 之后）。
    tool = trajectory["steps"][2]
    # message part 没有 tool_call.id，span 也没有 call id：按 span 兜底成唯一 id。
    assert tool["id"] == "req-1:tool:span-tool"
    assert tool["tool"] == "get_player_snapshot"
    assert tool["result"] == {"status": "ok"}
    assert trajectory["steps"][0]["id"] == "req-1:user:0"
    assert trajectory["steps"][0]["text"] == "我现在在哪里？"
    assert trajectory["steps"][1]["id"] == "req-1:answer:0"
    assert trajectory["steps"][1]["text"] == "你位于主世界。"

    with pytest.raises(HTTPError) as missing:
        urlopen(f"{base}/api/requests/nope/trajectory", timeout=5)
    assert missing.value.code == 404


def test_requests_list_is_slim_and_filters_by_conversation(audit_server) -> None:
    store, base = audit_server
    _add_session_requests(store)

    status, listing = _get_json(f"{base}/api/requests?limit=10")
    assert status == 200
    row = next(item for item in listing["items"] if item["id"] == "req-1")
    # 精简行：三个大字段不进列表 / SSE 帧。
    assert "input_messages_json" not in row
    assert "attributes_json" not in row
    assert "system_prompt" not in row
    assert row["player"] == "Steve"
    assert row["input_preview"] == "我现在在哪里？"

    status, filtered = _get_json(f"{base}/api/requests?conversation=conv-2")
    assert status == 200
    assert [item["id"] for item in filtered["items"]] == ["req-3"]
    assert filtered["total"] == 1

    status, none = _get_json(f"{base}/api/requests?conversation=missing")
    assert none["total"] == 0

    # 详情仍然是完整行。
    status, detail = _get_json(f"{base}/api/requests/req-1")
    assert detail["request"]["input_messages_json"][0]["role"] == "user"


def test_sessions_search_matches_turn_content(audit_server) -> None:
    store, base = audit_server
    _add_session_requests(store)

    status, by_player = _get_json(f"{base}/api/sessions?q=Alex")
    assert status == 200
    assert [(item["player"], item["conversation"]) for item in by_player["items"]] == [
        ("Alex", "conv-2")
    ]

    # 命中会话内某一轮的 output_text（不是标题，也不是第一条）。
    status, by_output = _get_json(
        f"{base}/api/sessions?q={quote('部分输出', safe='')}"
    )
    assert status == 200
    assert [item["conversation"] for item in by_output["items"]] == ["conv-1"]
    # 汇总是整会话的，不受搜索影响。
    assert by_output["items"][0]["turn_count"] == 2
    assert by_output["total"] == 1

    status, by_title = _get_json(
        f"{base}/api/sessions?q={quote('我现在在哪里', safe='')}"
    )
    assert [item["conversation"] for item in by_title["items"]] == ["conv-1"]

    status, empty = _get_json(f"{base}/api/sessions?q={quote('不存在的内容', safe='')}")
    assert empty["items"] == []
    assert empty["total"] == 0


def test_detail_views_expose_ttft_cost_and_channel(audit_server) -> None:
    store, base = audit_server
    store.upsert_span(
        {
            "trace_id": "trace-1",
            "span_id": "span-chat",
            "request_id": "req-1",
            "parent_id": "span-root",
            "name": "chat deepseek",
            "kind": "INTERNAL",
            "scope": "pydantic-ai",
            "operation": "chat",
            "status": "UNSET",
            "start_ns": 100_000_000_000,
            "end_ns": 100_500_000_000,
            "attributes_json": json.dumps(
                {
                    "gen_ai.request.model": "deepseek-v4-flash",
                    "gen_ai.provider.name": "deepseek",
                    "gen_ai.usage.input_tokens": 10,
                    "gen_ai.usage.output_tokens": 4,
                    "gen_ai.usage.details.reasoning_tokens": 2,
                    "gen_ai.client.operation.time_to_first_chunk": 0.25,
                    "operation.cost": 0.002,
                    "gen_ai.response.finish_reasons": ["tool_call"],
                    "gen_ai.response.id": "resp-1",
                },
                ensure_ascii=False,
            ),
            "events_json": "[]",
        }
    )

    status, detail = _get_json(f"{base}/api/requests/req-1")
    assert status == 200
    chat = detail["chats"][0]
    assert chat["ttft_ms"] == 250.0
    assert chat["cost"] == 0.002
    assert chat["reasoning_tokens"] == 2
    assert chat["finish_reasons"] == ["tool_call"]
    assert chat["response_id"] == "resp-1"
    # 只读世界工具经附加包能力执行。
    assert detail["tools"][0]["channel"] == "addon"

    store.upsert_span(
        {
            "trace_id": "trace-1",
            "span_id": "span-cmd",
            "request_id": "req-1",
            "parent_id": "span-root",
            "name": "execute_tool run_command",
            "kind": "INTERNAL",
            "scope": "pydantic-ai",
            "operation": "execute_tool",
            "status": "OK",
            "start_ns": 100_600_000_000,
            "end_ns": 100_700_000_000,
            "attributes_json": json.dumps(
                {
                    "gen_ai.tool.name": "run_command",
                    "gen_ai.tool.call.id": "call_cmd",
                    "gen_ai.tool.call.arguments": '{"command": "time set day", "executor": "server"}',
                },
                ensure_ascii=False,
            ),
            "events_json": "[]",
        }
    )
    status, detail = _get_json(f"{base}/api/requests/req-1")
    channels = {tool["name"]: tool["channel"] for tool in detail["tools"]}
    assert channels == {"get_player_snapshot": "addon", "run_command": "server"}


def test_request_updated_frame_carries_span_delta_and_slim_row(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        store.upsert_request(
            "r",
            {
                "trace_id": "t",
                "player": "Steve",
                "input_messages_json": [{"role": "user"}],
                "system_prompt": "长提示词",
            },
        )
        store.upsert_span(
            {
                "trace_id": "t",
                "span_id": "s1",
                "request_id": "r",
                "parent_id": None,
                "name": "execute_tool wiki_search",
                "kind": "INTERNAL",
                "scope": "pydantic-ai",
                "operation": "execute_tool",
                "status": "OK",
                "start_ns": 1_000,
                "end_ns": 2_000,
                "attributes_json": json.dumps(
                    {"gen_ai.tool.call.id": "call_1"}, ensure_ascii=False
                ),
                "events_json": "[]",
            }
        )
        store.record_event(
            "r",
            "request.updated",
            {
                "trace_id": "t",
                "span_id": "s1",
                "parent_id": None,
                "name": "execute_tool wiki_search",
                "operation": "execute_tool",
                "status": "OK",
                "start_ns": 1_000,
                "end_ns": 2_000,
                "scope": "pydantic-ai",
                "call_id": "call_1",
                "root": False,
            },
        )
        frame = next(iter_event_payloads(store, 0, poll_interval=0.01, max_events=1))

        assert frame["event"] == "request.updated"
        assert isinstance(frame["created_at"], float)
        assert frame["request"]["player"] == "Steve"
        assert "input_messages_json" not in frame["request"]
        assert "system_prompt" not in frame["request"]
        assert frame["span"] == {
            "span_id": "s1",
            "parent_id": None,
            "name": "execute_tool wiki_search",
            "operation": "execute_tool",
            "status": "OK",
            "start_ns": 1_000,
            "end_ns": 2_000,
            "scope": "pydantic-ai",
            "call_id": "call_1",
        }
        assert frame["step"] is None and frame["delta"] is None
    finally:
        store.close()


def test_step_frames_carry_step_and_delta_payloads(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        store.upsert_request("r", {"trace_id": "t", "player": "Steve"})
        store.record_event(
            "r",
            "step.tool_started",
            {
                "request_id": "r",
                "tool": "run_command",
                "call_id": "call_1",
                "channel": "server",
                "args": {"command": "time set day"},
                "t0": 10.0,
            },
        )
        store.record_event(
            "r",
            "step.text",
            {"request_id": "r", "kind": "thinking", "index": 1, "delta": "想一想"},
        )
        frames = list(iter_event_payloads(store, 0, poll_interval=0.01, max_events=2))

        started = frames[0]
        assert started["event"] == "step.tool_started"
        # step 事件不查请求表，避免每个文本增量都读一次大行。
        assert started["request"] is None
        assert started["span"] is None
        assert started["delta"] is None
        assert started["step"]["tool"] == "run_command"
        assert started["step"]["t0"] == 10.0

        text = frames[1]
        assert text["event"] == "step.text"
        assert text["step"] is None
        assert text["delta"] == {
            "request_id": "r",
            "kind": "thinking",
            "index": 1,
            "delta": "想一想",
            "seq": text["seq"],
        }
    finally:
        store.close()


def test_span_delta_is_backfilled_for_legacy_events(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        store.upsert_request("r", {"trace_id": "t"})
        store.upsert_span(
            {
                "trace_id": "t",
                "span_id": "s1",
                "request_id": "r",
                "parent_id": None,
                "name": "chat m",
                "kind": "INTERNAL",
                "scope": "pydantic-ai",
                "operation": "chat",
                "status": "UNSET",
                "start_ns": 5,
                "end_ns": 9,
                "attributes_json": "{}",
                "events_json": "[]",
            }
        )
        # 旧事件的 payload 只有 trace_id / span_id / operation / root。
        store.record_event(
            "r", "request.updated", {"trace_id": "t", "span_id": "s1", "root": False}
        )
        frame = next(iter_event_payloads(store, 0, poll_interval=0.01, max_events=1))

        assert frame["span"]["name"] == "chat m"
        assert frame["span"]["start_ns"] == 5
        assert frame["span"]["end_ns"] == 9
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


def test_script_frames_only_invalidate_trajectory(audit_server) -> None:
    store, _ = audit_server
    cursor = store.latest_seq()
    for kind in ("script.runtime_error", "step.script_feedback"):
        store.record_event(
            "req-1", kind, {"request_id": "wrong", "message": "private", "stack": "private"}
        )
    frames = list(iter_event_payloads(store, last_seq=cursor, max_events=2))
    for frame in frames:
        assert frame["request"] is None
        assert frame["step"] == {"request_id": "req-1"}
        assert "private" not in json.dumps(frame)


@pytest.mark.parametrize("suffix", ["", "?format=ledger"])
def test_late_script_fault_tracks_delivery_across_requests(audit_server, suffix) -> None:
    store, base = audit_server
    origin = f"{base}/api/requests/req-1/trajectory{suffix}"
    before = _get_json(origin)[1]["steps"]
    fault = {
        "origin_request_id": "req-1", "feedback_id": "f1", "target": "world",
        "deployment_id": "court", "version": 2, "execution_id": "e2", "instance_id": "i2",
        "name": "TypeError", "message": "落点无效", "phase": "interval", "schedule_key": "ball",
        "file": "src/pong.ts", "line": 58, "column": 30, "occurrences": 1,
        "faulted_task_stopped": True, "status": "received", "source_map": "private",
    }
    seq = store.record_event("req-1", "script.runtime_error", fault)
    received = _get_json(origin)[1]["steps"]
    assert received[:-1] == before
    row = received[-1]
    assert row["kind"] == "script" and row["status"] == "error"
    assert row["id"] == f"req-1:script:{seq}" and row["t0"] == row["t1"] > 101
    assert row["script"]["status"] == "received"
    assert row["script"]["location"] == "src/pong.ts:58:30"
    assert "private" not in json.dumps(row)
    for request_id, player in (("foreign", "Alex"), ("consumer", "Steve")):
        store.upsert_request(request_id, {"player": player, "conversation": "other", "status": "ok"})
    store.record_event("foreign", "step.script_feedback", {**fault, "status": "delivered"})
    store.record_event("consumer", "step.script_feedback", {**fault, "status": "selected"})
    assert _get_json(origin)[1]["steps"][-1]["script"]["status"] == "selected"
    cursor = store.latest_seq()
    store.record_event("consumer", "step.script_feedback", {**fault, "status": "delivered"})
    frame = next(iter_event_payloads(store, cursor, max_events=1))
    assert frame["step"] == {"request_id": "consumer", "origin_request_id": "req-1"}
    store.record_event("req-1", "script.runtime_error", {**fault, "occurrences": 5})
    after = _get_json(origin)[1]["steps"]
    assert after[:-1] == before and after[-1]["id"] == row["id"]
    script = after[-1]["script"]
    assert script["status"] == "delivered" and script["consumer_request_id"] == "consumer"
    assert script["occurrences"] == 5 and script["version"] == 2
    assert store.get_request("req-1")["status"] == "ok"
    consumer = _get_json(f"{base}/api/requests/consumer/trajectory")[1]["steps"]
    assert [step["kind"] for step in consumer] == ["script"]
    assert consumer[0]["script"]["origin_request_id"] == "req-1"
    assert consumer[0]["script"]["status"] == "delivered"


def test_ledger_preserves_reported_input_on_live_and_finished_turns(audit_server) -> None:
    store, base = audit_server
    store.upsert_request("live", {"trace_id": "t-live", "status": "running", "started_at": 1})
    for index, usage in enumerate([{}, {"gen_ai.usage.input_tokens": 0}]):
        store.upsert_span({
            "trace_id": "t-live", "span_id": f"chat-{index}", "parent_id": None,
            "request_id": "live", "name": "chat", "kind": "CLIENT", "operation": "chat",
            "scope": "pydantic-ai", "status": "OK", "start_ns": index + 1, "end_ns": index + 2,
            "attributes_json": json.dumps({"gen_ai.usage.output_tokens": 5, **usage}),
            "events_json": "[]",
        })
    url = f"{base}/api/requests/live/trajectory?format=ledger"
    for status in ("running", "ok"):
        store.upsert_request("live", {"status": status})
        steps = _get_json(url)[1]["steps"]
        models = [step for step in steps if step["kind"] == "model"]
        assert [(m["input_reported"], m["tokens"]["in"]) for m in models] == [(False, 0), (True, 0)]


def test_ledger_reads_saved_results_without_rescanning_history(audit_server, monkeypatch) -> None:
    store, base = audit_server
    private = "仅在详情读取" * 1000
    history = "两次调用共享的历史问题"
    messages = [{"role": "user", "parts": [{"type": "text", "content": history}]}]
    output = [{"role": "assistant", "parts": [{"type": "text", "content": "#login 私密"}]}]
    for index, inputs in enumerate((messages, messages + output), start=1):
        store.upsert_span({
            "trace_id": "trace-1", "span_id": f"chat-{index}", "request_id": "req-1",
            "parent_id": "span-root", "name": "chat", "kind": "CLIENT", "operation": "chat",
            "scope": "pydantic-ai", "status": "OK", "start_ns": index, "end_ns": index + 1,
            "attributes_json": json.dumps({
                "gen_ai.input.messages": json.dumps(inputs),
                "gen_ai.output.messages": json.dumps(output, ensure_ascii=False),
                "gen_ai.tool.definitions": private, "gen_ai.system_instructions": private,
                "model_request_parameters": private,
            }), "events_json": "[]",
        })
    url = f"{base}/api/requests/req-1/trajectory"
    full = _get_json(url)[1]["steps"]
    models = [step for step in full if step["kind"] == "model"]
    assert len(models) == 2
    for model in models:
        for key in ("input_messages", "tools", "system_instructions", "request_params"):
            del model[key]
        assert "私密" not in str(model["output_messages"])

    def unexpected(*args, **kwargs):
        pytest.fail("读取已保存的账本不应重新脱敏或读取原始 span")

    monkeypatch.setattr("tools.audit.store.scrub", unexpected)
    assert _get_json(url + "?format=ledger")[1]["steps"] == full
    monkeypatch.setattr(store, "get_spans", unexpected)
    assert _get_json(url + "?format=ledger")[1]["steps"] == full


def test_context_order_diff_and_redaction(audit_server) -> None:
    store, base = audit_server
    root = f"{base}/api/requests/req-1"

    def chat(span: str, start: int, messages: list | None) -> None:
        attrs = {"gen_ai.tool.definitions": "[]"}
        if messages is not None:
            attrs["gen_ai.input.messages"] = json.dumps(messages, ensure_ascii=False)
        store.upsert_span({
            "trace_id": "trace-1", "span_id": span, "parent_id": "span-root",
            "request_id": "req-1", "name": "chat", "kind": "CLIENT", "operation": "chat",
            "scope": "pydantic-ai", "status": "OK", "start_ns": start, "end_ns": start + 1,
            "attributes_json": json.dumps(attrs, ensure_ascii=False), "events_json": "[]",
        })

    repeat = {"type": "text", "content": "重复"}
    current = {"role": "user", "parts": [repeat, repeat]}
    call = {"type": "tool_call_response", "id": "one", "result": {"api_key": "secret-data"}}
    chat("later", 2, [current, {"role": "user", "parts": [call]},
                       {"role": "system", "parts": [{"type": "text", "content": "补充"}]}])
    assert "previous" not in _get_json(f"{root}/context/later")[1]
    chat("first", 1, [current, {"role": "user", "parts": [{**call, "result": 1}]},
                      {"role": "assistant", "parts": [{"type": "text", "content": "#login 私密 口令"}]},
                      {"role": "system", "parts": [{**repeat, "visible": False}]}])
    first = _get_json(f"{root}/context/first")[1]
    assert "changes" not in first and len(first["values"]["messages"]) == 4
    later = _get_json(f"{root}/context/later")[1]
    assert later["previous"] == "first"
    assert [row["op"] for row in later["changes"]["messages"]] == ["replace", "delete", "add"]
    assert later["values"]["messages"][2]["value"]["result"] == {"api_key": "[REDACTED]"}
    for path in ("", "/trajectory", "/context/first", "/context/later", "/spans"):
        body = str(_get_json(root + path)[1])
        assert "secret-data" not in body and "私密" not in body
    chat("missing", 3, None)
    chat("cut", 4, [{"__truncated__": True}])
    chat("nested", 5, [{"role": "user", "parts": [repeat, {"__truncated__": True}]}])
    chat("after", 6, [current])
    assert "messages" not in _get_json(f"{root}/context/after")[1]["changes"]
    for span in ("missing", "cut", "nested"):
        context = _get_json(f"{root}/context/{span}")[1]
        assert "messages" in context["missing"] and "messages" not in context["changes"]
    ledger = _get_json(f"{root}/trajectory?format=ledger")[1]
    assert all("input_messages" not in step for step in ledger["steps"])
    assert "input_messages" in _get_json(f"{root}/context/first?format=inspector")[1]
    with pytest.raises(HTTPError) as exc:
        _get_json(f"{root}/context/span-tool")
    assert exc.value.code == 404


def test_context_output_and_instruction_provenance_stay_on_selected_span(audit_server) -> None:
    store, base = audit_server
    url = f"{base}/api/requests/req-1/context"
    instructions = [{"type": "text", "content": "相同正文"}] * 3
    meta = [
        {"source": {"kind": "agent"}, "name": None, "dynamic": False},
        {"source": None, "name": "技能目录", "dynamic": False},
        {"source": {"kind": "capability", "id": "announce_working_directory"}, "dynamic": True},
    ]
    inputs = [{"role": "user", "parts": [{"type": "text", "content": "继续"}]}]
    common = {"gen_ai.system_instructions": json.dumps(instructions),
              "gen_ai.input.messages": inputs, "pydantic_ai.instructions": meta}

    def chat(span: str, second: int, attributes: dict) -> None:
        store.upsert_span({
            "trace_id": "trace-1", "span_id": span, "parent_id": "span-root",
            "request_id": "req-1", "name": "chat", "kind": "CLIENT", "operation": "chat",
            "scope": "pydantic-ai", "status": "OK", "start_ns": second * 10**9,
            "end_ns": second * 10**9 + 1, "attributes_json": json.dumps(attributes),
            "events_json": "[]",
        })

    def output(text: str) -> list:
        return [{"role": "assistant", "parts": [{"type": "text", "content": text}]}]

    chat("first", 1, {**common, "gen_ai.output.messages": output("初答")})
    chat("summary", 2, {"gen_ai.output.messages": output("摘要")})
    store.record_event("req-1", "step.compaction_started", {"t0": 2})
    store.record_event("req-1", "step.compaction_finished", {"t1": 3})
    chat("last", 3, {**common, "gen_ai.output.messages": output("答复 #login private-pass"),
                     "pydantic_ai.instructions": meta[1:]})
    chat("cut", 4, {**common, "gen_ai.output.messages": [{"__truncated__": True}]})
    first = _get_json(f"{url}/first")[1]
    assert [r["instruction"] for r in first["values"]["instructions"]] == meta
    assert _get_json(f"{url}/first?format=inspector")[1]["instruction_meta"] == meta
    summary = _get_json(f"{url}/summary")[1]
    assert "previous" not in summary and "messages" in summary["missing"]
    assert summary["output"][0]["value"]["content"] == "摘要"
    last = _get_json(f"{url}/last")[1]
    assert last["previous"] == "first" and last["changes"] == {"instructions": [], "messages": []}
    assert last["values"]["instructions"] == [{"value": item} for item in instructions]
    assert "private-pass" not in str(last) and "答复" in last["output"][0]["value"]["content"]
    cut = _get_json(f"{url}/cut")[1]
    assert cut["missing"]["output"] == "已截断" and "output" not in cut
    assert cut["values"]["messages"][0]["value"]["content"] == "继续"


def test_dynamic_instructions_in_ledger_and_context(audit_server) -> None:
    store, base = audit_server
    root = f"{base}/api/requests/req-1"
    agent = {"source": {"kind": "agent"}, "dynamic": False}
    skills = {"source": None, "name": None, "dynamic": False}
    directory = {"source": {"kind": "capability", "id": "announce_working_directory"},
                 "dynamic": True}
    extra = {"name": "本轮时间", "dynamic": True}

    def chat(index: int, values: list[str], meta: list[dict]) -> None:
        items = [{"type": "text", "content": s, "visible": s != "隐藏"} for s in values]
        store.upsert_span({
            "trace_id": "trace-1", "span_id": f"c{index}", "request_id": "req-1",
            "parent_id": "span-root", "name": "chat", "kind": "CLIENT", "operation": "chat",
            "scope": "pydantic-ai", "status": "OK", "start_ns": index, "end_ns": index + 1,
            "attributes_json": json.dumps({
                "gen_ai.agent.name": "mcbe-ai-agent", "gen_ai.system_instructions": json.dumps(items),
                "pydantic_ai.instructions": json.dumps(meta),
            }), "events_json": "[]",
        })

    meta = [agent, skills, directory, extra]
    chat(1, ["固定", "目录", "A", "隐藏"], meta)
    chat(2, ["固定", "目录", "A", "隐藏"], meta)
    chat(3, ["错位"], meta)
    chat(4, ["固定", "目录", "B", "上午"], meta)
    chat(5, ["固定"], [agent])
    chat(6, ["固定", "目录"], [agent, skills])
    url = f"{root}/trajectory"
    full = _get_json(url)[1]["steps"]
    ledger = _get_json(url + "?format=ledger")[1]
    assert "ledger_version" not in ledger
    rows = [s for s in ledger["steps"] if s["kind"] == "remind"]
    assert rows == [s for s in full if s["kind"] == "remind"]
    assert [(s["span_id"], s["injection"]["label"], s["text"]) for s in rows] == [
        ("c1", "技能目录", "目录"), ("c1", "工作目录", "A"), ("c4", "工作目录", "B"),
        ("c4", "本轮时间", "上午"), ("c6", "技能目录", "目录"),
    ]
    assert len({s["id"] for s in rows}) == len(rows)
    assert "固定" not in str(ledger)
    values = _get_json(f"{root}/context/c1")[1]["values"]["instructions"]
    assert values[rows[0]["injection"]["instruction_index"]]["instruction"]["label"] == "技能目录"
    assert values[rows[1]["injection"]["instruction_index"]]["value"]["content"] == "A"
