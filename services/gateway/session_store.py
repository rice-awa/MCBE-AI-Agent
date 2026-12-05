"""Host-owned per-connection / per-player runtime state.

The SDK owns the connection: its id, transport and protocol.  The host owns
what each connection and player is currently doing: authentication, continuous
mode, context switch, selected provider instance and active conversation.

``core.session.ConnectionRuntime`` already models this shape (including
``PlayerRuntime``), so the store only needs to create / look up / remove those
runtimes keyed by connection UUID.  It must not cache provider or conversation
state on the connection itself; every lookup is explicitly per player.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

from core.session import DEFAULT_PLAYER_KEY, ConnectionRuntime, PlayerRuntime


class HostSessionStore:
    """Create / lookup / remove ``ConnectionRuntime`` by connection id."""

    def __init__(self, *, dev_mode: bool = False) -> None:
        self._sessions: dict[UUID, ConnectionRuntime] = {}
        self._dev_mode = dev_mode

    @property
    def dev_mode(self) -> bool:
        return self._dev_mode

    def create(self, connection_id: UUID) -> ConnectionRuntime:
        """Create the runtime (or return the existing one)."""
        existing = self._sessions.get(connection_id)
        if existing is not None:
            return existing
        runtime = ConnectionRuntime(connection_id=connection_id)
        self._sessions[connection_id] = runtime
        return runtime

    def get(self, connection_id: UUID) -> ConnectionRuntime | None:
        return self._sessions.get(connection_id)

    def require(self, connection_id: UUID) -> ConnectionRuntime:
        runtime = self._sessions.get(connection_id)
        return runtime if runtime is not None else self.create(connection_id)

    def remove(self, connection_id: UUID) -> ConnectionRuntime | None:
        return self._sessions.pop(connection_id, None)

    def ids(self) -> tuple[UUID, ...]:
        return tuple(self._sessions)

    def all(self) -> tuple[ConnectionRuntime, ...]:
        return tuple(self._sessions.values())

    def __iter__(self) -> Iterator[ConnectionRuntime]:
        return iter(self._sessions.values())

    def __len__(self) -> int:
        return len(self._sessions)

    def player(self, connection_id: UUID, player_name: str) -> PlayerRuntime:
        """Return the per-player runtime, creating it if needed.

        In ``dev_mode`` a player is authenticated as soon as the runtime is
        created.  The flag lives on ``PlayerRuntime``; a connection is never
        itself authenticated, so one player cannot authenticate another.
        """
        runtime = self.require(connection_id)
        key = player_name.strip() or DEFAULT_PLAYER_KEY
        existing = runtime.players.get(key)
        if existing is not None:
            return existing
        player = runtime.player(player_name)
        if self._dev_mode:
            player.authenticated = True
        return player


__all__ = ["HostSessionStore"]
