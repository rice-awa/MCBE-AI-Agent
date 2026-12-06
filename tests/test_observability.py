"""Logfire 接入配置测试：本地审计默认开启、无 token 可启动、日志转发过滤。"""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from config import observability
from config.settings import LogfireConfig, Settings
from tools.audit.store import AuditStore


@pytest.fixture(autouse=True)
def _isolate_observability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """每个用例独立：不读取仓库里的 .env，并恢复 root handlers。"""

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LOGFIRE_TOKEN", raising=False)
    monkeypatch.delenv("MCBE_AUDIT_DB", raising=False)
    monkeypatch.setattr(observability, "_configured", False)
    monkeypatch.setattr(observability, "_audit_store", None)
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    yield
    root.handlers = saved_handlers


def _fake_logfire() -> MagicMock:
    fake = MagicMock()
    fake.AdvancedOptions.side_effect = lambda **kwargs: ("advanced", kwargs)
    return fake


def test_logfire_defaults_are_privacy_first() -> None:
    cfg = LogfireConfig()

    assert cfg.enabled is True
    assert cfg.send_to_logfire == "if-token-present"
    assert cfg.send_logs is True
    assert cfg.capture_content is False
    assert cfg.capture_http_bodies is False
    assert cfg.console is False
    assert cfg.audit_db == "data/audit.sqlite3"


def test_setup_logfire_is_noop_when_disabled_and_audit_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _fake_logfire()
    monkeypatch.setattr(observability, "logfire", fake)

    configured = observability.setup_logfire(
        Settings(logfire=LogfireConfig(enabled=False, audit_db=None))
    )

    assert configured is False
    fake.configure.assert_not_called()
    fake.instrument_pydantic_ai.assert_not_called()


def test_setup_logfire_without_audit_keeps_content_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _fake_logfire()
    monkeypatch.setattr(observability, "logfire", fake)
    monkeypatch.setenv("LOGFIRE_TOKEN", "test-token")

    configured = observability.setup_logfire(
        Settings(logfire=LogfireConfig(audit_db=None))
    )

    assert configured is True
    fake.configure.assert_called_once()
    kwargs = fake.configure.call_args.kwargs
    assert kwargs["token"] == "test-token"
    assert kwargs["service_name"] == "mcbe-ai-agent"
    assert kwargs["environment"] == "production"
    assert kwargs["send_to_logfire"] == "if-token-present"
    assert kwargs["console"] is False
    assert kwargs["advanced"] is None
    assert kwargs["additional_span_processors"] is None

    fake.instrument_pydantic_ai.assert_called_once_with(
        include_content=False,
        include_binary_content=False,
    )
    fake.instrument_httpx.assert_called_once_with(
        capture_headers=False,
        capture_request_body=False,
        capture_response_body=False,
    )


def test_setup_logfire_enables_local_audit_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _fake_logfire()
    monkeypatch.setattr(observability, "logfire", fake)

    observability.setup_logfire(Settings())

    processors = fake.configure.call_args.kwargs["additional_span_processors"]
    assert processors is not None and len(processors) == 1
    assert observability._audit_store is not None
    assert Path(observability._audit_store.path).name == "audit.sqlite3"
    assert fake.instrument_pydantic_ai.call_args.kwargs["include_content"] is True


def test_setup_logfire_env_override_wins(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = _fake_logfire()
    monkeypatch.setattr(observability, "logfire", fake)
    override = tmp_path / "override.sqlite3"
    monkeypatch.setenv("MCBE_AUDIT_DB", str(override))

    observability.setup_logfire(Settings())

    assert Path(observability._audit_store.path) == override


def test_setup_logfire_blank_env_disables_audit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _fake_logfire()
    monkeypatch.setattr(observability, "logfire", fake)
    monkeypatch.setenv("MCBE_AUDIT_DB", "   ")

    assert observability.setup_logfire(Settings()) is True
    assert fake.configure.call_args.kwargs["additional_span_processors"] is None
    assert observability._audit_store is None
    assert fake.instrument_pydantic_ai.call_args.kwargs["include_content"] is False


def test_setup_logfire_runs_local_audit_even_when_logfire_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _fake_logfire()
    monkeypatch.setattr(observability, "logfire", fake)

    assert observability.setup_logfire(
        Settings(logfire=LogfireConfig(enabled=False))
    ) is True
    assert fake.configure.call_args.kwargs["send_to_logfire"] is False
    assert fake.configure.call_args.kwargs["additional_span_processors"]


def test_setup_logfire_uses_development_and_self_hosted_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _fake_logfire()
    monkeypatch.setattr(observability, "logfire", fake)

    settings = Settings(
        dev_mode=True,
        logfire=LogfireConfig(
            base_url="https://logfire.example.com/", audit_db=None
        ),
    )
    observability.setup_logfire(settings)

    kwargs = fake.configure.call_args.kwargs
    assert kwargs["environment"] == "development"
    assert kwargs["advanced"] == (
        "advanced",
        {"base_url": "https://logfire.example.com"},
    )


def test_setup_logfire_forwards_additional_span_processors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _fake_logfire()
    monkeypatch.setattr(observability, "logfire", fake)
    processor = object()

    observability.setup_logfire(
        Settings(logfire=LogfireConfig(audit_db=None)),
        additional_span_processors=[processor],
    )

    assert fake.configure.call_args.kwargs["additional_span_processors"] == [processor]


def test_setup_logfire_adds_audit_processor_next_to_extra_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _fake_logfire()
    monkeypatch.setattr(observability, "logfire", fake)
    processor = object()

    observability.setup_logfire(Settings(), additional_span_processors=[processor])

    processors = fake.configure.call_args.kwargs["additional_span_processors"]
    assert processors[0] is processor
    assert len(processors) == 2
    assert fake.instrument_pydantic_ai.call_args.kwargs["include_content"] is True


def test_setup_logfire_survives_audit_init_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = _fake_logfire()
    monkeypatch.setattr(observability, "logfire", fake)
    from tools.audit import exporter as audit_exporter

    def boom(db: str, *, store: object = None) -> object:
        raise RuntimeError("cannot open db")

    monkeypatch.setattr(audit_exporter, "build_audit_processor", boom)
    monkeypatch.setenv("MCBE_AUDIT_DB", str(tmp_path / "audit.sqlite3"))

    assert observability.setup_logfire(Settings()) is True
    assert fake.configure.call_args.kwargs["additional_span_processors"] is None
    assert fake.instrument_pydantic_ai.call_args.kwargs["include_content"] is False


def test_setup_logfire_runs_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _fake_logfire()
    monkeypatch.setattr(observability, "logfire", fake)

    assert observability.setup_logfire(Settings()) is True
    assert observability.setup_logfire(Settings()) is False
    fake.configure.assert_called_once()


def test_setup_logfire_forwards_app_logs_but_drops_raw_payloads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _fake_logfire()
    handler = MagicMock()
    fake.LogfireLoggingHandler.return_value = handler
    monkeypatch.setattr(observability, "logfire", fake)

    observability.setup_logfire(Settings(logfire=LogfireConfig(audit_db=None)))

    handler.addFilter.assert_called_once()
    log_filter = handler.addFilter.call_args.args[0]
    assert log_filter.filter(logging.LogRecord("app", logging.INFO, "", 0, "ok", None, None))
    assert not log_filter.filter(
        logging.LogRecord("llm.raw", logging.INFO, "", 0, "secret", None, None)
    )
    assert not log_filter.filter(
        logging.LogRecord("websocket.raw", logging.INFO, "", 0, "secret", None, None)
    )


def test_record_request_start_and_finish_write_real_rows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    monkeypatch.setattr(observability, "_audit_store", store)
    try:
        observability.record_request_start(
            request_id="req-1",
            player="Steve",
            conversation="conv-1",
            provider="main",
            model="deepseek-chat",
            prompt="你好",
        )
        running = store.get_request("req-1")
        assert running is not None
        assert running["status"] == "running"
        assert running["player"] == "Steve"
        assert running["provider"] == "main"
        assert running["input_preview"] == "你好"
        assert [e["seq"] for e in store.events_after(0)] == [1]

        observability.record_request_finished(
            request_id="req-1",
            success=True,
            text="你好呀",
            usage={"i": 10, "o": 4},
        )
        done = store.get_request("req-1")
        assert done is not None
        assert done["status"] == "ok"
        assert done["output_text"] == "你好呀"
        assert done["input_tokens"] == 10
        assert done["output_tokens"] == 4
        assert done["duration_ms"] >= 0

        # 晚到的 span 不能把终态降级回 running / incomplete。
        store.upsert_request("req-1", {"status": "incomplete"})
        assert store.get_request("req-1")["status"] == "ok"
    finally:
        store.close()


def test_record_request_finished_keeps_partial_output_on_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    monkeypatch.setattr(observability, "_audit_store", store)
    try:
        observability.record_request_start(
            request_id="req-fail", player="Steve", prompt="坏"
        )
        observability.record_request_finished(
            request_id="req-fail",
            success=False,
            text="部分",
            code="LLM_ERROR",
            message="模型调用失败",
        )
        request = store.get_request("req-fail")
        assert request is not None
        assert request["status"] == "error"
        assert request["output_text"] == "部分"
        assert request["error_code"] == "LLM_ERROR"
        assert request["error_message"] == "模型调用失败"
    finally:
        store.close()


def test_record_request_start_is_noop_without_audit_store() -> None:
    observability._audit_store = None
    observability.record_request_start(request_id="req-x", prompt="hi")
    observability.record_request_finished(request_id="req-x", success=False)


def test_record_step_event_writes_events_and_keeps_payload_valid(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    monkeypatch.setattr(observability, "_audit_store", store)
    try:
        store.upsert_request("req-1", {"trace_id": "t", "player": "Steve"})
        observability.record_step_event(
            "req-1",
            "step.tool_started",
            {
                "tool": "run_command",
                "call_id": "call_1",
                "channel": "server",
                "args": {"command": "time set day"},
                "t0": 10.0,
            },
        )
        observability.record_step_event(
            "req-1",
            "step.text",
            {"kind": "thinking", "index": 0, "delta": "想一想"},
        )

        events = store.events_after(0)
        assert [event["type"] for event in events] == [
            "step.tool_started",
            "step.text",
        ]
        assert events[0]["payload"]["request_id"] == "req-1"
        assert events[0]["payload"]["channel"] == "server"
        assert events[0]["payload"]["t0"] == 10.0
        assert events[1]["payload"]["kind"] == "thinking"
        # 事件会让 requests.updated_seq 前进，SSE 才能推送。
        assert store.get_request("req-1")["updated_seq"] == events[-1]["seq"]
    finally:
        store.close()


def test_record_step_event_limits_fields_before_serialization(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """大 result / args 必须字段级限长，不能让整条 payload 被截成非法 JSON。"""

    store = AuditStore(tmp_path / "audit.sqlite3")
    monkeypatch.setattr(observability, "_audit_store", store)
    try:
        store.upsert_request("req-1", {"trace_id": "t"})
        observability.record_step_event(
            "req-1",
            "step.tool_finished",
            {
                "tool": "wiki_get_page",
                "call_id": "call_1",
                "outcome": "success",
                "t0": 1.0,
                "t1": 2.0,
                "result": {"page": "x" * 50_000},
                "args": {"query": "y" * 20_000},
            },
        )
        observability.record_step_event(
            "req-1", "step.text", {"kind": "text", "index": 0, "delta": "z" * 50_000}
        )

        events = store.events_after(0)
        assert len(events) == 2
        result = events[0]["payload"]["result"]
        assert result["__truncated__"] is True
        assert result["size"] > observability.STEP_RESULT_LIMIT
        assert len(result["preview"]) == observability.STEP_RESULT_LIMIT
        args = events[0]["payload"]["args"]
        assert args["__truncated__"] is True
        assert len(args["preview"]) == observability.STEP_ARGS_LIMIT
        # 小字段保持原样。
        assert events[0]["payload"]["outcome"] == "success"
        assert events[0]["payload"]["t1"] == 2.0
        assert len(events[1]["payload"]["delta"]) == observability.STEP_TEXT_LIMIT
        # 解析成功 → 没有被 MAX_EVENT_PAYLOAD_CHARS 截成非法 JSON。
        for event in events:
            assert event["payload"], event["type"]
    finally:
        store.close()


def test_step_event_recorder_is_none_without_audit_store() -> None:
    observability._audit_store = None
    assert observability.step_event_recorder("req-1") is None
    # 审计关闭时 record_step_event 是 no-op。
    observability.record_step_event("req-1", "step.text", {"delta": "x"})


def test_step_event_recorder_binds_request_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    monkeypatch.setattr(observability, "_audit_store", store)
    try:
        store.upsert_request("req-1", {"trace_id": "t"})
        recorder = observability.step_event_recorder("req-1")
        assert recorder is not None
        recorder("step.error", {"code": "TIMEOUT", "message": "超时", "t0": 3.0})

        events = store.events_after(0)
        assert events[0]["type"] == "step.error"
        assert events[0]["request_id"] == "req-1"
        assert events[0]["payload"]["request_id"] == "req-1"
        assert events[0]["payload"]["code"] == "TIMEOUT"
        # 空 request_id 不产生回调。
        assert observability.step_event_recorder("") is None
    finally:
        store.close()


def test_record_step_event_swallows_store_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Boom:
        def record_event(self, *args: object, **kwargs: object) -> int:
            raise RuntimeError("db gone")

    monkeypatch.setattr(observability, "_audit_store", Boom())
    # 审计失败不得让 Agent 轮次失败。
    observability.record_step_event("req-1", "step.text", {"delta": "x"})
