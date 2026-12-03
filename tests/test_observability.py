"""Logfire 接入配置测试：默认隐私、无 token 可启动、日志转发过滤。"""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from config import observability
from config.settings import LogfireConfig, Settings


@pytest.fixture(autouse=True)
def _isolate_observability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """每个用例独立：不读取仓库里的 .env，并恢复 root handlers。"""

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LOGFIRE_TOKEN", raising=False)
    monkeypatch.setattr(observability, "_configured", False)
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


def test_setup_logfire_is_noop_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _fake_logfire()
    monkeypatch.setattr(observability, "logfire", fake)

    configured = observability.setup_logfire(
        Settings(logfire=LogfireConfig(enabled=False))
    )

    assert configured is False
    fake.configure.assert_not_called()
    fake.instrument_pydantic_ai.assert_not_called()


def test_setup_logfire_configures_pydantic_ai_without_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _fake_logfire()
    monkeypatch.setattr(observability, "logfire", fake)
    monkeypatch.setenv("LOGFIRE_TOKEN", "test-token")

    configured = observability.setup_logfire(Settings())

    assert configured is True
    fake.configure.assert_called_once()
    kwargs = fake.configure.call_args.kwargs
    assert kwargs["token"] == "test-token"
    assert kwargs["service_name"] == "mcbe-ai-agent"
    assert kwargs["environment"] == "production"
    assert kwargs["send_to_logfire"] == "if-token-present"
    assert kwargs["console"] is False
    assert kwargs["advanced"] is None

    fake.instrument_pydantic_ai.assert_called_once_with(
        include_content=False,
        include_binary_content=False,
    )
    fake.instrument_httpx.assert_called_once_with(
        capture_headers=False,
        capture_request_body=False,
        capture_response_body=False,
    )


def test_setup_logfire_uses_development_and_self_hosted_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _fake_logfire()
    monkeypatch.setattr(observability, "logfire", fake)

    settings = Settings(
        dev_mode=True,
        logfire=LogfireConfig(base_url="https://logfire.example.com/"),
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
        Settings(), additional_span_processors=[processor]
    )

    assert fake.configure.call_args.kwargs["additional_span_processors"] == [processor]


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

    observability.setup_logfire(Settings())

    handler.addFilter.assert_called_once()
    log_filter = handler.addFilter.call_args.args[0]
    assert log_filter.filter(logging.LogRecord("app", logging.INFO, "", 0, "ok", None, None))
    assert not log_filter.filter(
        logging.LogRecord("llm.raw", logging.INFO, "", 0, "secret", None, None)
    )
    assert not log_filter.filter(
        logging.LogRecord("websocket.raw", logging.INFO, "", 0, "secret", None, None)
    )
