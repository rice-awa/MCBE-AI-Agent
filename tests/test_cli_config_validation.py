"""CLI 配置校验：缺失/非法 config.json 时必须快速失败并给出可操作提示。"""

import json
import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner
from pydantic import ValidationError

from cli import cli
from config.settings import Settings, get_settings, load_settings
from services.gateway.settings_map import build_gateway_settings


def _example(tmp_path: Path) -> dict:
    data = json.loads(
        Path(__file__).resolve().parents[1]
        .joinpath("config.example.json")
        .read_text(encoding="utf-8")
    )
    # 只保留一个不需要密钥的实例，避免依赖外部 Key。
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
    # 离线测试不联网：info 的 MCP 探测显式关闭。
    data.setdefault("agent", {})["mcp"] = {"enabled": False}
    (tmp_path / "config.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )
    return data


def test_command_budget_defaults_and_explicit_override(tmp_path: Path) -> None:
    assert _example(tmp_path)["flow_control"]["command_line_byte_budget"] == 400
    assert build_gateway_settings(Settings()).flow.command_line_byte_budget == 400
    for budget in (320, 461):
        settings = Settings.model_validate({"flow_control": {"command_line_byte_budget": budget}})
        assert build_gateway_settings(settings).flow.command_line_byte_budget == budget


def test_serve_fails_fast_when_config_json_missing(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()

    result = CliRunner().invoke(cli, ["serve"])

    assert result.exit_code != 0
    assert "config.json" in result.output
    assert "python cli.py init" in result.output


def test_info_command_lists_provider_instances(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    get_settings.cache_clear()
    _example(tmp_path)

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code == 0
    assert "main" in result.output
    assert "openai-chat-completions" in result.output
    assert "test-model" in result.output
    assert "思考=默认强度 (agent.thinking)" in result.output


def test_info_reports_world_broadcasts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    get_settings.cache_clear()
    _example(tmp_path)
    path = tmp_path / "data" / "broadcast.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text('{"worlds":{"a":{"all":true},"b":{"players":["Alice"]}}}', encoding="utf-8")
    result = CliRunner().invoke(cli, ["info"])
    assert result.exit_code == 0
    assert "a  本世界 AI 广播：全员=开启" in result.output
    assert "b  本世界 AI 广播：全员=关闭 / 指定玩家=Alice" in result.output


def test_info_reports_instance_thinking_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    data = _example(tmp_path)
    data["providers"]["main"]["thinking"] = False
    (tmp_path / "config.json").write_text(json.dumps(data), encoding="utf-8")

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code == 0
    assert "思考=关闭 (provider.thinking)" in result.output


def test_tls_is_disabled_by_default_and_ignores_certificate_files() -> None:
    assert not Settings().server.tls.enabled
    assert build_gateway_settings(Settings()).websocket.ssl_context is None

    settings = Settings.model_validate({
        "server": {"tls": {"enabled": False, "cert_file": "/missing.pem", "key_file": "/missing.key"}},
    })
    assert build_gateway_settings(settings).websocket.ssl_context is None


@pytest.mark.parametrize(
    "paths, missing",
    [
        ({}, "cert_file"),
        ({"cert_file": "server.pem"}, "key_file"),
        ({"cert_file": "   ", "key_file": "server.key"}, "cert_file"),
    ],
)
def test_enabled_tls_requires_both_paths(paths: dict[str, str], missing: str) -> None:
    with pytest.raises(ValidationError, match=rf"server\.tls[\s\S]+{missing}"):
        Settings.model_validate({"server": {"tls": {"enabled": True, **paths}}})


@pytest.mark.parametrize("enabled", [False, True])
def test_info_reports_game_websocket_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    data = _example(tmp_path)
    assert data["server"]["tls"]["enabled"] is False
    if enabled:
        data["server"]["tls"] = {
            "enabled": True, "cert_file": "server.pem", "key_file": "server.key",
        }
        (tmp_path / "config.json").write_text(json.dumps(data), encoding="utf-8")

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code == 0
    assert ("WSS (TLS)" if enabled else "WS (明文)") in result.output


@pytest.mark.parametrize("malformed", [False, True], ids=["missing", "invalid-pem"])
def test_serve_rejects_bad_tls_before_starting_gateway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, malformed: bool
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    monkeypatch.setattr("cli.setup_logging", lambda **kwargs: None)
    monkeypatch.setattr("config.observability.setup_logfire", lambda settings: None)

    async def unexpected_listen(*args: object) -> None:
        pytest.fail("invalid TLS configuration reached the WebSocket listener")

    monkeypatch.setattr("services.gateway.server.McbeServer.run_lifetime", unexpected_listen)
    data = _example(tmp_path)
    data["server"]["tls"] = {
        "enabled": True, "cert_file": "server.pem", "key_file": "server.key",
    }
    data["agent"]["system_prompt_file"] = str(
        Path(__file__).resolve().parents[1] / "prompts/system.md"
    )
    (tmp_path / "config.json").write_text(json.dumps(data), encoding="utf-8")
    if malformed:
        (tmp_path / "server.pem").write_text("not a certificate", encoding="utf-8")

    result = CliRunner().invoke(cli, ["serve"])

    assert result.exit_code == 1
    assert "TLS 配置错误" in result.output
    assert "server.tls.cert_file / server.tls.key_file" in result.output


def test_info_command_shows_mid_turn_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    get_settings.cache_clear()
    _example(tmp_path)

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code == 0
    assert "回合中途消息" in result.output
    assert "steer" in result.output


def test_info_command_shows_compaction_threshold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    get_settings.cache_clear()
    _example(tmp_path)

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code == 0
    assert "触发阈值" in result.output
    assert "触发阈值=窗口的 0.75" in result.output
    assert "保留比例=0.6" in result.output
    assert "首次输出与网络等待=30s (provider.timeout)" in result.output
    assert "整轮不限时 / 模型流空闲=300s / 单次工具默认=120s / 请求=300 / 工具=1000" in result.output
    assert "agent.run_timeout" not in result.output
    assert "max_history_turns" not in result.output


def test_info_explains_legacy_run_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    data = _example(tmp_path)
    data["agent"].update(run_timeout=180, tool_timeout=45, request_timeout=90)
    data["providers"]["main"]["timeout"] = None
    (tmp_path / "config.json").write_text(json.dumps(data), encoding="utf-8")

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code == 0
    assert "agent.run_timeout 已停用" in result.output
    assert "首次输出与网络等待=90s (agent.request_timeout)" in result.output
    assert "整轮不限时 / 模型流空闲=300s / 单次工具默认=45s" in result.output


def test_tool_timeout_defaults_to_two_minutes_when_omitted() -> None:
    assert Settings().agent.tool_timeout == 120


@pytest.mark.parametrize("seconds", [0, -1, float("inf")])
def test_tool_timeout_must_be_positive_and_finite(seconds: float) -> None:
    with pytest.raises(ValidationError, match="tool_timeout"):
        Settings.model_validate({"agent": {"tool_timeout": seconds}})


def test_old_flat_provider_config_is_rejected(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    get_settings.cache_clear()
    data = _example(tmp_path)
    data["providers"] = {"default": "deepseek", "deepseek": {"model": "x", "api_key": "y"}}
    (tmp_path / "config.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code != 0
    assert "protocol" in result.output


def test_init_generates_loadable_config_without_command_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(__file__).resolve().parents[1]
    for template in ("config.example.json", ".env.example"):
        shutil.copyfile(root / template, tmp_path / template)
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(cli, ["init"])
    assert result.exit_code == 0, result.output
    data = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert not {"command_tree", "chat_mentions", "commands"}.intersection(data["minecraft"])
    assert load_settings().minecraft == Settings().minecraft
    assert not (tmp_path / "configs/permissions.json").exists()


@pytest.mark.parametrize("fields", [
    ("command_tree",), ("chat_mentions",), ("commands",), ("command_tree", "chat_mentions"),
])
def test_migrate_minecraft_commands_without_changing_access_or_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fields: tuple[str, ...]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    data = _example(tmp_path)
    data["auth"]["admins"] = ["Alex Wu"]
    data["agent"]["command_denylist"] = ["op", "deop"]
    data["agent"]["enabled_tools"] = []
    data["storage"] = {
        "conversations_dir": "custom/history",
        "tokens_file": "custom/tokens.json",
        "broadcast_file": "custom/broadcast.json",
    }
    for field in fields:
        data["minecraft"][field] = ["private-alias", "${MISSING_OLD_ALIAS}"]
    path = tmp_path / "config.json"
    original = json.dumps(data)
    path.write_text(original, encoding="utf-8")

    result = CliRunner().invoke(cli, ["serve"])
    assert result.exit_code == 1
    for field in fields:
        assert f"minecraft.{field}" in result.output
    assert "备份" in result.output and "删除" in result.output
    assert "private-alias" not in result.output and "MISSING_OLD_ALIAS" not in result.output
    assert path.read_text(encoding="utf-8") == original

    for field in fields:
        del data["minecraft"][field]
    path.write_text(json.dumps(data), encoding="utf-8")
    migrated = load_settings()
    assert migrated.auth.admins == data["auth"]["admins"]
    assert migrated.agent.command_denylist == data["agent"]["command_denylist"]
    assert migrated.agent.enabled_tools == []
    assert migrated.storage.model_dump(mode="json") == data["storage"]


def test_settings_repr_does_not_leak_secrets() -> None:
    settings = Settings.model_validate(
        {
            "auth": {
                "jwt_secret": "jwt-super-secret",
                "default_password": "login-super-secret",
            },
            "providers": {
                "default": "main",
                "main": {
                    "protocol": "openai-chat-completions",
                    "model": "test-model",
                    "api_key": "sk-super-secret",
                },
            },
        }
    )

    rendered = repr(settings)
    assert "jwt-super-secret" not in rendered
    assert "login-super-secret" not in rendered
    assert "sk-super-secret" not in rendered
    assert "test-model" in rendered


def test_old_agent_instructions_are_rejected() -> None:
    with pytest.raises(ValidationError, match="instructions"):
        Settings.model_validate({"agent": {"instructions": "旧提示词"}})


def test_legacy_max_history_turns_is_rejected() -> None:
    """旧配置项不提供兼容层：残留即启动失败。"""

    with pytest.raises(ValidationError, match="max_history_turns"):
        Settings.model_validate({"agent": {"max_history_turns": 20}})


def test_compaction_trigger_fields_are_mutually_exclusive() -> None:
    with pytest.raises(ValidationError) as excinfo:
        Settings.model_validate(
            {
                "agent": {
                    "compaction": {
                        "trigger_tokens": 1000,
                        "trigger_ratio": 0.5,
                    }
                }
            }
        )

    message = str(excinfo.value)
    assert "trigger_tokens" in message
    assert "trigger_ratio" in message


def test_compaction_threshold_defaults() -> None:
    settings = Settings()

    assert settings.agent.compaction.trigger_tokens is None
    assert settings.agent.compaction.trigger_ratio == 0.75
    assert settings.agent.compaction.keep_ratio == 0.6


@pytest.mark.parametrize("keep_ratio", [0, 1, 1.5, -0.1])
def test_compaction_keep_ratio_must_be_between_zero_and_one(keep_ratio: float) -> None:
    with pytest.raises(ValidationError, match="keep_ratio"):
        Settings.model_validate(
            {"agent": {"compaction": {"keep_ratio": keep_ratio}}}
        )


def test_agent_prompt_and_thinking_defaults() -> None:
    settings = Settings()

    assert settings.agent.system_prompt_file == Path("prompts/system.md")
    assert settings.agent.thinking is True
    assert settings.agent.thinking_summary is None
    assert settings.agent.show_thinking is False


def test_reminder_budget_default_and_override(tmp_path: Path) -> None:
    assert Settings().agent.reminder_max_tokens == 2048
    assert _example(tmp_path)["agent"]["reminder_max_tokens"] == 2048
    settings = Settings.model_validate({"agent": {"reminder_max_tokens": 400}})
    assert settings.agent.reminder_max_tokens == 400


def test_mid_turn_defaults_to_steer() -> None:
    settings = Settings()

    assert settings.agent.mid_turn.mode == "steer"
    assert settings.agent.mid_turn.notify_in_game is True


@pytest.mark.parametrize("mode", ["steer", "queue"])
def test_mid_turn_accepts_known_modes(mode: str) -> None:
    settings = Settings.model_validate({"agent": {"mid_turn": {"mode": mode}}})

    assert settings.agent.mid_turn.mode == mode


def test_invalid_mid_turn_mode_is_rejected() -> None:
    with pytest.raises(ValidationError, match="mid_turn"):
        Settings.model_validate({"agent": {"mid_turn": {"mode": "later"}}})


def test_example_config_declares_mid_turn(tmp_path: Path) -> None:
    data = _example(tmp_path)

    assert data["agent"]["mid_turn"] == {"mode": "steer", "notify_in_game": True}


def test_agent_world_tool_defaults() -> None:
    settings = Settings()

    assert settings.agent.wiki_base_url == "https://mcwiki.rice-awa.top"
    assert settings.agent.wiki_timeout_seconds == 10.0
    assert settings.agent.wiki_max_chars == 8000
    assert "stop" in settings.agent.command_denylist
    assert "allowlist" in settings.agent.command_denylist
    assert "setblock" not in settings.agent.command_denylist


@pytest.mark.parametrize("value", ["", "ftp://example.com", "mcwiki.rice-awa.top"])
def test_invalid_wiki_base_url_is_rejected(value: str) -> None:
    with pytest.raises(ValidationError, match="wiki_base_url"):
        Settings.model_validate({"agent": {"wiki_base_url": value}})


def test_command_denylist_is_normalized() -> None:
    settings = Settings.model_validate(
        {"agent": {"command_denylist": ["/OP", " SetBlock "]}}
    )

    assert settings.agent.command_denylist == ["op", "setblock"]


def test_blank_command_denylist_entry_is_rejected() -> None:
    with pytest.raises(ValidationError, match="command_denylist"):
        Settings.model_validate({"agent": {"command_denylist": ["stop", "   "]}})


def test_tool_switch_defaults_enable_every_tool() -> None:
    settings = Settings()

    assert settings.agent.enabled_tools is None
    assert settings.agent.disabled_tools == []


def test_tool_switch_entries_are_trimmed() -> None:
    settings = Settings.model_validate(
        {
            "agent": {
                "enabled_tools": [" wiki_search "],
                "disabled_tools": [" run_command "],
            }
        }
    )

    assert settings.agent.enabled_tools == ["wiki_search"]
    assert settings.agent.disabled_tools == ["run_command"]


@pytest.mark.parametrize("field", ["enabled_tools", "disabled_tools"])
def test_blank_tool_switch_entry_is_rejected(field: str) -> None:
    with pytest.raises(ValidationError, match=field):
        Settings.model_validate({"agent": {field: ["wiki_search", "   "]}})


def test_example_config_declares_tool_switches(tmp_path: Path) -> None:
    data = _example(tmp_path)

    assert data["agent"]["enabled_tools"] is None
    assert data["agent"]["disabled_tools"] == []


def test_info_command_lists_enabled_and_disabled_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    get_settings.cache_clear()
    data = _example(tmp_path)
    data["agent"]["disabled_tools"] = ["run_command"]
    (tmp_path / "config.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code == 0
    assert "启用工具: get_player_snapshot" in result.output
    assert "未启用工具: run_command" in result.output


def test_serve_fails_before_listening_on_unknown_tool_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    monkeypatch.setattr("cli.setup_logging", lambda **kwargs: None)
    monkeypatch.setattr(
        "config.observability.setup_logfire", lambda settings: None
    )
    get_settings.cache_clear()
    data = _example(tmp_path)
    data["agent"]["disabled_tools"] = ["run_commands"]
    (tmp_path / "config.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )

    result = CliRunner().invoke(cli, ["serve"])

    assert result.exit_code == 1
    assert "工具配置错误" in result.output
    assert "agent.disabled_tools" in result.output
    assert "run_commands" in result.output


@pytest.mark.parametrize("value", ["", "foo", "true", "off", 0, 1, 3])
def test_invalid_thinking_value_fails(value: object) -> None:
    with pytest.raises(ValidationError, match="thinking"):
        Settings.model_validate({"agent": {"thinking": value}})
    with pytest.raises(ValidationError, match="thinking"):
        Settings.model_validate({"providers": {"main": {
            "protocol": "openai-responses", "model": "gpt-5.6", "thinking": value,
        }}})


def test_blank_system_prompt_file_is_rejected() -> None:
    with pytest.raises(ValidationError, match="system_prompt_file"):
        Settings.model_validate({"agent": {"system_prompt_file": "   "}})


def test_non_boolean_show_thinking_is_rejected() -> None:
    with pytest.raises(ValidationError, match="show_thinking"):
        Settings.model_validate({"agent": {"show_thinking": "yes"}})


def test_non_boolean_thinking_summary_is_rejected() -> None:
    with pytest.raises(ValidationError, match="thinking_summary"):
        Settings.model_validate({"agent": {"thinking_summary": "yes"}})


def test_vendor_requires_openai_compatible_protocol() -> None:
    with pytest.raises(ValidationError, match="vendor"):
        Settings.model_validate(
            {
                "providers": {
                    "default": "main",
                    "main": {
                        "protocol": "anthropic-messages",
                        "model": "claude-test",
                        "vendor": "deepseek",
                    },
                }
            }
        )


def test_deepseek_chat_model_is_rejected() -> None:
    with pytest.raises(ValidationError, match="deepseek-chat"):
        Settings.model_validate(
            {
                "providers": {
                    "default": "main",
                    "main": {
                        "protocol": "openai-chat-completions",
                        "model": "deepseek-chat",
                        "vendor": "deepseek",
                    },
                }
            }
        )


def test_serve_fails_before_listening_when_prompt_file_is_missing(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    monkeypatch.setattr("cli.setup_logging", lambda **kwargs: None)
    monkeypatch.setattr(
        "config.observability.setup_logfire", lambda settings: None
    )
    get_settings.cache_clear()
    data = _example(tmp_path)
    data["agent"]["system_prompt_file"] = str(tmp_path / "missing-prompts.md")
    (tmp_path / "config.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )

    result = CliRunner().invoke(cli, ["serve"])

    assert result.exit_code == 1
    assert "提示词加载失败" in result.output


def test_missing_env_reference_names_the_path(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    get_settings.cache_clear()
    data = _example(tmp_path)
    data["auth"]["jwt_secret"] = "${DEFINITELY_MISSING_KEY}"
    (tmp_path / "config.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code != 0
    assert "DEFINITELY_MISSING_KEY" in result.output
    assert "auth.jwt_secret" in result.output


def test_missing_provider_key_warns_without_blocking_startup(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    monkeypatch.delenv("TEST_PROVIDER_KEY", raising=False)
    get_settings.cache_clear()
    data = _example(tmp_path)
    data["providers"]["main"]["api_key"] = "${TEST_PROVIDER_KEY}"
    (tmp_path / "config.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )

    settings = load_settings()
    result = CliRunner().invoke(cli, ["info"])

    assert settings.provider("main").api_key is None
    assert settings.providers.missing_api_keys() == {"main": "TEST_PROVIDER_KEY"}
    assert result.exit_code == 0
    assert "TEST_PROVIDER_KEY" in result.output


def test_empty_dotenv_provider_key_only_warns(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    monkeypatch.delenv("TEST_PROVIDER_KEY", raising=False)
    get_settings.cache_clear()
    (tmp_path / ".env").write_text("TEST_PROVIDER_KEY=\n", encoding="utf-8")
    data = _example(tmp_path)
    data["providers"]["main"]["api_key"] = "${TEST_PROVIDER_KEY}"
    (tmp_path / "config.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )

    settings = load_settings()

    assert settings.provider("main").api_key is None
    assert settings.providers.missing_api_keys() == {"main": "TEST_PROVIDER_KEY"}


@pytest.mark.parametrize(
    ("local_key", "expected"),
    [(None, "sk-test"), ("", "sk-test"), ("local-key", "local-key")],
)
def test_provider_key_prefers_nonempty_dotenv(tmp_path, monkeypatch, local_key, expected) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    monkeypatch.setenv("TEST_PROVIDER_KEY", "sk-test")
    if local_key is not None:
        (tmp_path / ".env").write_text(f"TEST_PROVIDER_KEY={local_key}\n", encoding="utf-8")
    get_settings.cache_clear()
    data = _example(tmp_path)
    data["providers"]["main"]["api_key"] = "${TEST_PROVIDER_KEY}"
    (tmp_path / "config.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )

    settings = load_settings()

    assert settings.provider("main").api_key == expected
    assert settings.providers.missing_api_keys() == {}


def test_blank_literal_provider_key_only_warns(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    get_settings.cache_clear()
    data = _example(tmp_path)
    data["providers"]["main"]["api_key"] = ""
    (tmp_path / "config.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )

    settings = load_settings()

    assert settings.provider("main").api_key is None
    assert settings.providers.missing_api_keys() == {"main": None}


def test_test_provider_reports_missing_key(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    monkeypatch.delenv("TEST_PROVIDER_KEY", raising=False)
    get_settings.cache_clear()
    data = _example(tmp_path)
    data["providers"]["main"]["api_key"] = "${TEST_PROVIDER_KEY}"
    (tmp_path / "config.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )

    result = CliRunner().invoke(cli, ["test-provider", "main"])

    assert result.exit_code != 0
    assert "TEST_PROVIDER_KEY" in result.output


def test_permission_file_relative_to_config(tmp_path, monkeypatch):
    path = tmp_path / "custom.json"
    path.write_text('{}')
    legacy = load_settings(path)
    assert legacy.permissions.watch_files is True
    assert legacy.permissions.path == tmp_path / "configs/permissions.json"
    assert not legacy.permissions.path.exists()
    path.write_text('{"permissions":{"file":"roles.json","watch_files":false}}')
    settings = load_settings(path)
    monkeypatch.chdir(tmp_path.parent)
    assert settings.permissions.path == tmp_path / "roles.json"
    assert not settings.permissions.watch_files


@pytest.mark.parametrize("options", [
    {"watch_files": 0}, {"watch_files": "true"}, {"watch": True}, {"file": " "},
    {"file": None}, {"file": "custom.json"}, {"file": "sub/../custom.json"},
])
def test_invalid_permissions_config(tmp_path, options):
    path = tmp_path / "custom.json"
    path.write_text(json.dumps({"permissions": options}))
    with pytest.raises(ValueError, match="permissions"):
        load_settings(path)


@pytest.mark.parametrize("command", ["info", "serve"])
def test_permission_file_checked_before_start(tmp_path, monkeypatch, command):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    monkeypatch.setattr("cli.setup_logging", lambda **kwargs: None)
    monkeypatch.setattr("config.observability.setup_logfire", lambda settings: None)
    get_settings.cache_clear()
    _example(tmp_path)
    path = tmp_path / "configs/permissions.json"
    path.parent.mkdir()
    path.write_text('{"roles":{"player":{"permissions":{"mcai.model":"sensitive"}}}}')
    result = CliRunner().invoke(cli, [command])
    assert result.exit_code != 0
    assert "permissions.json" in result.output and "mcai.model" in result.output
    assert "sensitive" not in result.output
    get_settings.cache_clear()


def test_info_only_reports_permission_summary(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    get_settings.cache_clear()
    _example(tmp_path)
    path = tmp_path / "configs/permissions.json"
    result = CliRunner().invoke(cli, ["info"])
    assert result.exit_code == 0 and "内置预设" in result.output
    assert not path.exists()
    path.parent.mkdir()
    path.write_text('{"users":{"PrivateName":{"role":"builder"}}}')
    result = CliRunner().invoke(cli, ["info"])
    assert result.exit_code == 0 and "已加载差异" in result.output
    assert "PrivateName" not in result.output
    get_settings.cache_clear()
