"""``agent.workspace`` 配置：默认值、范围、路径与 CLI 展示。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner
from pydantic import ValidationError

from cli import cli
from config.settings import Settings, WorkspaceConfig, get_settings
from services.agent.workspace import (
    WorkspaceConfigurationError,
    build_workspace,
    resolve_workspace_root,
)

ROOT = Path(__file__).resolve().parents[1]


def test_defaults_are_disabled_and_bounded() -> None:
    settings = Settings()

    workspace = settings.agent.workspace
    assert isinstance(workspace, WorkspaceConfig)
    assert workspace.enabled is False
    assert workspace.root_dir == Path("data/workspaces")
    assert workspace.lock_lease_seconds is None
    assert workspace.max_read_lines == 2000
    assert workspace.max_read_chars == 50_000
    assert workspace.max_list_results == 1000
    assert workspace.max_search_results == 1000


@pytest.mark.parametrize(
    "overrides",
    [
        {"lock_lease_seconds": 0},
        {"lock_lease_seconds": -1},
        {"max_read_lines": 0},
        {"max_read_chars": 0},
        {"max_list_results": 0},
        {"max_search_results": 0},
    ],
)
def test_out_of_range_values_are_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError, match="workspace"):
        Settings.model_validate({"agent": {"workspace": overrides}})


def test_unknown_field_is_rejected() -> None:
    with pytest.raises(ValidationError, match="workspace"):
        Settings.model_validate({"agent": {"workspace": {"shared_root": True}}})


def test_enabled_is_strict_boolean() -> None:
    with pytest.raises(ValidationError, match="workspace"):
        Settings.model_validate({"agent": {"workspace": {"enabled": "yes"}}})


def test_blank_root_is_rejected() -> None:
    with pytest.raises(ValidationError, match="root_dir"):
        Settings.model_validate({"agent": {"workspace": {"root_dir": "  "}}})


def test_example_config_declares_workspace() -> None:
    data = json.loads(
        (ROOT / "config.example.json").read_text(encoding="utf-8")
    )

    assert data["agent"]["workspace"] == {
        "enabled": False,
        "root_dir": "data/workspaces",
        "max_read_lines": 2000,
        "max_read_chars": 50000,
        "max_list_results": 1000,
        "max_search_results": 1000,
        "export": {
            "enabled": False,
            "template_dir": "config/templates/addon",
            "output_dir": "data/exports",
            "server_id": "default",
            "entry": "src/main.ts",
            "esbuild_path": "esbuild",
            "compile_timeout_seconds": 60,
            "max_export_bytes": 8388608,
            "keep_exports": 5,
            "include_pack_icon": True,
            "script_eval": False,
            "pack_name_prefix": "mcbe-ai-export",
        },
    }


def test_build_workspace_disabled_returns_none_without_creating_directory(
    tmp_path: Path,
) -> None:
    root = tmp_path / "ws"
    settings = Settings.model_validate(
        {"agent": {"workspace": {"enabled": False, "root_dir": str(root)}}}
    )

    assert build_workspace(settings) is None
    assert not root.exists()


def test_build_workspace_enabled_resolves_root_and_creates_it_on_start(
    tmp_path: Path,
) -> None:
    root = tmp_path / "ws"
    settings = Settings.model_validate(
        {"agent": {"workspace": {"enabled": True, "root_dir": str(root)}}}
    )

    runtime = build_workspace(settings)
    assert runtime is not None
    assert runtime.root == root.resolve()
    # 构造阶段只解析路径，目录创建由 AgentApplication.start() 负责。
    assert not root.exists()

    runtime.ensure_root()
    assert root.is_dir()


def test_relative_root_resolves_against_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    assert resolve_workspace_root(Path("data/ws")) == (tmp_path / "data/ws").resolve()


def test_existing_file_as_root_fails_with_clear_error(tmp_path: Path) -> None:
    target = tmp_path / "not-a-dir"
    target.write_text("x", encoding="utf-8")
    settings = Settings.model_validate(
        {"agent": {"workspace": {"enabled": True, "root_dir": str(target)}}}
    )

    runtime = build_workspace(settings)
    assert runtime is not None
    with pytest.raises(WorkspaceConfigurationError, match="not-a-dir"):
        runtime.ensure_root()


def _example_config(tmp_path: Path, **workspace_overrides: object) -> None:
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
    data["agent"]["workspace"].update(workspace_overrides)
    (tmp_path / "config.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )


def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "test-password")


def test_info_shows_disabled_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _env(monkeypatch)
    get_settings.cache_clear()
    _example_config(tmp_path)

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code == 0
    assert "工作区: 未启用" in result.output
    assert "根目录: data/workspaces/<world_id>" in result.output
    assert "租约" not in result.output
    assert "工作区工具: 未启用" in result.output


def test_info_shows_enabled_status_and_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _env(monkeypatch)
    get_settings.cache_clear()
    _example_config(tmp_path, enabled=True, lock_lease_seconds=90)

    result = CliRunner().invoke(cli, ["info"])

    assert result.exit_code == 0
    assert "工作区: 已启用" in result.output
    assert "文件工具: 8 个（需 mcai.workspace）" in result.output
    assert "agent.workspace.lock_lease_seconds 已弃用" in result.output
    assert "workspace_lock" not in result.output and "workspace_unlock" not in result.output
    assert "workspace_status" in result.output
