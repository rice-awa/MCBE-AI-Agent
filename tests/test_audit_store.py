"""审计存储：持久化、筛选分页、事件游标。"""

from __future__ import annotations

from pathlib import Path

from tools.audit.store import AuditStore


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
