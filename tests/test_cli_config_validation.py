"""CLI 配置校验：缺失/非法 config.json 时必须快速失败并给出可操作提示。"""

import json
from pathlib import Path

from click.testing import CliRunner

from cli import cli
from config.settings import Settings, get_settings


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
    (tmp_path / "config.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )
    return data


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


def test_old_flat_minecraft_commands_are_rejected(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    get_settings.cache_clear()
    data = _example(tmp_path)
    data["minecraft"] = {"commands": {"#登录": "login"}}
    (tmp_path / "config.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code != 0
    assert "commands" in result.output


def test_example_config_uses_command_tree(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    get_settings.cache_clear()
    data = _example(tmp_path)

    assert "command_tree" in data["minecraft"]
    assert "commands" not in data["minecraft"]
    assert data["minecraft"]["chat_mentions"] == ["@ai", "＠ai"]

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code == 0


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


def test_missing_env_reference_names_the_path(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    get_settings.cache_clear()
    data = _example(tmp_path)
    data["providers"]["main"]["api_key"] = "${DEFINITELY_MISSING_KEY}"
    (tmp_path / "config.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code != 0
    assert "DEFINITELY_MISSING_KEY" in result.output
    assert "providers.main.api_key" in result.output
