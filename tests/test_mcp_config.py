"""``agent.mcp`` 配置：默认值、transport 互斥、URL/超时与 ``cli.py info`` 展示。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner
from pydantic import ValidationError

from cli import cli
from config.settings import McpConfig, McpServerConfig, Settings, get_settings
from services.agent.mcp import McpServerStatus

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "config.example.json"


def test_defaults_enable_the_builtin_sapi_http_server() -> None:
    settings = Settings()

    mcp = settings.agent.mcp
    assert isinstance(mcp, McpConfig)
    assert mcp.enabled is True
    assert len(mcp.servers) == 1
    server = mcp.servers[0]
    assert server.name == "sapi_docs"
    assert server.transport == "http"
    assert server.enabled is True
    assert server.url == "https://sapi.dogelake.cn/mcp"
    assert server.timeout_seconds == 10.0


def test_example_config_declares_the_same_mcp_defaults() -> None:
    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))

    assert data["agent"]["mcp"] == {
        "enabled": True,
        "servers": [
            {
                "name": "sapi_docs",
                "transport": "http",
                "enabled": True,
                "url": "https://sapi.dogelake.cn/mcp",
                "timeout_seconds": 10.0,
            }
        ],
    }


def test_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError, match="mcp"):
        Settings.model_validate({"agent": {"mcp": {"enabled": True, "extra": 1}}})
    with pytest.raises(ValidationError, match="mcp"):
        Settings.model_validate(
            {
                "agent": {
                    "mcp": {
                        "servers": [
                            {"name": "x", "transport": "http", "url": "https://x", "bogus": 1}
                        ]
                    }
                }
            }
        )


@pytest.mark.parametrize("field", ["enabled"])
def test_boolean_fields_are_strict(field: str) -> None:
    with pytest.raises(ValidationError, match="must be a boolean"):
        Settings.model_validate({"agent": {"mcp": {field: "yes"}}})


def test_server_enabled_is_strict() -> None:
    with pytest.raises(ValidationError, match="must be a boolean"):
        McpServerConfig.model_validate(
            {"name": "x", "transport": "http", "url": "https://x", "enabled": "yes"}
        )


def test_http_requires_url() -> None:
    with pytest.raises(ValidationError, match="requires 'url'"):
        McpServerConfig.model_validate({"name": "x", "transport": "http"})


def test_http_rejects_stdio_fields() -> None:
    with pytest.raises(ValidationError, match="must not set command"):
        McpServerConfig.model_validate(
            {
                "name": "x",
                "transport": "http",
                "url": "https://x",
                "command": "node",
            }
        )


def test_stdio_requires_command() -> None:
    with pytest.raises(ValidationError, match="requires 'command'"):
        McpServerConfig.model_validate({"name": "x", "transport": "stdio"})


def test_stdio_rejects_url() -> None:
    with pytest.raises(ValidationError, match="must not set 'url'"):
        McpServerConfig.model_validate(
            {
                "name": "x",
                "transport": "stdio",
                "command": "node",
                "url": "https://x",
            }
        )


def test_stdio_accepts_command_args_env_cwd() -> None:
    server = McpServerConfig.model_validate(
        {
            "name": "local_docs",
            "transport": "stdio",
            "command": "node",
            "args": ["server.js"],
            "env": {"NODE_ENV": "production"},
            "cwd": "/tmp",
            "timeout_seconds": 5,
        }
    )

    assert server.command == "node"
    assert server.args == ["server.js"]
    assert server.env == {"NODE_ENV": "production"}
    assert server.cwd == "/tmp"


@pytest.mark.parametrize("url", ["ftp://x", "example.com", "  "])
def test_http_url_scheme_and_blank_are_rejected(url: str) -> None:
    with pytest.raises(ValidationError):
        McpServerConfig.model_validate(
            {"name": "x", "transport": "http", "url": url}
        )


@pytest.mark.parametrize("timeout", [0, -1, -0.5])
def test_timeout_must_be_positive(timeout: float) -> None:
    with pytest.raises(ValidationError, match="timeout_seconds"):
        McpServerConfig.model_validate(
            {
                "name": "x",
                "transport": "http",
                "url": "https://x",
                "timeout_seconds": timeout,
            }
        )


def test_duplicate_server_names_are_rejected() -> None:
    with pytest.raises(ValidationError, match="unique"):
        Settings.model_validate(
            {
                "agent": {
                    "mcp": {
                        "servers": [
                            {"name": "dup", "transport": "http", "url": "https://a"},
                            {"name": "dup", "transport": "http", "url": "https://b"},
                        ]
                    }
                }
            }
        )


def test_blank_server_name_is_rejected() -> None:
    with pytest.raises(ValidationError):
        McpServerConfig.model_validate(
            {"name": "  ", "transport": "http", "url": "https://x"}
        )


def test_disabled_mcp_with_no_servers_is_valid() -> None:
    config = McpConfig.model_validate({"enabled": False, "servers": []})

    assert config.enabled is False
    assert config.servers == []


def _write_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: dict) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")
    get_settings.cache_clear()
    (tmp_path / "config.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )


def _base_config(tmp_path: Path, mcp: dict) -> dict:
    data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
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
    data["storage"] = {"conversations_dir": str(tmp_path / "conversations")}
    data["agent"]["mcp"] = mcp
    return data


def test_info_shows_disabled_mcp_without_probing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_config(tmp_path, monkeypatch, _base_config(tmp_path, {"enabled": False}))

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code == 0, result.output
    assert "MCP: 未启用（零网络请求）" in result.output
    assert "sapi_docs: http / 已禁用" in result.output
    assert "https://sapi.dogelake.cn/mcp" in result.output


def test_info_probes_and_lists_mcp_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_config(
        tmp_path,
        monkeypatch,
        _base_config(
            tmp_path,
            {
                "enabled": True,
                "servers": [
                    {
                        "name": "sapi_docs",
                        "transport": "http",
                        "url": "https://sapi.dogelake.cn/mcp",
                        "timeout_seconds": 1,
                    }
                ],
            },
        ),
    )

    async def fake_start(config, *, local_tool_names=(), probe=None):
        from services.agent.mcp import McpRuntime

        return McpRuntime(
            toolsets=[],
            statuses=[
                McpServerStatus(
                    "sapi_docs",
                    "http",
                    "ready",
                    tool_names=("resolve_versions", "search_docs"),
                )
            ],
        )

    monkeypatch.setattr("cli.start_mcp", fake_start)

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code == 0, result.output
    assert "MCP: 已启用（只读查询）" in result.output
    assert "sapi_docs: http / 就绪" in result.output
    assert "resolve_versions" in result.output
    assert "search_docs" in result.output
    assert "Skills: addon-export、dynamic-js、script-workspace" in result.output


def test_info_shows_unavailable_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_config(
        tmp_path,
        monkeypatch,
        _base_config(
            tmp_path,
            {"enabled": True, "servers": [{"name": "sapi_docs", "url": "https://x"}]},
        ),
    )

    async def fake_start(config, *, local_tool_names=(), probe=None):
        from services.agent.mcp import McpRuntime

        return McpRuntime(
            statuses=[McpServerStatus("sapi_docs", "http", "unavailable", detail="timeout")]
        )

    monkeypatch.setattr("cli.start_mcp", fake_start)

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code == 0, result.output
    assert "sapi_docs: http / 不可用 / 无工具 / timeout" in result.output
