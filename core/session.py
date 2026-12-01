"""运行时玩家/对话标识与轻量状态容器。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from uuid import UUID

DEFAULT_PLAYER_KEY = "__anonymous__"
DEFAULT_CONVERSATION_ID = "default"

SessionKey = tuple[UUID, str, str]
SessionLockKey = tuple[UUID, str]


def normalize_conversation_id(conversation_id: str | None) -> str:
    value = (conversation_id or DEFAULT_CONVERSATION_ID).strip()
    return value or DEFAULT_CONVERSATION_ID


def make_session_key(
    connection_id: UUID,
    player_name: str | None,
    conversation_id: str | None = None,
) -> SessionKey:
    return (
        connection_id,
        player_name or DEFAULT_PLAYER_KEY,
        normalize_conversation_id(conversation_id),
    )


def make_session_lock_key(
    connection_id: UUID,
    player_name: str | None,
) -> SessionLockKey:
    return (connection_id, player_name or DEFAULT_PLAYER_KEY)


@dataclass
class PlayerRuntime:
    """单个玩家在一条连接上的最小运行时状态。"""

    player_name: str
    continuous_mode: bool = False
    context_enabled: bool = True
    current_provider: str | None = None
    active_conversation_id: str = DEFAULT_CONVERSATION_ID
    pending_runs: int = 0

    def conversation(self) -> str:
        return normalize_conversation_id(self.active_conversation_id)


@dataclass
class ConnectionRuntime:
    """一条 SDK 连接上的宿主状态。"""

    connection_id: UUID
    authenticated: bool = False
    players: dict[str, PlayerRuntime] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def player(self, player_name: str) -> PlayerRuntime:
        key = player_name.strip() or DEFAULT_PLAYER_KEY
        runtime = self.players.get(key)
        if runtime is None:
            runtime = PlayerRuntime(player_name=key)
            self.players[key] = runtime
        return runtime
