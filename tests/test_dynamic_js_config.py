"""``agent.dynamic_js`` 配置：默认值、范围、路径校验与 CLI 展示。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner
from pydantic import ValidationError

from cli import cli
from config.settings import DynamicJsConfig, Settings, get_settings
from services.agent.dynamic_js.guards import GuardRulesError
from services.gateway.dynamic_code import DynamicJsConfigurationError

ROOT = Path(__file__).resolve().parents[1]
GUARDS_FILE = (
    ROOT
    / "MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json"
)


def _enabled_payload(tmp_path: Path, **overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "enabled": True,
        "guards_file": str(GUARDS_FILE),
        "audit_file": str(tmp_path / "audit" / "dynamic_js.jsonl"),
    }
    (tmp_path / "audit").mkdir(exist_ok=True)
    payload.update(overrides)
    return {"agent": {"dynamic_js": payload}}


def test_defaults_are_disabled_and_bounded() -> None:
    settings = Settings()

    dynamic_js = settings.agent.dynamic_js
    assert isinstance(dynamic_js, DynamicJsConfig)
    assert dynamic_js.enabled is False
    assert dynamic_js.max_code_bytes == 32768
    assert DynamicJsConfig(max_code_bytes=49152).max_code_bytes == 49152
    assert dynamic_js.timeout_ms == 3000
    assert dynamic_js.max_subscriptions == 32
    assert dynamic_js.guards_file == Path(
        "MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json"
    )
    assert dynamic_js.audit_file == Path("data/dynamic_js_audit.jsonl")
    assert dynamic_js.notify_risk is False
    assert DynamicJsConfig(notify_risk=True).notify_risk is True
    assert dynamic_js.allow_commands is True


@pytest.mark.parametrize(
    "overrides",
    [
        {"max_code_bytes": 0},
        {"max_code_bytes": 49153},
        {"timeout_ms": 0},
        {"timeout_ms": 99},
        {"timeout_ms": 3001},
        {"max_subscriptions": 0},
        {"max_subscriptions": 257},
        {"fault_feedback": {"reserve_tokens": 63}},
        {"fault_feedback": {"reserve_tokens": 513}},
        {"fault_feedback": {"cooldown_seconds": -1}},
    ],
)
def test_out_of_range_values_are_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError, match="dynamic_js"):
        Settings.model_validate({"agent": {"dynamic_js": overrides}})


def test_unknown_field_is_rejected() -> None:
    with pytest.raises(ValidationError, match="dynamic_js"):
        Settings.model_validate({"agent": {"dynamic_js": {"allow_world": True}}})


@pytest.mark.parametrize(
    "field", ["enabled", "notify_risk", "allow_commands"]
)
def test_boolean_fields_are_strict(field: str) -> None:
    with pytest.raises(ValidationError, match="dynamic_js"):
        Settings.model_validate({"agent": {"dynamic_js": {field: "yes"}}})


def test_fault_feedback_defaults_and_strict_bool() -> None:
    feedback = Settings().agent.dynamic_js.fault_feedback
    assert feedback.enabled is True
    assert feedback.reserve_tokens == 512
    assert feedback.cooldown_seconds == 30
    with pytest.raises(ValidationError, match="fault_feedback"):
        Settings.model_validate(
            {"agent": {"dynamic_js": {"fault_feedback": {"enabled": "yes"}}}}
        )


def test_blank_paths_are_rejected() -> None:
    with pytest.raises(ValidationError, match="guards_file"):
        Settings.model_validate({"agent": {"dynamic_js": {"guards_file": "  "}}})
    with pytest.raises(ValidationError, match="audit_file"):
        Settings.model_validate({"agent": {"dynamic_js": {"audit_file": "  "}}})


def test_disabled_skips_path_validation(tmp_path: Path) -> None:
    settings = Settings.model_validate(
        {
            "agent": {
                "dynamic_js": {
                    "enabled": False,
                    "guards_file": str(tmp_path / "missing.json"),
                    "audit_file": str(tmp_path / "missing" / "audit.jsonl"),
                }
            }
        }
    )

    assert settings.agent.dynamic_js.enabled is False


def test_enabled_requires_an_existing_guard_file(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="guards_file"):
        Settings.model_validate(
            {
                "agent": {
                    "dynamic_js": {
                        "enabled": True,
                        "guards_file": str(tmp_path / "missing.json"),
                        "audit_file": str(tmp_path / "audit.jsonl"),
                    }
                }
            }
        )


def test_enabled_requires_parseable_guard_file(tmp_path: Path) -> None:
    broken = tmp_path / "guards.json"
    broken.write_text("{not json", encoding="utf-8")

    with pytest.raises(ValidationError, match="valid JSON"):
        Settings.model_validate(
            {
                "agent": {
                    "dynamic_js": {
                        "enabled": True,
                        "guards_file": str(broken),
                        "audit_file": str(tmp_path / "audit.jsonl"),
                    }
                }
            }
        )


def test_enabled_requires_rule_lists(tmp_path: Path) -> None:
    incomplete = tmp_path / "guards.json"
    incomplete.write_text(
        json.dumps({"banned_keywords": []}), encoding="utf-8"
    )

    with pytest.raises(ValidationError, match="banned_identifiers"):
        Settings.model_validate(
            {
                "agent": {
                    "dynamic_js": {
                        "enabled": True,
                        "guards_file": str(incomplete),
                        "audit_file": str(tmp_path / "audit.jsonl"),
                    }
                }
            }
        )


def test_enabled_requires_audit_parent_directory(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="parent directory"):
        Settings.model_validate(
            {
                "agent": {
                    "dynamic_js": {
                        "enabled": True,
                        "guards_file": str(GUARDS_FILE),
                        "audit_file": str(tmp_path / "missing" / "audit.jsonl"),
                    }
                }
            }
        )


def test_enabled_with_valid_paths_builds() -> None:
    settings = Settings.model_validate(
        {
            "agent": {
                "dynamic_js": {
                    "enabled": True,
                    "guards_file": str(GUARDS_FILE),
                    "audit_file": str(ROOT / "data" / "dynamic_js_audit.jsonl"),
                }
            }
        }
    )

    assert settings.agent.dynamic_js.enabled is True


def test_example_config_declares_dynamic_js() -> None:
    data = json.loads(
        (ROOT / "config.example.json").read_text(encoding="utf-8")
    )

    assert data["agent"]["dynamic_js"] == {
        "enabled": False,
        "max_code_bytes": 32768,
        "timeout_ms": 3000,
        "max_subscriptions": 32,
        "guards_file": (
            "MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/"
            "guards.rules.json"
        ),
        "audit_file": "data/dynamic_js_audit.jsonl",
        "allow_commands": True,
        "fault_feedback": {
            "enabled": True,
            "reserve_tokens": 512,
            "cooldown_seconds": 30,
        },
    }


def _example_config(tmp_path: Path, **dynamic_overrides: object) -> None:
    data = json.loads(
        (ROOT / "config.example.json").read_text(encoding="utf-8")
    )
    data["providers"] = {
        "default": "main",
        "main": {
            "protocol": "openai-chat-completions",
            "model": "test-model",
            "api_key": None,
            "base_url": None,
            "timeout": 30,
            "context_window": 128000,
        },
    }
    data["agent"]["dynamic_js"].update(dynamic_overrides)
    # 离线测试不联网：info 的 MCP 探测显式关闭。
    data["agent"]["mcp"] = {"enabled": False}
    (tmp_path / "config.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )


def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")


def test_info_shows_disabled_status_limits_and_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _env(monkeypatch)
    get_settings.cache_clear()
    _example_config(tmp_path)

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code == 0
    assert "动态 JS 执行: 未启用" in result.output
    assert "代码=32768 字节" in result.output
    assert "超时=3000 ms" in result.output
    assert "动态 JS 工具: 未启用" in result.output


def test_info_shows_enabled_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _env(monkeypatch)
    get_settings.cache_clear()
    _example_config(
        tmp_path,
        enabled=True,
        guards_file=str(GUARDS_FILE),
        audit_file=str(tmp_path / "dynamic_js_audit.jsonl"),
    )

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code == 0
    assert "动态 JS 执行: 已启用" in result.output
    assert "execute_js" in result.output
    assert "list_js_subscriptions" in result.output


def test_serve_prints_risk_warning_when_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _env(monkeypatch)
    monkeypatch.setattr("cli.setup_logging", lambda **kwargs: None)
    monkeypatch.setattr(
        "config.observability.setup_logfire", lambda settings: None
    )
    monkeypatch.setattr("cli.asyncio.run", lambda coro: coro.close())
    get_settings.cache_clear()
    _example_config(
        tmp_path,
        enabled=True,
        guards_file=str(GUARDS_FILE),
        audit_file=str(tmp_path / "dynamic_js_audit.jsonl"),
    )

    result = CliRunner().invoke(cli, ["serve"])

    assert "动态 JS 执行已启用" in result.output


def test_serve_has_no_risk_warning_when_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _env(monkeypatch)
    monkeypatch.setattr("cli.setup_logging", lambda **kwargs: None)
    monkeypatch.setattr(
        "config.observability.setup_logfire", lambda settings: None
    )
    monkeypatch.setattr("cli.asyncio.run", lambda coro: coro.close())
    get_settings.cache_clear()
    _example_config(tmp_path)

    result = CliRunner().invoke(cli, ["serve"])

    assert "动态 JS 执行已启用" not in result.output


@pytest.mark.parametrize(
    "error",
    [
        GuardRulesError("guard rules file not found: missing.json"),
        DynamicJsConfigurationError(
            "agent.dynamic_js.audit_file parent directory does not exist: /nope"
        ),
    ],
)
def test_serve_reports_dynamic_js_configuration_errors(
    error: ValueError, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _env(monkeypatch)
    monkeypatch.setattr("cli.setup_logging", lambda **kwargs: None)
    monkeypatch.setattr(
        "config.observability.setup_logfire", lambda settings: None
    )
    get_settings.cache_clear()
    _example_config(tmp_path)

    def boom(settings: object) -> None:
        raise error

    monkeypatch.setattr("cli.Application", boom)

    result = CliRunner().invoke(cli, ["serve"])

    assert result.exit_code == 1
    assert "动态 JS 配置错误" in result.output
    assert str(error) in result.output
