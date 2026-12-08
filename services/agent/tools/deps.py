"""工具共享的运行期依赖。

``AgentDeps`` 由宿主在每次运行时绑定：身份、世界能力与命令策略都在这里注入，
工具本身不接收可自由选择的玩家名。
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from config.settings import DEFAULT_COMMAND_DENYLIST
from services.agent.contracts import (
    SnapshotGateway,
    WikiGateway,
    WorldGateway,
)


@dataclass(slots=True)
class AgentDeps:
    """一次 Agent 运行绑定的身份与世界能力。"""

    connection_id: UUID
    player_name: str
    snapshots: SnapshotGateway
    world: WorldGateway
    wiki: WikiGateway
    # Fail closed: a run path that forgets to inject settings still gets the
    # default denylist instead of an unrestricted command channel.
    command_denylist: tuple[str, ...] = DEFAULT_COMMAND_DENYLIST
    # 本轮注入的 <system_remind> 文本；None 表示不注入。
    reminder_text: str | None = None


__all__ = ["AgentDeps"]
