"""命令冒烟断言：经真实 Gateway、SDK 分片和日志脱敏，离线验证回执。"""

import asyncio
import json
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from mcbe_ws_sdk import ConnectionState
from structlog.testing import capture_logs

from config.logging import _redact_login_fields
from config.settings import Settings
from services.agent.application import AgentApplication
from services.agent.contracts import SnapshotBinding
from services.auth.jwt_handler import JWTHandler
from services.gateway.command_handlers import HostCommandHandlers
from services.gateway.events import EventBusRegistry
from services.gateway.session_store import HostSessionStore
from services.gateway.settings_map import build_gateway_settings
from tools.smoke import device_smoke, run_smoke


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> run_smoke.Runner:
    monkeypatch.setattr(run_smoke, "read_env_file", lambda: {})
    monkeypatch.setattr(run_smoke, "load_json_config", lambda: {})
    r = run_smoke.Runner(run_smoke.build_config(["--no-dev-mode"]))
    r.logs = run_smoke.LogBuffer([])
    monkeypatch.setattr(run_smoke, "poll_until", lambda probe, *args, **kwargs: probe())
    return r


def test_commands_through_gateway_and_sdk(
    tmp_path: Path, runner: run_smoke.Runner, monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings()
    settings.storage.conversations_dir = tmp_path / "conversations"
    settings.storage.tokens_file = tmp_path / "tokens.json"
    settings.auth.default_password = runner.password = "fake@ai-password"
    settings.auth.jwt_secret = "test-only-key-" * 3
    sessions = HostSessionStore(dev_mode=False)
    app = AgentApplication(settings, SnapshotBinding())
    handlers = HostCommandHandlers(
        settings=settings, jwt_handler=JWTHandler(settings), sessions=sessions,
        buses=EventBusRegistry(), agent_app=app, flow=build_gateway_settings(settings).flow,
        log_raw=True,
    )

    async def send(payload: str) -> None:
        assert len(json.loads(payload)["body"]["commandLine"].encode()) <= 461

    state = ConnectionState(id=uuid4(), send_payload=send, send_bulk=send)
    runner.connection_id = str(state.id)
    sessions.create(state.id)

    with asyncio.Runner() as loop:
        def submit(message: str) -> None:
            parsed = handlers.commands.registry.resolve_parsed(message)
            assert parsed is not None
            with capture_logs() as events:
                loop.run(handlers.handle_command(state, parsed, player_name="Alice"))
            lines = [json.dumps(_redact_login_fields(None, "info", e)) for e in events
                     if e["event"] == "websocket_response_sent"]
            if message == "#help":
                assert len(lines) > 1
            runner.logs.raw_lines.extend(lines + lines)  # stdout + websocket.log

        monkeypatch.setattr(runner.game, "submit", submit)
        try:
            run_smoke.check_login(runner)
            run_smoke._check_commands(runner)
        finally:
            loop.run(app.shutdown())

    assert all(check.status == "PASS" for check in runner.checks)
    assert runner.password not in str(runner.checks)
    assert runner.shot("commands", "after_login") is None


@pytest.mark.parametrize(("source", "text"), [
    ("agent", "§a✅ 已新建对话: #2"),
    ("agent_chunked", "§a✅ 已新建对话: #2"),
    ("command_reply", "§a已新建对话: #2"),
    ("command_reply", "§a✅ 已新建对话: #20"),
    ("agent", "§a聊天 text.done"),
])
def test_commands_reject_chat_and_wrong_id(
    runner: run_smoke.Runner, monkeypatch: pytest.MonkeyPatch, source: str, text: str,
) -> None:
    def submit(message: str) -> None:
        payload = json.dumps({"rawtext": [{"text": text}]})
        runner.logs.raw_lines.append(json.dumps({
            "event": "websocket_response_sent", "command_line": f"tellraw Alice {payload}",
            "source": source,
        }))

    monkeypatch.setattr(runner.game, "submit", submit)
    with pytest.raises(run_smoke.SmokeError, match="未见预期"):
        run_smoke.send_and_expect(runner, "#new", "已新建对话: #2", level="success")


def test_login_errors_hide_input(runner: run_smoke.Runner, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(message: str) -> None:
        raise run_smoke.SmokeError(message)

    monkeypatch.setattr(runner.game, "submit", fail)
    with pytest.raises(run_smoke.SmokeError, match="^发送命令失败$"):
        run_smoke.send_and_expect(runner, "#login fake-password", "登录成功")


@pytest.mark.parametrize(("source", "message", "detail"), [
    ("agent_error", "§c模型调用失败（LLM_ERROR）", "Host 返回错误"),
    ("agent_error_chunked", "§a发生错误", "Host 返回错误"),
    ("command_reply", "§c请先登录", "#login"),
])
def test_device_chat_failure_never_counts_as_an_answer(
    source: str, message: str, detail: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def event(kind: str, text: str) -> dict[str, str]:
        payload = json.dumps({"rawtext": [{"text": text}]})
        return {
            "event": "websocket_response_sent", "command_type": "tellraw",
            "connection_id": "A", "source": kind, "command_line": f"tellraw Alice {payload}",
            "timestamp": "2026-12-06T00:00:01.000000Z",
        }

    events = [event("agent", "部分回答"), event(source, message)]
    monkeypatch.setattr(device_smoke, "_events_since", lambda *_: events)
    monkeypatch.setattr(device_smoke, "load_json_config", lambda: {})
    game = Mock(connection_id="A", adb_keyboard=True)
    game.submit.return_value = 0.0
    result = device_smoke.run_case(Mock(), game, Mock(reply_timeout=1), "AI 你好")
    assert result["status"] == "FAIL" and detail in result["detail"]
    assert "first_token_ms" not in result


@pytest.mark.parametrize("separator", [" ", ":", "=", "：", "＝"])
def test_device_rejects_credentials_before_printing(
    separator: str, capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        device_smoke.build_config(["--dry-run", "--message", f"AI #LOGIN{separator}fake-password@ai"])
    assert "fake-password" not in capsys.readouterr().err


@pytest.mark.parametrize("ready", [True, False])
def test_reconnect_requires_new_ready(
    runner: run_smoke.Runner, monkeypatch: pytest.MonkeyPatch, ready: bool,
) -> None:
    runner.connection_id = "old"

    def relaunch(*args: str, check: bool) -> str:
        for cid in (["old", "new"] if ready else ["old"]):
            runner.logs.raw_lines.append(json.dumps({"event": "admission_ready", "connection_id": cid}))
        return ""

    monkeypatch.setattr(runner.adb, "shell", relaunch)
    monkeypatch.setattr(runner.game, "ensure_foreground", lambda: False)
    run_smoke._check_reconnect(runner)
    assert runner.connection_id == ("new" if ready else None)
    assert runner.checks[0].status == ("PASS" if ready else "MANUAL")
    assert runner.checks[1].status == "MANUAL"
