"""Host 启动边界：自动准备脚本预检，隔离安装失败。"""

from unittest.mock import Mock

import pytest
from click.testing import CliRunner

import cli
from config.settings import Settings
from services.agent.preflight import prepare


@pytest.mark.parametrize("enabled,tools,needed", [
    (False, None, False),
    (True, ["list_js_subscriptions", "unsubscribe_js"], False),
    (True, ["execute_js"], True),
    (True, ["run_workspace"], True),
])
def test_serve_prepares_only_registered_script_entries(monkeypatch, enabled, tools, needed):
    settings = Settings.model_validate({"agent": {
        "mcp": {"enabled": False}, "dynamic_js": {"enabled": enabled},
        "workspace": {"enabled": True}, "enabled_tools": tools,
    }})
    calls = []
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(cli, "setup_logging", Mock())
    monkeypatch.setattr("config.observability.setup_logfire", Mock())
    monkeypatch.setattr(prepare, "is_ready", lambda: False)
    monkeypatch.setattr(prepare, "install", lambda: calls.append("install"))

    async def run(settings):
        calls.append("listen")

    monkeypatch.setattr(cli, "_run", run)
    result = CliRunner().invoke(cli.cli, ["serve"])
    assert result.exit_code == 0, result.output
    assert calls == (["install", "listen"] if needed else ["listen"])
    assert ("静态检查" in result.output) is needed


def test_ready_reused_and_failed_setup_does_not_stop_chat(monkeypatch):
    settings = Settings.model_validate({"agent": {"dynamic_js": {"enabled": True}}})
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(cli, "setup_logging", Mock())
    monkeypatch.setattr("config.observability.setup_logfire", Mock())
    started = []

    async def run(settings):
        started.append(True)

    monkeypatch.setattr(cli, "_run", run)
    install = Mock(side_effect=OSError("do not print raw npm errors"))
    monkeypatch.setattr(prepare, "install", install)
    monkeypatch.setattr(prepare, "is_ready", lambda: True)
    assert CliRunner().invoke(cli.cli, ["serve"]).exit_code == 0
    install.assert_not_called()
    monkeypatch.setattr(prepare, "is_ready", lambda: False)
    result = CliRunner().invoke(cli.cli, ["serve"])
    assert result.exit_code == 0
    install.assert_called_once()
    assert started == [True, True]
    assert "静态检查不可用" in result.output and "prepare.py" in result.output
    assert "将跳过类型检查" in result.output
    assert "raw npm" not in result.output


def test_info_never_installs(monkeypatch):
    settings = Settings.model_validate({"agent": {
        "mcp": {"enabled": False}, "dynamic_js": {"enabled": True},
    }})
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(prepare, "is_ready", lambda: False)
    install = Mock()
    monkeypatch.setattr(prepare, "install", install)
    result = CliRunner().invoke(cli.cli, ["info"])
    assert result.exit_code == 0, result.output
    assert "未就绪，serve 启动时将自动安装" in result.output
    install.assert_not_called()


def test_failed_repair_preserves_existing_installation(tmp_path, monkeypatch):
    import subprocess

    root = tmp_path / "preflight"
    modules = root / "node_modules"
    modules.mkdir(parents=True)
    (modules / ".verified").write_text("old")
    for name in ("package.json", "package-lock.json"):
        (root / name).write_text("{}")
    monkeypatch.setattr(prepare, "ROOT", root)
    monkeypatch.setattr(prepare.shutil, "which", lambda name: name)
    runner = Mock(side_effect=subprocess.TimeoutExpired("npm", 60))
    monkeypatch.setattr(prepare.subprocess, "run", runner)
    with pytest.raises(subprocess.TimeoutExpired):
        prepare.install(offline=True)
    args = runner.call_args.args[0]
    assert "--ignore-scripts" in args and "--offline" in args
    assert runner.call_args.kwargs["cwd"] != root
    assert (modules / ".verified").read_text() == "old"
