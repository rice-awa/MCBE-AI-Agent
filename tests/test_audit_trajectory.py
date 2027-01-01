"""轨迹拼装：``tools/audit/trajectory.py`` 的纯函数契约。

覆盖 ``design.md`` §3 的拼装规则：part ↔ span 关联、``new_message_index`` 缺失回落、
httpx 子调用行、错误行、排序、运行中 ``t1`` 为 ``None``、无 span 的 part 用轮次
``started_at`` 兜底，以及截断导致 JSON 非法时回落到 spans-only。
"""

from __future__ import annotations

import json
from typing import Any

from tools.audit.trajectory import (
    build_trajectory,
    build_trajectory_response,
    limit_field,
    parse_messages,
    tool_channel,
    tool_status,
)

BASE_NS = 1_796_000_000_000_000_000
#: 请求 ``started_at``（秒）；压缩事件的时间戳与它同一条 epoch 标尺。
STARTED = BASE_NS / 1_000_000_000


def _ns(seconds: float) -> int:
    return BASE_NS + int(seconds * 1_000_000_000)


def _span(
    span_id: str,
    *,
    name: str,
    operation: str | None,
    start: float,
    end: float | None = None,
    parent_id: str | None = "root",
    scope: str = "pydantic-ai",
    status: str = "UNSET",
    attributes: dict[str, Any] | None = None,
    events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "trace_id": "t1",
        "span_id": span_id,
        "request_id": "req-1",
        "parent_id": parent_id,
        "name": name,
        "kind": "INTERNAL",
        "scope": scope,
        "operation": operation,
        "status": status,
        "start_ns": _ns(start),
        "end_ns": None if end is None else _ns(end),
        "attributes": attributes or {},
        "events": events or [],
    }


def _request(**overrides: Any) -> dict[str, Any]:
    base = {
        "id": "req-1",
        "trace_id": "t1",
        "status": "ok",
        "started_at": BASE_NS / 1_000_000_000,
        "ended_at": BASE_NS / 1_000_000_000 + 5,
        "input_preview": "我在哪",
        "output_text": "你在主世界。",
        "error_code": None,
        "error_message": None,
    }
    base.update(overrides)
    return base


def _root(attributes: dict[str, Any] | None = None, events: list | None = None) -> dict:
    return _span(
        "root",
        name="invoke_agent mcbe-ai-agent",
        operation="invoke_agent",
        start=0.0,
        end=5.0,
        parent_id=None,
        attributes=attributes or {},
        events=events or [],
    )


def _messages() -> list[dict[str, Any]]:
    """两轮历史 + 本轮（user → assistant thinking+tool → tool 结果 → answer）。"""

    return [
        {"role": "user", "parts": [{"type": "text", "content": "历史问题"}]},
        {"role": "assistant", "parts": [{"type": "text", "content": "历史回答"}]},
        {"role": "user", "parts": [{"type": "text", "content": "我在哪"}]},
        {
            "role": "assistant",
            "parts": [
                {"type": "thinking", "content": "先查快照"},
                {
                    "type": "tool_call",
                    "id": "call_1",
                    "name": "get_player_snapshot",
                    "arguments": "{}",
                },
            ],
        },
        {
            "role": "user",
            "parts": [
                {
                    "type": "tool_call_response",
                    "id": "call_1",
                    "name": "get_player_snapshot",
                    "result": {"status": "ok"},
                }
            ],
        },
        {"role": "assistant", "parts": [{"type": "text", "content": "你在主世界。"}]},
    ]


def _by_kind(steps: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [step for step in steps if step["kind"] == kind]


def _event(seq: int, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    """``store.get_events`` 的一行：payload 总会带 request_id（见 observability）。"""

    return {
        "seq": seq,
        "type": event_type,
        "payload": {"request_id": "req-1", **payload},
        "created_at": payload.get("t0", 0.0),
    }


def test_tool_call_part_is_joined_to_execute_tool_span() -> None:
    spans = [
        _root({"pydantic_ai.new_message_index": 2}),
        _span(
            "tool-span",
            name="execute_tool get_player_snapshot",
            operation="execute_tool",
            start=1.0,
            end=1.2,
            attributes={
                "gen_ai.tool.name": "get_player_snapshot",
                "gen_ai.tool.call.id": "call_1",
                "gen_ai.tool.call.arguments": "{}",
                "gen_ai.tool.call.result": '{"status": "ok", "target": "Steve"}',
            },
        ),
    ]

    steps = build_trajectory(_request(), spans, _messages())
    tools = _by_kind(steps, "tool")

    assert len(tools) == 1
    tool = tools[0]
    assert tool["id"] == "req-1:tool:call_1"
    assert tool["call_id"] == "call_1"
    assert tool["tool"] == "get_player_snapshot"
    assert tool["channel"] == "addon"
    assert tool["span_id"] == "tool-span"
    assert tool["parent_span_id"] == "root"
    # 时间来自 span（纳秒精度），不是轮次 started_at。
    assert tool["t0"] == _ns(1.0) / 1_000_000_000
    assert tool["t1"] == _ns(1.2) / 1_000_000_000
    assert tool["status"] == "ok"
    # tool_call_response 并入同一行，不单独成行。
    assert tool["result"] == {"status": "ok", "target": "Steve"}
    assert len(_by_kind(steps, "answer")) == 1


def test_think_block_uses_stream_event_clock() -> None:
    messages = [
        {"role": "assistant", "parts": [{"type": "thinking", "content": "想"}]},
    ]
    events = [
        _event(1, "step.think_started", {"index": 0, "t0": STARTED + 1.0}),
        _event(
            2,
            "step.think_finished",
            {
                "index": 0,
                "t0": STARTED + 1.0,
                "t1": STARTED + 2.4,
                "duration_ms": 1400,
            },
        ),
    ]

    think = _by_kind(build_trajectory(_request(), [_root({})], messages, events), "think")[0]
    assert think["t0"] == STARTED + 1.0
    assert think["t1"] == STARTED + 2.4
    assert think["status"] == "ok"


def test_think_without_finish_stays_running_while_request_runs() -> None:
    messages = [
        {"role": "assistant", "parts": [{"type": "thinking", "content": "想"}]},
    ]
    events = [_event(1, "step.think_started", {"index": 0, "t0": STARTED + 1.0})]

    think = _by_kind(
        build_trajectory(
            _request(status="running", ended_at=None),
            [_root({})],
            messages,
            events,
        ),
        "think",
    )[0]
    assert think["t0"] == STARTED + 1.0
    assert think["t1"] is None
    assert think["status"] == "running"


def test_interrupted_think_is_marked_error() -> None:
    messages = [
        {"role": "assistant", "parts": [{"type": "thinking", "content": "想"}]},
    ]
    events = [
        _event(1, "step.think_started", {"index": 0, "t0": STARTED + 1.0}),
        _event(
            2,
            "step.think_finished",
            {
                "index": 0,
                "t0": STARTED + 1.0,
                "t1": STARTED + 1.5,
                "interrupted": True,
            },
        ),
    ]

    think = _by_kind(build_trajectory(_request(), [_root({})], messages, events), "think")[0]
    assert think["t1"] == STARTED + 1.5
    assert think["status"] == "error"


def test_unfinished_think_falls_back_to_model_span_end_after_request_ends() -> None:
    messages = [
        {"role": "assistant", "parts": [{"type": "thinking", "content": "想"}]},
    ]
    spans = [
        _root({}),
        _span(
            "chat-1",
            name="chat",
            operation="chat",
            start=1.0,
            end=3.0,
            attributes={"gen_ai.request.model": "m"},
        ),
    ]
    events = [_event(1, "step.think_started", {"index": 0, "t0": STARTED + 1.0})]

    think = _by_kind(build_trajectory(_request(), spans, messages, events), "think")[0]
    assert think["t0"] == STARTED + 1.0
    assert think["t1"] == STARTED + 3.0
    assert think["status"] == "error"


def test_think_without_events_keeps_span_fallback() -> None:
    messages = [
        {"role": "assistant", "parts": [{"type": "thinking", "content": "想"}]},
    ]
    spans = [
        _root({}),
        _span(
            "chat-1",
            name="chat",
            operation="chat",
            start=1.0,
            end=3.0,
            attributes={"gen_ai.request.model": "m"},
        ),
    ]

    think = _by_kind(build_trajectory(_request(), spans, messages), "think")[0]
    # 没有 think 事件时维持旧行为：t0 取模型调用起点、t1=t0（零时长）。
    assert think["t0"] == STARTED + 1.0
    assert think["t1"] == STARTED + 1.0
    assert think["status"] == "ok"


def test_history_is_excluded_by_new_message_index() -> None:
    spans = [_root({"pydantic_ai.new_message_index": 2})]
    steps = build_trajectory(_request(), spans, _messages())

    assert [step["kind"] for step in steps] == ["user", "think", "tool", "answer"]
    assert _by_kind(steps, "user")[0]["text"] == "我在哪"
    assert _by_kind(steps, "think")[0]["text"] == "先查快照"
    assert _by_kind(steps, "think")[0]["id"] == "req-1:think:0"
    assert _by_kind(steps, "answer")[0]["text"] == "你在主世界。"
    # 历史轮次的文本不会进入本轮。
    assert all("历史" not in (step.get("text") or "") for step in steps)


def test_missing_new_message_index_treats_all_messages_as_current_turn() -> None:
    spans = [_root({})]
    response = build_trajectory_response(_request(), spans, _messages())

    assert response["has_new_message_index"] is False
    assert response["turn_count"] == 1
    user_texts = [step["text"] for step in _by_kind(response["steps"], "user")]
    # 历史 user 文本也进入本轮（无法区分），界面据此提示。
    assert user_texts == ["历史问题\n我在哪"]
    answers = _by_kind(response["steps"], "answer")
    assert [s["text"] for s in answers] == ["历史回答", "你在主世界。"]


def test_intermediate_answer_precedes_tool_and_matches_live_snapshot() -> None:
    messages = _messages()[2:]
    messages[1]["parts"].insert(1, {"type": "text", "content": "先查坐标。"})
    first = _span(
        "m1", name="chat", operation="chat", start=0, end=0.9,
        attributes={"gen_ai.output.messages": [messages[1]]},
    )
    tool = _span(
        "t1", name="snapshot", operation="execute_tool", start=1, end=2,
        attributes={"gen_ai.tool.call.id": "call_1"},
    )
    last = _span("m2", name="chat", operation="chat", start=2.1, end=3)
    steps = build_trajectory(_request(), [first, tool, last], messages)
    before, after = _by_kind(steps, "answer")
    assert before["id"] == "req-1:answer:0"
    assert before["text"] == "先查坐标。"
    assert before["parent_span_id"] == "m1"
    assert before["n"] < _by_kind(steps, "tool")[0]["n"] < after["n"]
    assert after["id"] == "req-1:answer:1"
    assert after["text"] == "你在主世界。"
    live = build_trajectory(_request(status="running", output_text=None), [first], None)
    assert _by_kind(live, "model")[0]["tool_names"] == ["get_player_snapshot"]
    [partial] = _by_kind(live, "answer")
    assert partial["id"] == before["id"]
    assert partial["text"] == before["text"]


def test_empty_failed_last_chat_preserves_verified_answer_timing_only() -> None:
    messages = _messages()[2:]
    messages[1]["parts"].insert(0, {"type": "text", "content": "先查坐标。"})
    reminder = {"role": "system", "parts": [{"type": "text", "content": "上一轮超时"}]}
    first = _span("m1", name="chat", operation="chat", start=0.1, end=1, attributes={
        "gen_ai.input.messages": [messages[0], reminder],
        "gen_ai.output.messages": json.dumps([messages[1]]),
    })
    tool = _span("t", name="snapshot", operation="execute_tool", start=1.1, end=2,
                 attributes={"gen_ai.tool.call.id": "call_1"})
    second = _span("m2", name="chat", operation="chat", start=2.1, end=3,
                   attributes={"gen_ai.output.messages": [messages[3]]})
    failed = _span("timeout", name="chat", operation="chat", start=3.1, end=4, status="ERROR",
                   attributes={"gen_ai.output.messages": '[{"role":"assistant","parts":[]}]'})
    request = _request(status="error", error_code="REQUEST_TIMEOUT", output_text=None)
    steps = build_trajectory(request, [first, tool, second, failed], messages)
    assert [s["kind"] for s in steps if s["kind"] != "think"] == [
        "user", "remind", "model", "answer", "tool", "model", "answer", "model", "error",
    ]
    before, after = _by_kind(steps, "answer")
    assert (before["t0"], before["parent_span_id"], after["t0"]) == (STARTED + 1, "m1", STARTED + 3)
    assert _by_kind(steps, "model")[-1]["status"] == "error"

    for spans in (
        [first, second, {**failed, "status": "OK"}],
        [first, second, {**failed, "attributes": second["attributes"]}],
        [first, {**second, "attributes": first["attributes"]}, failed],
        [first, {**second, "attributes": {}}, failed],
        [first, second, failed, {**failed, "span_id": "extra"}],
    ):
        answers = _by_kind(build_trajectory(request, spans, messages), "answer")
        assert all(a["t0"] == STARTED and a["parent_span_id"] is None for a in answers)


def test_answer_row_is_single_and_concatenates_text_parts() -> None:
    messages = [
        {"role": "user", "parts": [{"type": "text", "content": "问题"}]},
        {
            "role": "assistant",
            "parts": [
                {"type": "text", "content": "前半段，"},
                {"type": "text", "content": "后半段。"},
            ],
        },
    ]
    steps = build_trajectory(_request(), [_root({})], messages)

    answers = _by_kind(steps, "answer")
    assert len(answers) == 1
    assert answers[0]["id"] == "req-1:answer:0"
    assert answers[0]["text"] == "前半段，后半段。"


def test_think_rows_are_indexed_in_turn_order() -> None:
    messages = [
        {"role": "user", "parts": [{"type": "text", "content": "问题"}]},
        {"role": "assistant", "parts": [{"type": "thinking", "content": "一"}]},
        {"role": "assistant", "parts": [{"type": "thinking", "content": "二"}]},
    ]
    steps = build_trajectory(_request(), [_root({})], messages)

    assert [step["id"] for step in _by_kind(steps, "think")] == [
        "req-1:think:0",
        "req-1:think:1",
    ]


def test_system_reminder_gets_its_own_row_not_user_text() -> None:
    """``<system-reminder>`` 是独立的 system 消息，不能拼进 USER 行。"""

    reminder = "<system-reminder>\n- 上一轮对话被中断(#stop/CANCELLED)，未完成。\n</system-reminder>"
    messages = [
        {"role": "user", "parts": [{"type": "text", "content": "什么情况？"}]},
        {"role": "system", "parts": [{"type": "text", "content": reminder}]},
        {"role": "assistant", "parts": [{"type": "text", "content": "被中断了。"}]},
    ]
    steps = build_trajectory(_request(), [_root({})], messages)

    users = _by_kind(steps, "user")
    assert len(users) == 1
    assert users[0]["text"] == "什么情况？"

    reminds = _by_kind(steps, "remind")
    assert [step["text"] for step in reminds] == [reminder]
    assert reminds[0]["id"] == "req-1:remind:0"


def test_merged_legacy_abort_is_history_only_with_receipt_and_matching_input() -> None:
    marker = (
        "<turn_aborted>本轮中断（REQUEST_TIMEOUT）。未收到回执的操作结果未知，可能已部分生效。"
        "以新消息为准，新问题不要续做旧任务；续做前先核对现场，不要盲目重放。</turn_aborted>"
    )
    receipt = {"type": "tool_call_response", "id": "old", "result": {"status": "interrupted"}}
    abort = {"type": "text", "content": marker}
    current = {"type": "text", "content": "我在哪"}
    history = _messages()[:2] * 14
    root = _root({"pydantic_ai.new_message_index": 28})
    merged = {"role": "user", "parts": [receipt, abort, current]}
    messages = [*history, merged]
    chat = _span("a", name="chat", operation="chat", start=1, end=2,
                 attributes={"gen_ai.input.messages": messages})
    steps = build_trajectory(_request(), [root, chat], messages)
    assert [s["kind"] for s in steps] == ["user", "model", "answer"]
    assert steps[0]["text"] == "我在哪"
    assert steps[1]["legacy_abort_parts"] == {"28": 1}
    assert steps[1]["input_messages"][28]["parts"] == [receipt, abort, current]
    assert merged["parts"] == [receipt, abort, current]

    quoted = "<turn_aborted>玩家原文</turn_aborted>"
    for parts, preview, expected in [
        ([receipt, abort], marker, marker),
        ([abort, current], "我在哪", marker + "\n我在哪"),
        ([receipt, abort, current], "不匹配", marker + "\n我在哪"),
        ([receipt, {"type": "text", "content": quoted}, current], "我在哪", quoted + "\n我在哪"),
    ]:
        inputs = [*history, {"role": "user", "parts": parts}]
        steps = build_trajectory(_request(input_preview=preview), [root], inputs)
        assert _by_kind(steps, "user")[0]["text"] == expected


def test_request_reminders_follow_each_chat_without_replaying_history() -> None:
    messages = _messages()
    text = "<system-reminder>上一轮请求超时（REQUEST_TIMEOUT）。</system-reminder>"
    reminder = {"role": "system", "parts": [{"type": "text", "content": text}]}
    old = {"role": "system", "parts": [{"type": "text", "content": "历史提醒"}]}
    hidden = {"role": "system", "parts": [{"type": "text", "content": "不可见", "visible": False}]}
    first = [*messages[:2], old, messages[2], reminder, hidden]
    second = [*first, *messages[3:5], hidden]
    spans = [
        _root({"pydantic_ai.new_message_index": 3}),
        _span("b", name="chat", operation="chat", start=3, end=4,
              attributes={"gen_ai.input.messages": second}),
        _span("a", name="chat", operation="chat", start=1, end=2,
              attributes={"gen_ai.input.messages": json.dumps(first)}),
        _span("tool", name="execute_tool", operation="execute_tool", start=2, end=3,
              attributes={"gen_ai.tool.call.id": "call_1"}),
    ]
    root = [*messages[:2], old, *messages[2:]]
    steps = build_trajectory(_request(), spans, root)
    assert [s["kind"] for s in steps if s["kind"] != "think"] == [
        "user", "remind", "model", "tool", "model", "answer",
    ]
    assert steps[0]["text"] == "我在哪"
    assert (steps[1]["text"], steps[1]["span_id"], steps[1]["t0"]) == (text, "a", STARTED + 1)
    assert _by_kind(steps, "model")[0]["input_messages"] == first

    # 同文在新请求再次注入，应保留；同一请求与根消息重复记录只画一次。
    second.extend([reminder, reminder])
    root.insert(4, reminder)
    rows = _by_kind(build_trajectory(_request(), spans, root), "remind")
    assert [(r["span_id"], r["text"]) for r in rows] == [("a", text), ("b", text)]
    assert len({r["id"] for r in rows}) == 2


def test_request_reminder_without_root_response_skips_compaction() -> None:
    system = {"role": "system", "parts": [{"type": "text", "content": "提示"}]}
    inputs = [*_messages()[:3], system]
    spans = [
        _span("summary", name="chat", operation="chat", start=1, end=2,
              attributes={"gen_ai.input.messages": [system]}),
        _span("main", name="chat", operation="chat", start=3,
              attributes={"gen_ai.input.messages": inputs}),
    ]
    events = [
        _event(1, "step.compaction_started", {"t0": STARTED + 1}),
        _event(2, "step.compaction_finished", {"t1": STARTED + 2}),
    ]
    for root in (None, [system]):
        steps = build_trajectory(_request(status="running", output_text=None), spans, root, events)
        row, = _by_kind(steps, "remind")
        assert (row["span_id"], row["status"], row["t1"]) == ("main", "running", None)


def test_invisible_system_reminder_is_not_drawn() -> None:
    """``visible=False`` 是更早请求的残留，本次模型看不到，不画行。"""

    messages = [
        {"role": "user", "parts": [{"type": "text", "content": "问题"}]},
        {
            "role": "system",
            "parts": [{"type": "text", "content": "旧提醒", "visible": False}],
        },
        {"role": "assistant", "parts": [{"type": "text", "content": "答"}]},
    ]
    steps = build_trajectory(_request(), [_root({})], messages)

    assert _by_kind(steps, "remind") == []


def test_httpx_child_spans_become_sub_rows_under_their_tool() -> None:
    spans = [
        _root({}),
        _span(
            "tool-span",
            name="execute_tool wiki_search",
            operation="execute_tool",
            start=1.0,
            end=1.5,
            attributes={
                "gen_ai.tool.name": "wiki_search",
                "gen_ai.tool.call.id": "call_wiki",
            },
        ),
        _span(
            "http-span",
            name="GET",
            operation=None,
            start=1.1,
            end=1.4,
            parent_id="tool-span",
            scope="opentelemetry.instrumentation.httpx",
            attributes={
                "http.method": "GET",
                "http.url": "https://wiki.example/api",
                "http.status_code": 200,
            },
        ),
    ]
    steps = build_trajectory(_request(), spans, None)

    subs = _by_kind(steps, "sub")
    assert len(subs) == 1
    assert subs[0]["id"] == "req-1:sub:http-span"
    assert subs[0]["parent_span_id"] == "tool-span"
    assert subs[0]["channel"] == "http"
    assert subs[0]["args"] == {
        "http.method": "GET",
        "http.url": "https://wiki.example/api",
    }
    assert subs[0]["result"] == {"status_code": 200}
    tools = _by_kind(steps, "tool")
    assert len(tools) == 1
    assert tools[0]["channel"] == "http"


def test_http_waits_for_model_span_without_becoming_mcp() -> None:
    for url in ("https://api.deepseek.com/chat/completions", "https://wiki.example/api"):
        http = _span(
            "http", name="POST", operation=None, start=1.04, end=1.24,
            scope="opentelemetry.instrumentation.httpx", parent_id="model",
            attributes={"http.url": url},
        )
        model = _span("model", name="chat", operation="chat", start=1, end=52)
        pending, = _by_kind(build_trajectory(_request(status="running"), [http], None), "sub")
        assert pending["tool"] == "POST"
        assert pending["parent_span_id"] is None
        final, = _by_kind(build_trajectory(_request(), [http, model], None), "sub")
        assert final["id"] == pending["id"]
        assert final["parent_span_id"] == "model"


def test_command_timing_covers_full_call_even_with_shorter_span() -> None:
    spans = [_span(
        "t", name="execute_tool run_command", operation="execute_tool", start=2, end=7,
        attributes={"gen_ai.tool.call.id": "cmd", "gen_ai.tool.name": "run_command"},
    )]
    stages = {"intent": 1000, "gateway": 5000, "receipt": 3000}
    events = [_event(1, "step.tool_finished", {
        "tool": "run_command", "call_id": "cmd", "t0": 1, "t1": 10, "outcome": "failed",
        "business_status": "unknown", "call_outcome": "success", "timings_ms": stages,
        "result": {"__truncated__": True},
    })]
    tool, = _by_kind(build_trajectory(_request(), spans, None, events), "tool")
    assert (tool["t0"], tool["t1"]) == (1, 10)
    assert tool["timings_ms"] == stages and tool["business_status"] == "unknown"
    assert tool["status"] == "error" and tool["call_outcome"] == "success"


def test_tool_replay_recovers_missing_spans_and_interrupted_calls() -> None:
    events = [
        _event(1, "step.tool_started", {"tool": "execute_js", "call_id": "a", "t0": 1}),
        _event(2, "step.tool_finished", {
            "call_id": "a", "t1": 2, "outcome": "success", "result": {"ok": False},
        }),
        _event(3, "step.tool_finished", {"call_id": "b", "t0": 3, "t1": 4, "outcome": "failed"}),
        _event(4, "step.tool_started", {"tool": "execute_js", "call_id": "c", "t0": 5}),
    ]
    tools = _by_kind(build_trajectory(_request(status="running"), [], None, events), "tool")
    assert [(s["call_id"], s["status"]) for s in tools] == [
        ("a", "error"), ("b", "error"), ("c", "running")
    ]
    assert tools[0]["tool"] == "execute_js"
    assert (tools[0]["t0"], tools[0]["t1"]) == (1, 2)
    tools = _by_kind(build_trajectory(_request(status="error"), [], None, events), "tool")
    assert tools[-1]["status"] == "error" and tools[-1]["t1"] is not None
    messages = _messages()
    messages[4]["parts"][0]["result"] = {"ok": False, "status": "rejected"}
    tool, = _by_kind(build_trajectory(_request(), [], messages), "tool")
    assert tool["status"] == "error"


def test_unparented_mcp_httpx_span_ignores_shorter_parallel_js_tool() -> None:
    """MCP 请求不能按最窄时间窗挂给同时执行的本地工具。"""

    spans = [
        _root({}),
        _span(
            "tool-span",
            name="execute_tool mcp_get_symbol",
            operation="execute_tool",
            start=1.0,
            end=1.5,
            attributes={
                "gen_ai.tool.name": "mcp_get_symbol",
                "gen_ai.tool.call.id": "call_mcp",
            },
        ),
        _span(
            "js", name="execute_tool execute_js", operation="execute_tool",
            start=1.09, end=1.39, attributes={"gen_ai.tool.name": "execute_js"},
        ),
        _span(
            "http-span",
            name="POST",
            operation=None,
            start=1.1,
            end=1.4,
            parent_id="root",
            scope="opentelemetry.instrumentation.httpx",
            attributes={
                "http.method": "POST",
                "http.url": "https://sapi.dogelake.cn/mcp",
            },
        ),
    ]
    steps = build_trajectory(_request(), spans, None)

    subs = _by_kind(steps, "sub")
    assert len(subs) == 1
    assert subs[0]["id"] == "req-1:sub:http-span"
    assert subs[0]["parent_span_id"] == "tool-span"
    assert subs[0]["tool"] == "POST"
    spans.append(_span(
        "second", name="execute_tool mcp_get_symbol", operation="execute_tool",
        start=1.03, end=1.42, attributes={"gen_ai.tool.name": "mcp_get_symbol"},
    ))
    ambiguous, = _by_kind(build_trajectory(_request(), spans, None), "sub")
    assert ambiguous["parent_span_id"] is None
    assert ambiguous["tool"] == "POST"


def test_unattributed_httpx_spans_collapse_into_setup_rows_per_host() -> None:
    """无归属的 MCP 会话 / 握手请求每轮每 host 合成一条汇总行。"""

    def _http(span_id: str, host: str, start: float, end: float | None, status: str) -> dict:
        return _span(
            span_id,
            name="POST",
            operation=None,
            start=start,
            end=end,
            parent_id="root",
            scope="opentelemetry.instrumentation.httpx",
            status=status,
            attributes={
                "http.method": "POST",
                "http.url": f"https://{host}/mcp",
            },
        )

    spans = [
        _root({}),
        _http("h1", "sapi.dogelake.cn", 0.5, 0.6, "UNSET"),
        _http("h2", "sapi.dogelake.cn", 0.7, 0.8, "ERROR"),
        _http("h3", "sapi.dogelake.cn", 0.9, 0.95, "UNSET"),
        _http("h4", "wiki.example", 2.0, 2.1, "UNSET"),
        _http("h5", "wiki.example", 2.2, None, "UNSET"),
        # 没有 URL 时不猜协议。
        _span(
            "h6",
            name="POST",
            operation=None,
            start=3.0,
            end=3.1,
            parent_id="root",
            scope="opentelemetry.instrumentation.httpx",
        ),
    ]
    steps = build_trajectory(_request(), spans, None)

    subs = {step["id"]: step for step in _by_kind(steps, "sub")}
    assert set(subs) == {
        "req-1:sub:setup:sapi.dogelake.cn",
        "req-1:sub:setup:wiki.example",
        "req-1:sub:h6",
    }

    sapi = subs["req-1:sub:setup:sapi.dogelake.cn"]
    assert sapi["tool"] == "MCP 会话"
    assert sapi["args"] == {"host": "sapi.dogelake.cn", "requests": 3}
    assert sapi["result"] is None
    assert sapi["status"] == "error"
    assert sapi["span_id"] is None
    assert sapi["parent_span_id"] is None
    assert sapi["t0"] == BASE_NS / 1_000_000_000 + 0.5
    assert sapi["t1"] == BASE_NS / 1_000_000_000 + 0.95

    wiki = subs["req-1:sub:setup:wiki.example"]
    assert wiki["args"] == {"host": "wiki.example", "requests": 2}
    # 组内有未结束请求：``t1`` 为 ``None``，状态取最坏的 ``running``。
    assert wiki["t1"] is None
    assert wiki["status"] == "running"

    unknown = subs["req-1:sub:h6"]
    assert unknown["tool"] == "POST"
    assert unknown["status"] == "ok"


def test_error_row_is_appended_with_code_message_and_stack() -> None:
    spans = [
        _root(
            {},
            events=[
                {
                    "name": "exception",
                    "attributes": {
                        "exception.type": "RuntimeError",
                        "exception.message": "boom",
                        "exception.stacktrace": "Traceback ...\n  at run",
                    },
                }
            ],
        )
    ]
    request = _request(
        status="error",
        error_code="USAGE_LIMIT",
        error_message="超过限制",
        ended_at=BASE_NS / 1_000_000_000 + 9,
    )

    steps = build_trajectory(request, spans, _messages())
    errors = _by_kind(steps, "error")

    assert len(errors) == 1
    assert errors[0]["id"] == "req-1:error:0"
    assert errors[0]["status"] == "error"
    assert errors[0]["code"] == "USAGE_LIMIT"
    assert errors[0]["message"] == "超过限制"
    assert errors[0]["stack"] == "Traceback ...\n  at run"
    # 错误行排在最后。
    assert steps[-1]["kind"] == "error"
    assert steps[-1]["t0"] == BASE_NS / 1_000_000_000 + 9


def test_steps_are_sorted_by_t0_then_kind_priority() -> None:
    spans = [
        _root({}),
        _span("chat-1", name="chat m", operation="chat", start=1.0, end=1.5),
        _span(
            "tool-1",
            name="execute_tool run_command",
            operation="execute_tool",
            start=1.0,
            end=1.2,
            attributes={
                "gen_ai.tool.name": "run_command",
                "gen_ai.tool.call.id": "call_1",
            },
        ),
        _span(
            "sub-1",
            name="POST",
            operation=None,
            start=1.0,
            end=1.1,
            parent_id="tool-1",
            scope="opentelemetry.instrumentation.httpx",
        ),
    ]
    messages = [
        {"role": "user", "parts": [{"type": "text", "content": "问题"}]},
        {"role": "assistant", "parts": [{"type": "thinking", "content": "想"}]},
    ]
    steps = build_trajectory(_request(), spans, messages)

    kinds = [step["kind"] for step in steps]
    # user(轮次起点) < think/model/tool/sub（同为 1.0s，按 kind 优先级）< answer
    assert kinds == ["user", "think", "model", "tool", "sub", "answer"]
    assert [step["n"] for step in steps] == [1, 2, 3, 4, 5, 6]
    assert all(step["turn"] == 1 for step in steps)


def test_running_span_keeps_t1_none() -> None:
    spans = [
        _root({}),
        _span(
            "tool-live",
            name="execute_tool run_command",
            operation="execute_tool",
            start=1.0,
            end=None,
            attributes={
                "gen_ai.tool.name": "run_command",
                "gen_ai.tool.call.id": "call_live",
                "gen_ai.tool.call.arguments": '{"command": "time set day"}',
            },
        ),
        _span("chat-live", name="chat m", operation="chat", start=0.5, end=None),
    ]
    steps = build_trajectory(_request(status="running"), spans, None)

    tool = _by_kind(steps, "tool")[0]
    assert tool["status"] == "running"
    assert tool["t1"] is None
    assert tool["t0"] == _ns(1.0) / 1_000_000_000
    model = _by_kind(steps, "model")[0]
    assert model["status"] == "running"
    assert model["t1"] is None


def test_part_without_span_falls_back_to_turn_started_at() -> None:
    started = BASE_NS / 1_000_000_000
    steps = build_trajectory(_request(), [_root({})], _messages())

    tool = _by_kind(steps, "tool")[0]
    assert tool["span_id"] is None
    assert tool["t0"] == started
    assert tool["t1"] == started
    assert tool["status"] == "ok"
    # message part 里的结果仍然可见。
    assert tool["result"] == {"status": "ok"}


def test_running_request_without_span_keeps_t1_none() -> None:
    steps = build_trajectory(_request(status="running"), [_root({})], _messages())

    tool = _by_kind(steps, "tool")[0]
    assert tool["status"] == "running"
    assert tool["t1"] is None


def test_truncated_messages_fall_back_to_spans_only() -> None:
    spans = [
        _root({"pydantic_ai.new_message_index": 0}),
        _span("chat-1", name="chat m", operation="chat", start=0.5, end=1.0),
        _span(
            "tool-1",
            name="execute_tool run_command",
            operation="execute_tool",
            start=1.0,
            end=1.2,
            attributes={
                "gen_ai.tool.name": "run_command",
                "gen_ai.tool.call.id": "call_1",
            },
        ),
    ]
    truncated = '[{"role": "user", "parts": [{"type": "text", "content": "我在哪…[truncated]'

    assert parse_messages(truncated) is None
    steps = build_trajectory(_request(), spans, truncated)

    # 不是空轨迹：span 行仍然产出，user / answer 从请求行兜底。
    assert [step["kind"] for step in steps] == ["user", "model", "tool", "answer"]
    assert _by_kind(steps, "user")[0]["text"] == "我在哪"
    assert _by_kind(steps, "answer")[0]["text"] == "你在主世界。"
    assert _by_kind(steps, "tool")[0]["call_id"] == "call_1"


def test_model_input_reported_distinguishes_zero_from_missing_or_invalid() -> None:
    spans = [
        _span(
            f"chat-{i}", name="chat", operation="chat", start=i, end=i + 0.5,
            attributes={"gen_ai.usage.output_tokens": 2, **usage},
        )
        for i, usage in enumerate([
            {}, {"gen_ai.usage.input_tokens": "invalid"}, {"gen_ai.usage.input_tokens": 0},
            {"gen_ai.usage.input_tokens": "42725"},
        ])
    ]
    models = _by_kind(build_trajectory(_request(), spans, None), "model")
    assert [(step["input_reported"], step["tokens"]["in"]) for step in models] == [
        (False, 0), (False, 0), (True, 0), (True, 42725),
    ]


def test_model_row_distinguishes_missing_reasoning_from_zero() -> None:
    spans = [
        _span(
            f"chat-{index}",
            name="chat test",
            operation="chat",
            start=index,
            end=index + 1,
            attributes={"gen_ai.usage.input_tokens": 1, **usage},
        )
        for index, usage in enumerate([{}, {"gen_ai.usage.details.reasoning_tokens": 0}])
    ]
    missing, zero = _by_kind(build_trajectory(_request(), spans, None), "model")
    assert missing["tokens"]["reasoning"] is None
    assert zero["tokens"]["reasoning"] == 0


def test_model_row_carries_ttft_tokens_cost_finish_and_tool_names() -> None:
    spans = [
        _root({}),
        _span(
            "chat-1",
            name="chat deepseek",
            operation="chat",
            start=0.5,
            end=2.0,
            attributes={
                "gen_ai.request.model": "deepseek-v4-flash",
                "gen_ai.provider.name": "deepseek",
                "gen_ai.client.operation.time_to_first_chunk": 0.42,
                "gen_ai.usage.input_tokens": 100,
                "gen_ai.usage.output_tokens": 20,
                "gen_ai.usage.details.reasoning_tokens": 7,
                "gen_ai.usage.cache_creation.input_tokens": 0,
                "gen_ai.usage.details.cache_read_tokens": 64,
                "operation.cost": 0.001,
                "gen_ai.response.finish_reasons": ["tool_call"],
                "gen_ai.response.id": "resp-1",
            },
        ),
        _span("chat-2", name="chat deepseek", operation="chat", start=2.0, end=3.0),
    ]
    messages = [
        {"role": "user", "parts": [{"type": "text", "content": "我在哪"}]},
        {
            "role": "assistant",
            "parts": [
                {
                    "type": "tool_call",
                    "id": "call_1",
                    "name": "get_player_snapshot",
                    "arguments": "{}",
                }
            ],
        },
        {
            "role": "user",
            "parts": [
                {
                    "type": "tool_call_response",
                    "id": "call_1",
                    "name": "get_player_snapshot",
                    "result": {"status": "ok"},
                }
            ],
        },
        {"role": "assistant", "parts": [{"type": "text", "content": "你在主世界。"}]},
    ]
    steps = build_trajectory(_request(), spans, messages)

    first, second = _by_kind(steps, "model")
    assert first["id"] == "req-1:model:chat-1"
    assert first["model"] == "deepseek-v4-flash"
    assert first["provider"] == "deepseek"
    assert first["ttft"] == 0.42
    assert first["tokens"] == {
        "in": 100,
        "out": 20,
        "reasoning": 7,
        "cache_read_tokens": 64,
        "cache_write_tokens": 0,
    }
    assert first["cost"] == 0.001
    assert first["finish"] == "tool_call"
    assert first["response_id"] == "resp-1"
    # 本次模型调用决定调用的工具名来自对齐的 assistant 消息。
    assert first["tool_names"] == ["get_player_snapshot"]
    assert second["tool_names"] == []
    assert second["ttft"] is None
    assert second["tokens"] is None


def test_model_row_exposes_real_request_and_response_attributes() -> None:
    spans = [
        _root({}),
        _span(
            "chat-1",
            name="chat deepseek",
            operation="chat",
            start=0.5,
            end=2.0,
            attributes={
                "gen_ai.tool.definitions": json.dumps(
                    [{"type": "function", "name": "run_command"}]
                ),
                "model_request_parameters": json.dumps({"tool_choice": "required"}),
                "gen_ai.input.messages": json.dumps(
                    [{"role": "user", "parts": [{"type": "text", "content": "我在哪"}]}]
                ),
                "gen_ai.output.messages": json.dumps(
                    [{"role": "assistant", "parts": [{"type": "text", "content": "在"}]}]
                ),
                "gen_ai.system_instructions": json.dumps(
                    [{"type": "text", "content": "你是助手。"}]
                ),
            },
        ),
        # 属性缺失的字段必须省略，而不是给假数据。
        _span("chat-2", name="chat deepseek", operation="chat", start=2.0, end=3.0),
    ]
    steps = build_trajectory(_request(), spans, None)

    first, second = _by_kind(steps, "model")
    assert first["tools"] == [{"type": "function", "name": "run_command"}]
    assert first["request_params"] == {"tool_choice": "required"}
    assert first["input_messages"][0]["role"] == "user"
    assert first["output_messages"][0]["role"] == "assistant"
    assert first["system_instructions"] == [{"type": "text", "content": "你是助手。"}]
    for field in (
        "tools",
        "request_params",
        "input_messages",
        "output_messages",
        "system_instructions",
    ):
        assert field not in second


def test_model_payload_fields_are_truncated_per_field() -> None:
    long_text = "x" * 5_000
    spans = [
        _root({}),
        _span(
            "chat-1",
            name="chat deepseek",
            operation="chat",
            start=0.5,
            end=2.0,
            attributes={
                # 解析失败的属性按原始字符串给，仍然字段级限长。
                "gen_ai.system_instructions": long_text,
                "gen_ai.input.messages": json.dumps(
                    [{"role": "user", "content": str(index)} for index in range(60)]
                ),
            },
        ),
    ]
    steps = build_trajectory(_request(), spans, None)
    model = _by_kind(steps, "model")[0]

    instructions = model["system_instructions"]
    assert instructions["__truncated__"] is True
    assert instructions["size"] == 5_000
    assert len(instructions["preview"]) == 4_000

    messages = model["input_messages"]
    assert len(messages) == 51
    assert messages[-1] == {"__truncated__": True, "omitted": 10}
    # 结果仍然可解析（不是切序列化后的 JSON）。
    json.dumps(model)


def test_limit_field_walks_nested_structures() -> None:
    limited = limit_field(
        {
            "long": "y" * 4_001,
            "list": list(range(51)),
            "nested": {"deep": "z" * 4_001},
            "number": 3,
        }
    )
    assert limited["long"]["__truncated__"] is True
    assert limited["long"]["size"] == 4_001
    assert limited["list"][-1] == {"__truncated__": True, "omitted": 1}
    assert limited["nested"]["deep"]["size"] == 4_001
    assert limited["number"] == 3
    assert limit_field("short") == "short"


def test_structured_tool_failure_is_reported_as_error() -> None:
    spans = [
        _root({}),
        _span(
            "tool-1",
            name="execute_tool run_command",
            operation="execute_tool",
            start=1.0,
            end=1.2,
            status="OK",
            attributes={
                "gen_ai.tool.name": "run_command",
                "gen_ai.tool.call.id": "call_1",
                "gen_ai.tool.call.result": '{"ok": false, "status": "failed"}',
            },
        ),
    ]
    steps = build_trajectory(_request(), spans, None)

    assert _by_kind(steps, "tool")[0]["status"] == "error"


def test_tool_status_and_channel_helpers() -> None:
    # ``ok`` 是成败权威：``status`` 只是工具自定义状态字，不参与判定。
    assert tool_status("OK", {"ok": True, "status": "executed"}) == "OK"
    assert tool_status("OK", {"ok": False, "status": "rejected"}) == "ERROR"
    assert tool_status("OK", {"ok": False}) == "ERROR"
    # 没有 ``ok`` 的旧形状 / 文本结果仍按 ``status`` 兜底。
    assert tool_status("OK", {"status": "failed"}) == "ERROR"
    assert tool_status("OK", {"status": "ok"}) == "OK"
    assert tool_status("ERROR", None) == "ERROR"

    assert tool_channel("run_command", {"executor": "addon"}, None) == "addon"
    assert tool_channel("run_command", None, {"executor": "server"}) == "server"
    assert tool_channel("wiki_get_page", None, None) == "http"
    assert tool_channel("find_entities", None, None) == "addon"
    assert tool_channel("mcp_search_docs", None, None) == "mcp"
    assert tool_channel("mcp_get_symbol", None, {"ok": True}) == "mcp"
    assert tool_channel("unknown_tool", None, None) is None


def test_compaction_finished_event_produces_compact_step() -> None:
    events = [
        _event(
            1,
            "step.compaction_started",
            {
                "t0": STARTED + 1.0,
                # kept_turns 现在由 finished 事件携带（started 只报阈值口径）。
                "threshold": 50_000,
                "from_turns": 9,
                "provider": "main",
                "model": "deepseek-v4-flash",
            },
        ),
        _event(
            2,
            "step.compaction_finished",
            {
                "t0": STARTED + 1.0,
                "t1": STARTED + 2.5,
                "duration_ms": 1500,
                "summary_chars": 320,
                "kept_turns": 3,
                "kept_messages": 12,
                "covered_turns": 6,
                "usage": {"in": 800, "out": 120},
                "ok": True,
            },
        ),
    ]

    steps = build_trajectory(_request(), [_root({})], _messages(), events)
    compacts = _by_kind(steps, "compact")

    assert len(compacts) == 1
    step = compacts[0]
    assert step["id"] == "req-1:compact:0"
    assert step["kind"] == "compact"
    assert step["status"] == "ok"
    assert step["t0"] == STARTED + 1.0
    assert step["t1"] == STARTED + 2.5
    assert step["turn"] == 1
    # 与其它 kind 相同的骨架字段：没有 span 时显式给 null。
    assert step["span_id"] is None
    assert step["parent_span_id"] is None
    assert step["from_turns"] == 9
    assert step["kept_turns"] == 3
    assert step["provider"] == "main"
    assert step["model"] == "deepseek-v4-flash"
    assert step["summary_chars"] == 320
    assert step["kept_messages"] == 12
    assert step["covered_turns"] == 6
    assert step["usage"] == {"in": 800, "out": 120}
    assert step["duration_ms"] == 1500
    # 事件没带摘要正文：退化为可读统计概述，不编造正文。
    assert step["text"] == "摘要 320 字符，保留 12 条消息，覆盖 6 轮"
    # 时间取事件而不是轮次 started_at：compact 排在轮次内容之后。
    kinds = [item["kind"] for item in steps]
    assert kinds.index("compact") > kinds.index("answer")


def test_compaction_summary_text_is_used_when_present() -> None:
    events = [
        _event(
            1,
            "step.compaction_started",
            {"t0": STARTED + 1.0, "kept_turns": 2, "from_turns": 8},
        ),
        _event(
            2,
            "step.compaction_finished",
            {"t0": STARTED + 1.0, "t1": STARTED + 2.0, "summary": "用户询问了位置……"},
        ),
    ]

    step = _by_kind(build_trajectory(_request(), [], None, events), "compact")[0]
    assert step["text"] == "用户询问了位置……"


def test_compaction_failure_becomes_error_compact_step() -> None:
    events = [
        _event(
            1,
            "step.compaction_started",
            {"t0": STARTED + 1.0, "kept_turns": 4, "from_turns": 8},
        ),
        _event(
            2,
            "step.compaction_failed",
            {
                "t0": STARTED + 1.0,
                "t1": STARTED + 1.4,
                "duration_ms": 400,
                "code": "TimeoutError",
                "message": "摘要超时",
                "fallback": "trim",
            },
        ),
    ]

    step = _by_kind(build_trajectory(_request(), [], None, events), "compact")[0]
    assert step["status"] == "error"
    assert step["t0"] == STARTED + 1.0
    assert step["t1"] == STARTED + 1.4
    assert step["code"] == "TimeoutError"
    assert step["message"] == "摘要超时"
    assert step["fallback"] == "trim"
    assert step["duration_ms"] == 400
    # 失败原因只在 code / message，不把它伪造成摘要正文。
    assert step["text"] is None


def test_compaction_started_without_terminal_stays_running() -> None:
    events = [
        _event(
            1,
            "step.compaction_started",
            {"t0": STARTED + 1.0, "kept_turns": 5, "from_turns": 10},
        )
    ]

    step = _by_kind(
        build_trajectory(_request(status="running"), [_root({})], None, events),
        "compact",
    )[0]
    assert step["status"] == "running"
    assert step["t1"] is None
    assert step["from_turns"] == 10
    assert step["kept_turns"] == 5


def test_compaction_terminal_without_started_still_yields_step() -> None:
    events = [
        _event(
            1,
            "step.compaction_failed",
            {
                "t0": STARTED + 2.0,
                "t1": STARTED + 2.1,
                "code": "RuntimeError",
                "message": "boom",
                "fallback": "trim",
            },
        )
    ]

    step = _by_kind(build_trajectory(_request(), [], None, events), "compact")[0]
    assert step["id"] == "req-1:compact:0"
    assert step["status"] == "error"
    # 没有 started 时用收尾事件的 t0。
    assert step["t0"] == STARTED + 2.0
    assert step["t1"] == STARTED + 2.1


def test_compaction_step_requires_compaction_events() -> None:
    # events 缺省 → 旧行为，不产生 compact 行。
    assert _by_kind(build_trajectory(_request(), [_root({})], _messages()), "compact") == []
    # 其它 step.* 事件不会误生成 compact 行。
    events = [
        _event(
            1,
            "step.tool_started",
            {"t0": STARTED + 1.0, "tool": "run_command", "call_id": "call_1"},
        ),
        _event(2, "step.text", {"kind": "text", "index": 0, "delta": "x"}),
    ]
    assert _by_kind(build_trajectory(_request(), [_root({})], _messages(), events), "compact") == []


def test_compact_signature_does_not_change_without_events() -> None:
    """只有新增可选参数：省略 / 显式 None 与旧调用完全等价。"""

    spans = [_root({"pydantic_ai.new_message_index": 2})]
    omitted = build_trajectory(_request(), spans, _messages())
    explicit = build_trajectory(_request(), spans, _messages(), None)
    assert omitted == explicit


def test_compact_sorts_after_error_on_same_t0() -> None:
    request = _request(
        status="error",
        error_code="UPSTREAM",
        error_message="boom",
        ended_at=STARTED + 2.0,
    )
    events = [
        _event(
            1,
            "step.compaction_finished",
            {"t0": STARTED + 2.0, "t1": STARTED + 2.5, "summary_chars": 5},
        )
    ]

    kinds = [step["kind"] for step in build_trajectory(request, [], None, events)]
    assert kinds.index("error") < kinds.index("compact")
    assert kinds[-2:] == ["error", "compact"]


def test_multiple_compaction_cycles_get_indexed_ids() -> None:
    events = [
        _event(1, "step.compaction_started", {"t0": STARTED + 1.0}),
        _event(
            2,
            "step.compaction_finished",
            {"t0": STARTED + 1.0, "t1": STARTED + 1.5},
        ),
        _event(3, "step.compaction_started", {"t0": STARTED + 3.0}),
        _event(
            4,
            "step.compaction_failed",
            {"t0": STARTED + 3.0, "t1": STARTED + 3.2, "code": "X"},
        ),
    ]

    compacts = _by_kind(build_trajectory(_request(), [], None, events), "compact")
    assert [step["id"] for step in compacts] == ["req-1:compact:0", "req-1:compact:1"]
    assert [step["status"] for step in compacts] == ["ok", "error"]


def test_trajectory_response_forwards_events() -> None:
    events = [
        _event(
            1,
            "step.compaction_finished",
            {"t0": STARTED + 1.0, "t1": STARTED + 2.0, "summary_chars": 10},
        )
    ]

    response = build_trajectory_response(_request(), [_root({})], None, events)
    compacts = _by_kind(response["steps"], "compact")
    assert len(compacts) == 1
    assert compacts[0]["id"] == "req-1:compact:0"


def test_empty_request_yields_no_steps() -> None:
    assert build_trajectory({}, [], None) == []
    response = build_trajectory_response({}, [], None)
    assert response == {"steps": [], "turn_count": 1, "has_new_message_index": False}


def test_steer_keeps_distinct_live_and_replayed_user_rows() -> None:
    events = [
        {
            "type": "step.steered",
            "created_at": STARTED + i,
            "payload": {"enqueue_id": str(i), "text": text, "text_chars": len(text)},
        }
        for i, text in enumerate(["", "跟随玩家", "跟随玩家"], 1)
    ]
    request = _request(input_preview="开始")
    messages = [
        {"role": "user", "parts": [{"type": "text", "content": text}]}
        for text in ["开始", "跟随玩家", "跟随玩家"]
    ]
    for history in (None, messages):
        rows = _by_kind(build_trajectory(request, [], history, events), "user")
        assert [r["text"] for r in rows] == ["开始", "跟随玩家", "跟随玩家"]
        assert [r["id"] for r in rows] == ["req-1:user:0", "req-1:user:2", "req-1:user:3"]
        assert rows[1]["t0"] == rows[1]["t1"] == STARTED + 2


def test_legacy_steer_uses_current_turn_text_only() -> None:
    messages = _messages()
    messages.insert(-1, {"role": "user", "parts": [{"type": "text", "content": "只说坐标"}]})
    events = [{
        "type": "step.steered",
        "created_at": STARTED + 2,
        "payload": {"enqueue_id": "extra", "text_chars": 4},
    }]
    spans = [_root({"pydantic_ai.new_message_index": 2})]
    rows = _by_kind(build_trajectory(_request(), spans, messages, events), "user")
    assert [r["text"] for r in rows] == ["我在哪", "只说坐标"]
    assert rows[1]["t0"] == STARTED + 2


def test_late_script_fault_is_an_independent_trajectory_step() -> None:
    from tools.audit.trajectory import build_trajectory

    request = {"id": "publish", "status": "incomplete", "started_at": 10.0,
               "ended_at": 11.0, "output_text": "已登记"}
    fault = {"feedback_id": "f1", "origin_request_id": "publish", "target": "world",
             "deployment_id": "court", "version": 2, "execution_id": "e2", "instance_id": "i2",
             "name": "TypeError", "message": "落点无效", "phase": "interval", "schedule_key": "ball",
             "file": "src/pong.ts", "line": 58, "column": 30, "occurrences": 3,
             "faulted_task_stopped": True, "status": "received"}
    events = [
        {"type": "request.finished", "created_at": 11.0, "payload": {}},
        {"type": "script.runtime_error", "seq": 4, "created_at": 20.0, "payload": fault},
        {"type": "step.script_feedback", "seq": 7, "created_at": 30.0,
         "request_id": "consumer", "payload": {"origin_request_id": "publish", "feedback_id": "f1", "status": "delivered"}},
    ]
    steps = build_trajectory(request, [], None, events)
    script = next(step for step in steps if step["kind"] == "script")
    assert script["id"] == "publish:script:4" and script["kind"] == "script"
    assert script["status"] == "error" and script["t0"] == script["t1"] == 20
    assert script["script"]["location"] == "src/pong.ts:58:30"
    assert script["script"]["occurrences"] == 3
    assert script["script"]["status"] == "delivered"
    assert script["script"]["consumer_request_id"] == "consumer"


def test_parallel_receipts_use_only_later_chat_inputs() -> None:
    name = "list_js_deployments"
    calls = [{"type": "tool_call", "name": name, "id": key} for key in ("a", "b")]
    assistant = {"role": "assistant", "parts": calls}
    returns = [{"type": "tool_call_response", "name": name, "id": key,
                "result": {"size": n}} for n, key in enumerate(("b", "a"))]
    raw = {"message": "hits 是事件派发数", "size": 1}
    tools = [_span(key, name=name, operation="execute_tool", start=2, end=3,
                   attributes={"gen_ai.tool.name": name, "gen_ai.tool.call.id": key,
                               "gen_ai.tool.call.result": raw}) for key in ("a", "b")]
    first = _span("first", name="chat", operation="chat", start=0, end=1,
                  attributes={"gen_ai.output.messages": [assistant]})
    retry = _span("retry", name="chat", operation="chat", start=3, end=4, status="ERROR")
    last = _span("last", name="chat", operation="chat", start=4, end=5, attributes={
        "gen_ai.input.messages": [assistant, {"role": "user", "parts": returns}],
    })
    ready = {"version": "MCBEWS/2", "features": ["stream/1"]}
    pending = build_trajectory(_request(status="running"), [first, *tools], [],
                               [_event(1, "step.bridge_ready", ready)])
    assert all(s["bridge_ready"] == ready for s in _by_kind(pending, "tool"))
    assert _by_kind(pending, "tool")[0]["model_source"] == "pending"
    cancelled = build_trajectory(_request(status="error"), [first, *tools], [])
    assert _by_kind(cancelled, "tool")[0]["model_source"] == "missing"
    spans = [last, retry, *tools, first]
    a, b = _by_kind(build_trajectory(_request(), spans, []), "tool")
    assert a["model_result"] == {"size": 1} and b["model_result"] == {"size": 0}
    assert a["model_spans"] == ["last"] and a["result"] == raw
    events = [_event(1, "step.compaction_started", {"t0": STARTED + 4}),
              _event(2, "step.compaction_finished", {"t1": STARTED + 5})]
    assert _by_kind(build_trajectory(_request(), spans, [], events), "tool")[0]["model_source"] == "missing"
    calls.append(calls[0])
    assert _by_kind(build_trajectory(_request(), spans, []), "tool")[0]["model_source"] == "ambiguous"


def test_duplicate_call_ids_keep_each_execution_without_mixing_events() -> None:
    spans = [_span(f"s{i}", name="execute_tool run_workspace", operation="execute_tool",
                   start=i, end=i + 1, attributes={
                       "gen_ai.tool.name": "run_workspace", "gen_ai.tool.call.id": "same",
                       "gen_ai.tool.call.arguments": {"entry": str(i)},
                       "gen_ai.tool.call.result": {"ok": True, "version": i},
                   }) for i in (1, 2)]
    events = [_event(1, "step.tool_finished", {"call_id": "same", "timings_ms": {"gateway": 5},
                                              "outcome": "failed", "t0": 99, "t1": 100})]
    rows = _by_kind(build_trajectory(_request(), spans, [], events), "tool")
    assert [row["span_id"] for row in rows] == ["s1", "s2"]
    assert len({row["id"] for row in rows}) == 2
    for i, row in enumerate(rows, 1):
        assert row["call_id"] == "same" and row["model_source"] == "ambiguous"
        assert row["args"]["entry"] == str(i) and row["result"]["version"] == i
        assert row["timings_ms"] is None and row["status"] == "ok" and row["t0"] == STARTED + i


def test_mixed_user_parts_keep_every_player_fragment_when_injection_present() -> None:
    prompt = "<system><system-reminder>引用</system-reminder></system>"
    messages = [{"role": "user", "parts": [
        {"type": "text", "content": prompt}, {"type": "text", "content": prompt},
        {"type": "text", "content": "第二段"}, {"type": "text", "content": "不可见", "visible": False},
    ]}]
    marks = {"count": 4, "turn": 0, "items": [
        {"first": 1, "last": 1, "kind": "reminder", "scope": "request", "current": True},
        {"first": 3, "last": 3, "kind": "budget", "scope": "request", "current": True},
    ]}
    chat = _span("chat", operation="chat", name="chat", start=1, end=2,
                 attributes={"gen_ai.input.messages": messages}, events=[{
                     "name": "mcbe.context", "attributes": {"positions": json.dumps(marks)},
                 }])
    rows = build_trajectory(_request(), [chat], messages)
    assert [row["text"] for row in _by_kind(rows, "user")] == [f"{prompt}\n第二段"]
    row, = _by_kind(rows, "remind")
    assert row["injection"]["part"] == 1 and row["text"] == prompt
    chat["attributes"].clear()
    cancelled = build_trajectory(_request(status="error"), [chat], messages)
    assert not _by_kind(cancelled, "remind")
