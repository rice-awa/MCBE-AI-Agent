"""只读世界工具的离线测试。"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from services.agent.contracts import (
    CommandOutcome,
    SnapshotBinding,
    SnapshotStatus,
    WorldQueryOutcome,
)
from services.agent.tools import AgentDeps
from services.agent.tools_world import find_entities, get_inventory_snapshot, get_look_block
from services.agent.wiki import UnavailableWikiGateway


class FakeWorld:
    def __init__(self, outcome: WorldQueryOutcome | None = None, error: Exception | None = None) -> None:
        self.outcome = outcome
        self.error = error
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def fetch_look_block(self, connection_id, player_name, **kwargs) -> WorldQueryOutcome:
        self.calls.append(("look", {"player_name": player_name, **kwargs}))
        if self.error is not None:
            raise self.error
        assert self.outcome is not None
        return self.outcome

    async def fetch_inventory(self, connection_id, player_name) -> WorldQueryOutcome:
        self.calls.append(("inventory", {"player_name": player_name}))
        if self.error is not None:
            raise self.error
        assert self.outcome is not None
        return self.outcome

    async def find_entities(self, connection_id, player_name, **kwargs) -> WorldQueryOutcome:
        self.calls.append(("entities", {"player_name": player_name, **kwargs}))
        if self.error is not None:
            raise self.error
        assert self.outcome is not None
        return self.outcome

    async def run_command(self, *args, **kwargs) -> CommandOutcome:  # pragma: no cover
        raise AssertionError("not used")


def make_ctx(world: FakeWorld) -> SimpleNamespace:
    deps = AgentDeps(
        connection_id=uuid4(),
        player_name="Alex",
        snapshots=SnapshotBinding(),
        world=world,
        wiki=UnavailableWikiGateway(),
    )
    return SimpleNamespace(deps=deps)


def ok(data: dict[str, object]) -> WorldQueryOutcome:
    return WorldQueryOutcome(
        status=SnapshotStatus.OK,
        target="Alex",
        data=data,
    )


@pytest.mark.asyncio
async def test_look_block_clamps_distance_and_uses_bound_player() -> None:
    world = FakeWorld(ok({"hit": True}))
    result = await get_look_block(make_ctx(world), max_distance=999)
    assert result["ok"] is True
    assert world.calls[0][1]["player_name"] == "Alex"
    assert world.calls[0][1]["max_distance"] == 32


@pytest.mark.asyncio
async def test_look_block_minimum_distance() -> None:
    world = FakeWorld(ok({"hit": False}))
    await get_look_block(make_ctx(world), max_distance=0)
    assert world.calls[0][1]["max_distance"] == 1


@pytest.mark.asyncio
async def test_inventory_uses_bound_player() -> None:
    world = FakeWorld(ok({"inventories": []}))
    result = await get_inventory_snapshot(make_ctx(world))
    assert result["status"] == "ok"
    assert world.calls[0] == ("inventory", {"player_name": "Alex"})


@pytest.mark.asyncio
async def test_find_entities_requires_type_and_clamps_radius() -> None:
    world = FakeWorld(ok({"entities": []}))
    rejected = await find_entities(make_ctx(world), entity_type="  ")
    assert rejected["status"] == "not_executed"
    assert world.calls == []

    await find_entities(make_ctx(world), entity_type="minecraft:zombie", radius=999)
    assert world.calls[0][1]["radius"] == 128
    assert world.calls[0][1]["player_name"] == "Alex"


@pytest.mark.asyncio
async def test_non_ok_gateway_outcome_is_passed_through() -> None:
    world = FakeWorld(
        WorldQueryOutcome(
            status=SnapshotStatus.UNAVAILABLE,
            target="Alex",
            message="附加包没有提供视线方块能力。",
        )
    )

    result = await get_look_block(make_ctx(world))

    assert result == {
        "ok": False,
        "status": "unavailable",
        "target": "Alex",
        "message": "附加包没有提供视线方块能力。",
    }


@pytest.mark.asyncio
async def test_world_exception_becomes_failed() -> None:
    world = FakeWorld(error=RuntimeError("boom"))
    result = await get_look_block(make_ctx(world))
    assert result["ok"] is False
    assert result["status"] == "failed"
    assert "RuntimeError" in str(result["message"])
