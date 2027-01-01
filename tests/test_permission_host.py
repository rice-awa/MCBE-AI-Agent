"""同一 Host 中，命令、Agent 和已下发脚本的回调观察同一份授权。"""

from pathlib import Path
from uuid import uuid4

from mcbe_ws_sdk import CapabilityContext
from test_dynamic_js_gateway import FakeWorld

import cli
from config.settings import Settings


def _settings(path: Path) -> Settings:
    return Settings.model_validate({
        "auth": {"admins": ["Owner"]},
        "agent": {"mcp": {"enabled": False}, "dynamic_js": {
            "enabled": True, "audit_file": str(path / "audit.jsonl"),
        }},
        "permissions": {"file": str(path / "config" / "permissions.json")},
        "storage": {
            "tokens_file": str(path / "tokens.json"), "conversations_dir": str(path / "history"),
            "broadcast_file": str(path / "broadcast.json"),
        },
    })


async def test_callback_rechecks_same_host_policy(tmp_path: Path) -> None:
    app = cli.Application(_settings(tmp_path))
    service = app.permissions
    gateway = app.ws_server
    assert app.agent_app._permissions is gateway.handlers._permissions is service
    assert gateway.business._permissions is gateway.dynamic_code._permissions is service
    assert not app.settings.permissions.path.exists()
    world = FakeWorld()
    gateway.business.bind_world(world)
    cid, wid = uuid4(), str(uuid4())
    app.agent_app._world_ids[cid] = wid
    gateway.sessions.create(cid)
    player = gateway.sessions.player(cid, "Steve")
    player.authenticated = True
    context = CapabilityContext(connection_id=str(cid))

    async def command(text: str = "say hi") -> dict:
        return await gateway.business._handle_command_request(
            "host.command.request", {"player": "Steve", "command": text}, context,
        )

    try:
        await service.update("Owner", "Steve", "role", role="builder", guard=lambda: True)
        assert (await command())["reason"] == "FORBIDDEN"
        await service.update("Owner", "Steve", "role", role="developer", guard=lambda: True)
        assert (await command())["ok"]
        app.settings.agent.dynamic_js.allow_commands = False
        assert (await command())["reason"] == "DISABLED"
        app.settings.agent.dynamic_js.allow_commands = True
        app.settings.agent.command_denylist = ["kill"]
        assert (await command("execute as @a run kill @s"))["reason"] == "COMMAND_DENIED"
        await service.update("Owner", "Steve", "set", world_id=wid,
                             node="mcai.command", value=False, guard=lambda: True)
        assert (await command())["reason"] == "FORBIDDEN"
        assert len(world.calls) == 1
    finally:
        await app.agent_app.shutdown()
