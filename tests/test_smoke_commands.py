"""命令冒烟断言：经真实 Gateway、SDK 分片和日志脱敏，离线验证回执。"""

import json
from pathlib import Path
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


@pytest.mark.asyncio
async def test_commands_through_gateway_and_sdk(tmp_path: Path) -> None:
    settings = Settings()
    settings.storage.conversations_dir = tmp_path / "conversations"
    settings.storage.tokens_file = tmp_path / "tokens.json"
    settings.auth.default_password = "fake@ai-password"
    settings.auth.jwt_secret = "test-only-key-" * 3
    settings.permissions.file = str(tmp_path / "permissions.json")
    settings.permissions.path.write_text('{"users":{"Alice":{"role":"builder"}}}')
    sessions = HostSessionStore(dev_mode=False)
    app = AgentApplication(settings, SnapshotBinding())
    handlers = HostCommandHandlers(
        settings=settings, jwt_handler=JWTHandler(settings), sessions=sessions,
        buses=EventBusRegistry(), agent_app=app, flow=build_gateway_settings(settings).flow,
        log_raw=True,
    )

    commands: list[str] = []

    async def send(payload: str) -> None:
        line = json.loads(payload)["body"]["commandLine"]
        assert len(line.encode()) <= 400
        commands.append(line)

    state = ConnectionState(id=uuid4(), send_payload=send, send_bulk=send)
    sessions.create(state.id)

    async def submit(message: str, expected: str) -> None:
        commands.clear()
        parsed = handlers.commands.registry.resolve_parsed(message)
        assert parsed is not None
        with capture_logs() as events:
            await handlers.handle_command(state, parsed, player_name="Alice")
        for event in events:
            assert settings.auth.default_password not in str(_redact_login_fields(None, "info", event))
        if message == "#help":
            assert len(commands) > 1
        parts = []
        for line in commands:
            assert line.startswith("tellraw ") and not line.startswith("tellraw @a ")
            parts.extend(json.loads(line[line.index("{"):])["rawtext"])
        assert expected in "".join(part["text"] for part in parts)

    try:
        await submit("#login wrong@ai-password", "密码错误")
        await submit(f"#login {settings.auth.default_password}", "登录成功")
        await submit("#help", "#session new")
        await submit("#help session", "#resume")
        await submit("#session new", "已新建对话: #1")
        await submit("#new", "已新建对话: #2")
        for prefix, target in (("#session ", 1), ("#", 2)):
            await submit(f"{prefix}resume {target}", f"已切换到对话: #{target}")
            await submit(f"{prefix}list", f"#{target} [当前]")
        for use, listing in (("#model use main", "#model list"), ("#use main", "#models")):
            await submit(use, "已切换到模型实例: main")
            await submit(listing, "main (当前)")
        await submit("#stop", "当前没有正在运行的请求")
    finally:
        await app.shutdown()
