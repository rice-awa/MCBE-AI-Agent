"""世界级工作区写锁：获取、占用、续期、过期、释放与断线清理。"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic_ai.models.function import FunctionModel

from config.settings import Settings
from services.agent.application import AgentApplication
from services.agent.contracts import PlayerSnapshotOutcome, SnapshotStatus
from services.agent.workspace_lock import WorkspaceLock


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _Snapshots:
    async def fetch_player_snapshot(
        self, connection_id: Any, player_name: str
    ) -> PlayerSnapshotOutcome:
        return PlayerSnapshotOutcome(
            status=SnapshotStatus.UNAVAILABLE, target=player_name
        )


def _settings(tmp_path: Path, *, enabled: bool = True) -> Settings:
    return Settings.model_validate(
        {
            "providers": {
                "default": "main",
                "main": {
                    "protocol": "openai-chat-completions",
                    "model": "test-model",
                },
            },
            "storage": {"conversations_dir": str(tmp_path / "conversations")},
            "agent": {
                "workspace": {
                    "enabled": enabled,
                    "root_dir": str(tmp_path / "ws"),
                    "lock_lease_seconds": 300,
                }
            },
        }
    )


def _app(tmp_path: Path, *, enabled: bool = True) -> AgentApplication:
    return AgentApplication(
        _settings(tmp_path, enabled=enabled),
        _Snapshots(),
        model_factory=lambda config: FunctionModel(
            stream_function=_never_called, model_name=config.model
        ),
    )


async def _never_called(messages: Any, info: Any) -> Any:  # pragma: no cover
    raise AssertionError("no model run expected")
    yield  # type: ignore[unreachable]


def test_invalid_lease_is_rejected() -> None:
    with pytest.raises(ValueError):
        WorkspaceLock(0)


@pytest.mark.asyncio
async def test_acquire_by_free_lock_then_second_player_is_busy() -> None:
    lock = WorkspaceLock(300)

    first = await lock.acquire("Alice")
    second = await lock.acquire("Bob")

    assert first.acquired is True
    assert first.renewed is False
    assert first.state.holder == "Alice"
    assert first.state.expires_in == pytest.approx(300)
    assert second.acquired is False
    assert second.state.holder == "Alice"
    assert await lock.held_by("Alice", first.state.lease_token)
    assert not await lock.held_by("Alice", None)
    assert not await lock.held_by("Bob", first.state.lease_token)


@pytest.mark.asyncio
async def test_same_player_renews_the_lease() -> None:
    clock = _Clock()
    lock = WorkspaceLock(100, clock=clock)

    acquired = await lock.acquire("Alice")
    clock.advance(80)
    renewed = await lock.acquire("Alice", acquired.state.lease_token)

    assert renewed.acquired is True
    assert renewed.renewed is True
    assert renewed.state.expires_in == pytest.approx(100)


@pytest.mark.asyncio
async def test_release_only_by_holder_without_force() -> None:
    lock = WorkspaceLock(300)
    acquired = await lock.acquire("Alice")

    assert await lock.release("Bob") is False
    assert await lock.held_by("Alice", acquired.state.lease_token)

    assert await lock.release("Alice") is False
    assert await lock.release("Alice", lease_token=acquired.state.lease_token) is True
    assert (await lock.status()).held is False


@pytest.mark.asyncio
async def test_expired_same_name_lease_cannot_release_new_generation() -> None:
    clock = _Clock()
    lock = WorkspaceLock(30, clock=clock)
    old = await lock.acquire("Alice")
    clock.advance(31)
    new = await lock.acquire("Alice")

    assert new.state.generation > old.state.generation
    assert new.state.lease_token != old.state.lease_token
    assert await lock.release("Alice", lease_token=old.state.lease_token) is False
    assert (await lock.status()).lease_token == new.state.lease_token


@pytest.mark.asyncio
async def test_lease_expiry_frees_the_lock() -> None:
    clock = _Clock()
    lock = WorkspaceLock(50, clock=clock)

    token = (await lock.acquire("Alice")).state.lease_token
    clock.advance(49)
    assert await lock.held_by("Alice", token)

    clock.advance(1)
    assert not await lock.held_by("Alice", token)
    assert (await lock.status()).holder is None

    second = await lock.acquire("Bob")
    assert second.acquired is True
    assert second.state.holder == "Bob"


@pytest.mark.asyncio
async def test_status_reports_remaining_lease_and_clear_resets() -> None:
    clock = _Clock()
    lock = WorkspaceLock(120, clock=clock)
    await lock.acquire("Alice")
    clock.advance(20)

    status = await lock.status()
    assert status.held is True
    assert status.holder == "Alice"
    assert status.expires_in == pytest.approx(100)

    await lock.clear()
    assert (await lock.status()).held is False


async def _bind_workspace(app: AgentApplication) -> tuple[UUID, WorkspaceLock]:
    assert app._workspaces is not None
    connection_id = uuid4()
    world_id = str(uuid4())
    app._world_ids[connection_id] = world_id
    binding = await app._workspaces.bind(world_id)
    assert binding is not None
    return connection_id, binding.runtime.lock


@pytest.mark.asyncio
async def test_cancel_player_releases_only_that_players_lock(tmp_path: Path) -> None:
    app = _app(tmp_path)
    await app.start()
    connection_id, lock = await _bind_workspace(app)
    await lock.acquire("Alice")

    await app.cancel_player(connection_id, "Bob")
    assert (await lock.status()).holder == "Alice"

    await app.cancel_player(uuid4(), "Alice")
    assert (await lock.status()).holder == "Alice"
    await app.cancel_player(connection_id, "Alice")
    assert not (await lock.status()).held
    await app.shutdown()


@pytest.mark.asyncio
async def test_cancel_connection_releases_the_players_lock(tmp_path: Path) -> None:
    app = _app(tmp_path)
    await app.start()
    connection_id, lock = await _bind_workspace(app)

    # 让应用记住该连接下的玩家，再模拟断线。
    app._active[(connection_id, "Alice")] = "c-test"
    await lock.acquire("Alice")

    await app.cancel_connection(connection_id)

    assert not (await lock.status()).held
    await app.shutdown()


@pytest.mark.asyncio
async def test_shutdown_clears_the_lock(tmp_path: Path) -> None:
    app = _app(tmp_path)
    await app.start()
    connection_id, lock = await _bind_workspace(app)
    await lock.acquire("Alice")

    await app.shutdown()

    assert (await lock.status()).held is False
