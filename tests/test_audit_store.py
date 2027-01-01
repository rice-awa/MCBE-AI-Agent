"""审计存储：持久化、筛选分页、事件游标。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from tools.audit.store import AuditStore


def test_usage_aggregates_all_requests_before_session_limit(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        for n in range(1, 205):
            store.upsert_request(
                str(n),
                {
                    "player": "Alex" if n < 204 else "Steve",
                    "conversation": str(n % 12),
                    "model": "test" if n < 204 else None,
                    "started_at": 57_600.0 if n == 204 else 57_599.9,
                    "input_tokens": n,
                    "output_tokens": 1,
                },
            )
        usage = store.usage(offset_minutes=480)
        stats = store.stats()
        assert usage["input_tokens"] == stats["input_tokens"] == sum(range(1, 205))
        assert usage["output_tokens"] == stats["output_tokens"] == 204
        assert [row["time"] for row in usage["series"]] == [-28_800, 57_600]
        assert [row["name"] for row in usage["players"]] == ["Alex", "Steve"]
        assert [row["name"] for row in usage["models"]] == ["test", "未知模型"]
        assert len(usage["sessions"]) == 10
        first = usage["sessions"][0]
        assert first["player"] == "Alex" and first["conversation"] == "11"
        assert first["input_tokens"] == sum(range(11, 204, 12))
    finally:
        store.close()


def test_usage_indexes_old_chat_spans_and_tracks_upserts(tmp_path: Path) -> None:
    db = tmp_path / "audit.sqlite3"
    store = AuditStore(db)
    span = {
        "trace_id": "t",
        "request_id": None,
        "parent_id": None,
        "name": "chat",
        "kind": "INTERNAL",
        "scope": "pydantic-ai",
        "operation": "chat",
        "status": "OK",
        "start_ns": 1,
        "end_ns": 2,
        "events_json": "[]",
    }
    metrics = json.dumps(
        {
            "gen_ai.usage.details.reasoning_tokens": 3,
            "operation.cost": 0.01,
            "gen_ai.usage.cache_read.input_tokens": 12,
            "gen_ai.usage.details.cache_read_tokens": 12,
            "gen_ai.usage.details.cache_write_tokens": 4,
        }
    )
    try:
        store.upsert_request("r", {"trace_id": "t", "input_tokens": 50, "output_tokens": 10})
        for key, attrs in [("1", metrics), ("2", metrics), ("3", "{…[truncated]"), ("4", "{}")]:
            store.upsert_span({**span, "span_id": key, "attributes_json": attrs})
        store.upsert_span({**span, "span_id": "5", "attributes_json": metrics, "operation": "tool"})
        store.upsert_span({**span, "span_id": "6", "attributes_json": metrics, "trace_id": "other"})
    finally:
        store.close()
    # 模拟尚未建立用量索引的旧库。
    conn = sqlite3.connect(db)
    try:
        conn.execute("DROP INDEX idx_chat_usage_v2")
    finally:
        conn.close()

    store = AuditStore(db)
    try:
        usage = store.usage()
        assert usage["input_tokens"] == 50 and usage["output_tokens"] == 10
        assert usage["reasoning_tokens"] == 6 and usage["cost"] == 0.02
        for row in (usage, usage["series"][0], usage["models"][0], usage["players"][0]):
            assert row["cache_read_tokens"] == 24 and row["cache_write_tokens"] == 8
        assert store.usage(model="other")["cache_read_tokens"] is None
        for key in ("1", "2"):
            store.upsert_span(
                {
                    **span,
                    "span_id": key,
                    "attributes_json": '{"gen_ai.usage.details.reasoning_tokens": 0, "gen_ai.usage.cache_creation.input_tokens": 0}',
                }
            )
        updated = store.usage()
        assert updated["cache_read_tokens"] is None and updated["cache_write_tokens"] == 0
        assert updated["reasoning_tokens"] == 0 and updated["cost"] is None
    finally:
        store.close()


def test_store_persists_requests_spans_and_events(tmp_path: Path) -> None:
    db = tmp_path / "audit.sqlite3"
    store = AuditStore(db)
    store.upsert_request(
        "req-1",
        {
            "trace_id": "t-1",
            "agent_call_id": "req-1",
            "player": "Steve",
            "conversation": "c-1",
            "provider": "openai",
            "model": "gpt-x",
            "status": "running",
            "started_at": 100.0,
            "input_preview": "hello",
        },
    )
    store.upsert_span(
        {
            "trace_id": "t-1",
            "span_id": "s-1",
            "request_id": "req-1",
            "parent_id": None,
            "name": "invoke_agent",
            "kind": "INTERNAL",
            "scope": "pydantic-ai",
            "operation": "invoke_agent",
            "status": "OK",
            "start_ns": 100_000_000_000,
            "end_ns": 150_000_000_000,
            "attributes_json": '{"gen_ai.agent.call.id": "req-1"}',
            "events_json": "[]",
        }
    )
    seq = store.record_event("req-1", "request.finished", {"root": True})
    store.close()

    reopened = AuditStore(db)
    try:
        request = reopened.get_request("req-1")
        assert request is not None
        assert request["player"] == "Steve"
        assert request["status"] == "running"
        assert request["input_messages_json"] is None
        assert [span["span_id"] for span in reopened.get_spans("t-1")] == ["s-1"]
        assert reopened.get_spans("t-1")[0]["attributes"]["gen_ai.agent.call.id"] == "req-1"
        assert reopened.get_events("req-1")[0]["type"] == "request.finished"
        assert reopened.latest_seq() == seq
    finally:
        reopened.close()


def test_upsert_request_does_not_clear_existing_values(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        store.upsert_request("r", {"trace_id": "t", "player": "Alex", "model": "m"})
        store.upsert_request("r", {"player": None, "status": "ok"})
        request = store.get_request("r")
        assert request is not None
        assert request["player"] == "Alex"
        assert request["model"] == "m"
        assert request["status"] == "ok"
    finally:
        store.close()


def test_list_requests_filters_pagination_and_search(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        rows = [
            ("a", "Steve", "error", 120.0, 10.0, "location"),
            ("b", "Alex", "ok", 200.0, 50.0, "hello world"),
            ("c", "Steve", "ok", 300.0, 300.0, "nether"),
            ("d", "Creeper", "running", 400.0, None, "boom"),
        ]
        for rid, player, status, started, duration, preview in rows:
            store.upsert_request(
                rid,
                {
                    "trace_id": f"t-{rid}",
                    "player": player,
                    "status": status,
                    "started_at": started,
                    "duration_ms": duration,
                    "input_preview": preview,
                    "model": "gpt-x",
                },
            )

        all_rows = store.list_requests(limit=2)
        assert all_rows["total"] == 4
        assert [item["id"] for item in all_rows["items"]] == ["d", "c"]

        page_two = store.list_requests(limit=2, offset=2)
        assert [item["id"] for item in page_two["items"]] == ["b", "a"]

        steve = store.list_requests(player="Steve")
        assert steve["total"] == 2

        errors = store.list_requests(status="error")
        assert [item["id"] for item in errors["items"]] == ["a"]

        slow = store.list_requests(min_duration_ms=100)
        assert {item["id"] for item in slow["items"]} == {"c"}

        searched = store.list_requests(query="hello")
        assert [item["id"] for item in searched["items"]] == ["b"]

        since = store.list_requests(since=250.0)
        assert {item["id"] for item in since["items"]} == {"c", "d"}
    finally:
        store.close()


def test_stats_and_facets(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        store.upsert_request(
            "a",
            {
                "trace_id": "t",
                "player": "Steve",
                "provider": "openai",
                "model": "gpt",
                "status": "ok",
                "duration_ms": 100,
                "input_tokens": 10,
                "output_tokens": 4,
                "started_at": 10.0,
            },
        )
        store.upsert_request(
            "b",
            {
                "trace_id": "t2",
                "player": "Alex",
                "provider": "anthropic",
                "model": "claude",
                "status": "error",
                "duration_ms": 300,
                "started_at": 20.0,
            },
        )
        stats = store.stats()
        assert stats["total"] == 2
        assert stats["ok"] == 1
        assert stats["error"] == 1
        assert stats["avg_duration_ms"] == 200
        assert stats["input_tokens"] == 10
        facets = store.facets()
        assert facets["players"] == ["Alex", "Steve"]
        assert facets["providers"] == ["anthropic", "openai"]
        assert facets["models"] == ["claude", "gpt"]
    finally:
        store.close()


def _seed_session_requests(store: AuditStore) -> None:
    rows = [
        ("r1", "Steve", "c1", "ok", 100.0, 10, 4, "", None),
        ("r2", "Steve", "c1", "error", 200.0, 5, 1, "第二个问题", "失败：请求超时"),
        ("r3", "Steve", "c1", "ok", 150.0, 2, 2, "第一句", "第一次回答"),
        ("r4", "Steve", None, "ok", 50.0, 1, 1, "默认会话", "默认回答"),
        ("r5", "Alex", "c2", "running", 300.0, 0, 0, "", None),
        ("r6", "Alex", "c2", "ok", 400.0, 3, 2, "later", "later answer"),
        ("r7", "小明", "c-测试", "ok", 500.0, 7, 8, "你好", "你好！"),
    ]
    for rid, player, conversation, status, started, inp, out, preview, output in rows:
        store.upsert_request(
            rid,
            {
                "trace_id": f"t-{rid}",
                "agent_call_id": rid,
                "player": player,
                "conversation": conversation,
                "status": status,
                "started_at": started,
                "ended_at": started + 1,
                "duration_ms": 1000.0,
                "input_tokens": inp,
                "output_tokens": out,
                "input_preview": preview,
                "output_text": output,
            },
        )


def test_list_sessions_groups_aggregates_and_titles(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        _seed_session_requests(store)
        # 没有玩家身份的请求不参与会话聚合。
        store.upsert_request(
            "orphan", {"trace_id": "t-orphan", "conversation": "c1"}
        )

        listing = store.list_sessions()
        assert listing["total"] == 4
        assert listing["limit"] == 50
        assert listing["offset"] == 0
        assert [
            (item["player"], item["conversation"]) for item in listing["items"]
        ] == [
            ("小明", "c-测试"),
            ("Alex", "c2"),
            ("Steve", "c1"),
            ("Steve", "(default)"),
        ]

        by_key = {
            (item["player"], item["conversation"]): item
            for item in listing["items"]
        }
        steve = by_key[("Steve", "c1")]
        # 最早一条非空 input_preview 才是标题（r1 预览为空）。
        assert steve["title"] == "第一句"
        assert steve["turn_count"] == 3
        assert steve["running_count"] == 0
        # Alex 的 c2 里还有一条 running：会话列表要能直接看出「这个会话在跑」。
        assert by_key[("Alex", "c2")]["running_count"] == 1
        assert store.get_session("Alex", "c2")["running_count"] == 1
        assert steve["ok_count"] == 2
        assert steve["error_count"] == 1
        assert steve["input_tokens"] == 17
        assert steve["output_tokens"] == 7
        assert steve["first_activity_at"] == 100.0
        assert steve["last_activity_at"] == 200.0

        default = by_key[("Steve", "(default)")]
        assert default["title"] == "默认会话"
        assert default["turn_count"] == 1

        chinese = by_key[("小明", "c-测试")]
        assert chinese["title"] == "你好"
        assert chinese["input_tokens"] == 7
    finally:
        store.close()


def test_list_sessions_pagination_player_filter_and_paging_bounds(
    tmp_path: Path,
) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        _seed_session_requests(store)

        first_page = store.list_sessions(limit=1)
        assert first_page["total"] == 4
        assert first_page["limit"] == 1
        assert [item["player"] for item in first_page["items"]] == ["小明"]

        second_page = store.list_sessions(limit=2, offset=1)
        assert second_page["total"] == 4
        assert [item["player"] for item in second_page["items"]] == ["Alex", "Steve"]

        steve = store.list_sessions(player="Steve")
        assert steve["total"] == 2
        assert {item["player"] for item in steve["items"]} == {"Steve"}

        assert store.list_sessions(limit=0)["limit"] == 1
        assert store.list_sessions(limit=9999)["limit"] == 200
        assert store.list_sessions(offset=-5)["offset"] == 0
        assert store.list_sessions(limit=10, offset=99)["items"] == []
    finally:
        store.close()


def test_get_session_and_turns_order_previews_and_default_group(
    tmp_path: Path,
) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        _seed_session_requests(store)
        # 字面量 ``(default)`` 与 NULL conversation 归入同一个默认分组。
        store.upsert_request(
            "r8",
            {
                "trace_id": "t-r8",
                "player": "Steve",
                "conversation": "(default)",
                "status": "ok",
                "started_at": 60.0,
                "input_tokens": 2,
                "output_tokens": 2,
                "input_preview": "字面默认",
                "output_text": "字面默认回答",
            },
        )
        long_output = "x" * 800
        store.upsert_request(
            "r9",
            {
                "trace_id": "t-r9",
                "player": "Steve",
                "conversation": "c1",
                "status": "error",
                "started_at": 250.0,
                "output_text": long_output,
                "error_code": "TIMEOUT",
                "error_message": "请求超时",
            },
        )

        session = store.get_session("Steve", "c1")
        assert session is not None
        assert session["turn_count"] == 4
        assert session["title"] == "第一句"
        assert store.get_session("Steve", "missing") is None
        assert store.get_session("", "c1") is None

        turns = store.get_session_turns("Steve", "c1")
        assert [turn["id"] for turn in turns] == ["r1", "r3", "r2", "r9"]
        assert turns[0]["run_id"] == "r1"
        assert turns[0]["output_preview"] is None
        assert turns[1]["output_preview"] == "第一次回答"
        assert turns[1]["total_tokens"] == 4
        assert turns[2]["status"] == "error"
        assert turns[2]["output_preview"] == "失败：请求超时"
        assert turns[3]["error_code"] == "TIMEOUT"
        assert turns[3]["error_message"] == "请求超时"
        assert turns[3]["output_preview"] is not None
        assert turns[3]["output_preview"].endswith("…")
        assert len(turns[3]["output_preview"]) == 501

        default_turns = store.get_session_turns("Steve", "(default)")
        assert [turn["id"] for turn in default_turns] == ["r4", "r8"]
        assert all(turn["conversation"] == "(default)" for turn in default_turns)

        # 空字符串 conversation 与 NULL 等价。
        assert [turn["id"] for turn in store.get_session_turns("Steve", "")] == [
            "r4",
            "r8",
        ]
    finally:
        store.close()


def test_list_sessions_search_matches_turn_content(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        _seed_session_requests(store)

        by_player = store.list_sessions(query="Alex")
        assert by_player["total"] == 1
        assert [item["player"] for item in by_player["items"]] == ["Alex"]

        # 命中会话内**任意一轮**的 output_text（不是标题）。
        by_output = store.list_sessions(query="失败：请求超时")
        assert by_output["total"] == 1
        assert by_output["items"][0]["player"] == "Steve"
        assert by_output["items"][0]["conversation"] == "c1"
        # 汇总是整会话的，不受搜索影响。
        assert by_output["items"][0]["turn_count"] == 3

        by_conversation = store.list_sessions(query="c-测试")
        assert [item["player"] for item in by_conversation["items"]] == ["小明"]

        by_title = store.list_sessions(query="第一句")
        assert [(item["player"], item["conversation"]) for item in by_title["items"]] == [
            ("Steve", "c1")
        ]

        # 搜索与玩家过滤是 AND 关系。
        combined = store.list_sessions(player="Steve", query="第一句")
        assert combined["total"] == 1
        assert store.list_sessions(player="Alex", query="第一句")["total"] == 0

        assert store.list_sessions(query="不存在的内容")["items"] == []
        # 空白查询等价于不搜。
        assert store.list_sessions(query="   ")["total"] == 4
    finally:
        store.close()


def test_session_summary_reports_running_count(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        # 一个还在运行的会话 + 一个已结束的会话。
        store.upsert_request(
            "run-1",
            {
                "trace_id": "t-run-1",
                "player": "Steve",
                "conversation": "c-live",
                "status": "running",
                "started_at": 100.0,
            },
        )
        store.upsert_request(
            "done-1",
            {
                "trace_id": "t-done-1",
                "player": "Alex",
                "conversation": "c-done",
                "status": "ok",
                "started_at": 200.0,
            },
        )

        listing = store.list_sessions()
        by_key = {
            (item["player"], item["conversation"]): item for item in listing["items"]
        }
        assert by_key[("Steve", "c-live")]["running_count"] == 1
        assert by_key[("Alex", "c-done")]["running_count"] == 0

        # 单会话详情与列表同源。
        assert store.get_session("Steve", "c-live")["running_count"] == 1
        assert store.get_session("Alex", "c-done")["running_count"] == 0

        # 既有键保持不变。
        assert set(by_key[("Steve", "c-live")]) == {
            "player",
            "conversation",
            "title",
            "turn_count",
            "first_activity_at",
            "last_activity_at",
            "ok_count",
            "error_count",
            "running_count",
            "input_tokens",
            "output_tokens",
        }
    finally:
        store.close()


def test_list_requests_filters_by_conversation(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        _seed_session_requests(store)
        store.upsert_request(
            "r-literal",
            {
                "trace_id": "t-literal",
                "player": "Steve",
                "conversation": "(default)",
                "status": "ok",
                "started_at": 70.0,
            },
        )

        c1 = store.list_requests(conversation="c1")
        assert [item["id"] for item in c1["items"]] == ["r2", "r3", "r1"]

        default = store.list_requests(conversation="(default)")
        assert [item["id"] for item in default["items"]] == ["r-literal", "r4"]

        assert store.list_requests(conversation="missing")["total"] == 0
        # conversation 与 player / status 组合是 AND。
        combined = store.list_requests(player="Steve", conversation="c1", status="error")
        assert [item["id"] for item in combined["items"]] == ["r2"]
    finally:
        store.close()


def test_get_span_returns_single_row(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        store.upsert_span(
            {
                "trace_id": "t",
                "span_id": "s",
                "request_id": "r",
                "parent_id": None,
                "name": "chat",
                "kind": "INTERNAL",
                "scope": "pydantic-ai",
                "operation": "chat",
                "status": "UNSET",
                "start_ns": 1,
                "end_ns": 2,
                "attributes_json": '{"gen_ai.request.model": "m"}',
                "events_json": "[]",
            }
        )
        span = store.get_span("t", "s")
        assert span is not None
        assert span["attributes"]["gen_ai.request.model"] == "m"
        assert store.get_span("t", "missing") is None
        assert store.get_span("", "s") is None
    finally:
        store.close()


def test_events_after_cursor_and_attach_spans(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        store.upsert_request("r", {"trace_id": "t"})
        store.upsert_span(
            {
                "trace_id": "t",
                "span_id": "s",
                "request_id": None,
                "parent_id": None,
                "name": "chat",
                "kind": "INTERNAL",
                "scope": "pydantic-ai",
                "operation": "chat",
                "status": "UNSET",
                "start_ns": 1,
                "end_ns": 2,
                "attributes_json": "{}",
                "events_json": "[]",
            }
        )
        assert store.get_spans("t")[0]["request_id"] is None
        store.attach_spans("r", "t")
        assert store.get_spans("t")[0]["request_id"] == "r"

        first = store.record_event("r", "request.updated", {"n": 1})
        second = store.record_event("r", "request.finished", {"n": 2})
        remaining = store.events_after(first)
        assert len(remaining) == 1
        assert remaining[0]["seq"] == second
        assert remaining[0]["request_id"] == "r"
        assert remaining[0]["type"] == "request.finished"
        assert remaining[0]["payload"] == {"n": 2}
        assert store.get_request("r")["updated_seq"] == second
    finally:
        store.close()


def test_span_export_cannot_overwrite_host_terminal_error(tmp_path: Path) -> None:
    """根 span 晚到时不得把宿主的语义错误码改写成 OTel 异常类名。"""

    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        store.upsert_request(
            "r-stop",
            {
                "trace_id": "t-stop",
                "player": "Steve",
                "conversation": "c1",
                "status": "error",
                "error_code": "CANCELLED",
                "error_message": "本次请求已取消",
            },
        )
        # BatchSpanProcessor ~250ms 后导出根 span：status 仍是 error，但带的是异常类名
        # 与未脱敏的原始消息。
        store.upsert_request(
            "r-stop",
            {
                "status": "error",
                "error_code": "asyncio.exceptions.CancelledError",
                "error_message": "raw exception text with /home/user paths",
                "ended_at": 200.0,
                "duration_ms": 1_000.0,
            },
        )

        row = store.get_request("r-stop")
        assert row["error_code"] == "CANCELLED"
        assert row["error_message"] == "本次请求已取消"
        # 终态行的其他字段照常更新。
        assert row["ended_at"] == 200.0
        assert row["duration_ms"] == 1_000.0

        # 宿主没写错误码（只有 span 报错）时，span 仍然可以写。
        store.upsert_request("r-span", {"trace_id": "t-span", "status": "running"})
        store.upsert_request(
            "r-span",
            {
                "status": "error",
                "error_code": "asyncio.exceptions.CancelledError",
                "error_message": "raw",
            },
        )
        assert store.get_request("r-span")["error_code"] == "asyncio.exceptions.CancelledError"
    finally:
        store.close()


def test_late_model_success_cannot_commit_a_failed_workspace(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        store.upsert_request("r", {"status": "error", "error_code": "FILE_CHANGED",
                                   "error_message": "src/main.ts", "ended_at": 20})
        store.upsert_request("r", {"status": "ok", "output_text": "已提交", "ended_at": 18,
                                   "trace_id": "trace", "input_tokens": 123})
        row = store.get_request("r")
        assert row and row["status"] == "error" and row["error_code"] == "FILE_CHANGED"
        assert row["output_text"] is None and row["ended_at"] == 20
        assert row["input_tokens"] == 123 and row["trace_id"] == "trace"
    finally:
        store.close()


def test_audit_scrubs_nested_credentials_without_losing_usage(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        store.record_event("r", "step.tool_finished", {
            "result": {"password": 12345, "authorization": {"value": "EXAMPLE"},
                       "token": ["EXAMPLE"], "author": "Alex", "input_tokens": 42,
                       "gen_ai.usage.details.reasoning_tokens": 5},
            "args": json.dumps({"text": "PROVIDER_API_KEY=EXAMPLE API key: EXAMPLE"}),
        })
        event = store.get_events("r")[0]["payload"]
        assert "EXAMPLE" not in str(event)
        assert json.loads(event["args"])["text"] == "PROVIDER_API_KEY=[REDACTED] API key: [REDACTED]"
        assert event["result"] == {
            "password": "[REDACTED]", "authorization": "[REDACTED]", "token": "[REDACTED]",
            "author": "Alex", "input_tokens": 42, "gen_ai.usage.details.reasoning_tokens": 5,
        }
    finally:
        store.close()


def test_legacy_audit_is_cleaned_once_before_reads(tmp_path: Path, monkeypatch) -> None:
    db = tmp_path / "audit.sqlite3"
    AuditStore(db).close()
    with sqlite3.connect(db) as conn:
        conn.execute("PRAGMA user_version=0")
        conn.execute(
            "INSERT INTO requests(id, player, input_preview, created_at, updated_at) "
            "VALUES ('r', 'Alex', '#login EXAMPLE', 1, 2)"
        )
        conn.execute(
            "INSERT INTO spans(trace_id, span_id, name, start_ns, attributes_json) "
            "VALUES ('t', 's', 'chat', 1, ?)",
            (json.dumps({"messages": json.dumps(["#登录 EXAMPLE"]), "input_tokens": 42}),),
        )
        conn.execute(
            "INSERT INTO events(request_id, type, payload_json, created_at) "
            "VALUES ('r', 'step.tool_finished', ?, 3)", (json.dumps({"api_key": "EXAMPLE"}),),
        )
    conn.close()
    AuditStore(db).close()

    def unexpected(*args, **kwargs):
        raise AssertionError("打开已升级的库或读取记录时不应脱敏")

    monkeypatch.setattr("tools.audit.store.scrub", unexpected)
    store = AuditStore(db)
    try:
        assert store.list_sessions()["items"][0]["title"] == "[REDACTED]"
        assert store.get_session_turns("Alex", None)[0]["input_preview"] == "[REDACTED]"
        assert store.list_requests()["items"][0]["updated_at"] == 2
        event = store.get_events("r")[0]
        assert store.events_after(0) == [{**event, "request_id": "r"}]
        assert event["payload"] == {"api_key": "[REDACTED]"}
        attrs = store.get_spans("t")[0]["attributes"]
        assert json.loads(attrs["messages"]) == ["[REDACTED]"]
        assert attrs["input_tokens"] == 42
    finally:
        store.close()
