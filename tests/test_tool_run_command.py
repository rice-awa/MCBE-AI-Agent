"""run_command 工具的离线测试。"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from services.agent.contracts import (
    CommandExecutor,
    CommandOutcome,
    CommandStatus,
    SnapshotBinding,
    WorldQueryOutcome,
)
from services.agent.tools import AgentDeps, run_command
from services.agent.wiki import UnavailableWikiGateway


class FakeWorld:
    def __init__(self, outcome: CommandOutcome | None = None, error: Exception | None = None) -> None:
        self.calls: list[dict[str, object]] = []
        self.outcome = outcome
        self.error = error

    async def run_command(
        self,
        connection_id,
        player_name,
        *,
        command,
        executor,
    ) -> CommandOutcome:
        self.calls.append(
            {
                "connection_id": connection_id,
                "player_name": player_name,
                "command": command,
                "executor": executor,
            }
        )
        if self.error is not None:
            raise self.error
        assert self.outcome is not None
        return self.outcome

    async def fetch_look_block(self, *args, **kwargs) -> WorldQueryOutcome:  # pragma: no cover
        raise AssertionError("not used")

    async def fetch_inventory(self, *args, **kwargs) -> WorldQueryOutcome:  # pragma: no cover
        raise AssertionError("not used")

    async def find_entities(self, *args, **kwargs) -> WorldQueryOutcome:  # pragma: no cover
        raise AssertionError("not used")


def make_ctx(world: FakeWorld, denylist: tuple[str, ...] = ()) -> SimpleNamespace:
    deps = AgentDeps(
        connection_id=uuid4(),
        player_name="Alex",
        snapshots=SnapshotBinding(),
        world=world,
        wiki=UnavailableWikiGateway(),
        command_denylist=denylist,
        capabilities=lambda: frozenset({"mcai.command"}),
    )
    return SimpleNamespace(deps=deps, tool_call_id="test")


@pytest.mark.asyncio
async def test_server_executor_is_passed_through() -> None:
    world = FakeWorld(
        CommandOutcome(
            status=CommandStatus.OK,
            executor=CommandExecutor.SERVER,
            command="time set day",
            success_count=1,
        )
    )
    result = await run_command(make_ctx(world), "/time set day")
    assert result["ok"] is True
    assert result["status"] == "ok"
    assert result["executor"] == "server"
    assert world.calls[0]["command"] == "time set day"
    assert world.calls[0]["executor"] is CommandExecutor.SERVER


@pytest.mark.asyncio
async def test_addon_executor_is_passed_through() -> None:
    world = FakeWorld(
        CommandOutcome(
            status=CommandStatus.OK,
            executor=CommandExecutor.ADDON,
            command="tp @s 0 0 0",
        )
    )
    result = await run_command(make_ctx(world), "tp @s 0 0 0", executor="addon")
    assert result["executor"] == "addon"
    assert world.calls[0]["executor"] is CommandExecutor.ADDON


@pytest.mark.asyncio
async def test_denylist_blocks_before_gateway() -> None:
    world = FakeWorld()
    result = await run_command(make_ctx(world, ("op",)), "op Alex")
    assert result["ok"] is False
    assert result["status"] == "denied"
    assert world.calls == []


@pytest.mark.asyncio
async def test_denylist_sees_execute_run() -> None:
    world = FakeWorld()
    result = await run_command(
        make_ctx(world, ("setblock",)),
        "execute as @a run setblock ~ ~ ~ stone",
    )
    assert result["status"] == "denied"
    assert world.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("executor", ["server", "addon"])
async def test_empty_command_is_not_executed(executor) -> None:
    world = FakeWorld()
    result = await run_command(make_ctx(world), "  /  ", executor=executor)
    assert result["executor"] == executor and result["command"] == ""
    assert result["status"] == "not_executed"
    assert world.calls == []


@pytest.mark.asyncio
async def test_invalid_executor_is_not_executed() -> None:
    world = FakeWorld()
    result = await run_command(make_ctx(world), "say hi", executor="magic")
    assert result["status"] == "not_executed"
    assert world.calls == []


@pytest.mark.asyncio
async def test_gateway_exception_becomes_failed() -> None:
    world = FakeWorld(error=RuntimeError("boom"))
    result = await run_command(make_ctx(world), "say hi")
    assert result["ok"] is False
    assert result["status"] == "failed"
    assert "RuntimeError" in str(result["message"])


@pytest.mark.parametrize("executor", ["server", "addon"])
@pytest.mark.parametrize("cause", ["permission", "disabled", "nested"])
async def test_replayed_command_is_checked_at_dispatch(executor, cause):
    world = FakeWorld()
    ctx = make_ctx(world, ("op",))
    command = "say hi"
    if cause == "permission":
        ctx.deps.capabilities = frozenset
    elif cause == "disabled":
        ctx.deps.enabled_tools = frozenset()
    else:
        command = "say hi; execute as @a run execute at @s run /OP Alex"
    result = await run_command(ctx, command, executor)
    assert result["status"] == "denied" and result["executor"] == executor
    assert not world.calls
