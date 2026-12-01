"""Agent 与世界能力适配器之间的契约。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID


class SnapshotStatus(StrEnum):
    """一次快照请求的终态。"""

    OK = "ok"
    UNAVAILABLE = "unavailable"
    NOT_EXECUTED = "not_executed"
    FAILED = "failed"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class PlayerSnapshotOutcome:
    """结构化快照结果；工具层把它原样交给模型。"""

    status: SnapshotStatus
    target: str
    data: dict[str, object] | None = None
    message: str = ""

    def as_tool_result(self) -> dict[str, object]:
        result: dict[str, object] = {
            "status": self.status.value,
            "target": self.target,
            "message": self.message,
        }
        if self.data is not None:
            result["data"] = self.data
        return result


class SnapshotGateway(Protocol):
    """宿主实现的世界能力适配器（当前只有本人快照）。"""

    async def fetch_player_snapshot(
        self, connection_id: UUID, player_name: str
    ) -> PlayerSnapshotOutcome: ...


class SnapshotBinding:
    """延迟绑定：AgentApplication 先于 SDK 服务器构造。

    Gateway 在 ``McbeServer`` 建好后把真实适配器绑定进来；未绑定期间的请求
    返回 ``UNAVAILABLE``，不会阻塞或编造结果。
    """

    def __init__(self) -> None:
        self._gateway: SnapshotGateway | None = None

    def bind(self, gateway: SnapshotGateway) -> None:
        self._gateway = gateway

    async def fetch_player_snapshot(
        self, connection_id: UUID, player_name: str
    ) -> PlayerSnapshotOutcome:
        gateway = self._gateway
        if gateway is None:
            return PlayerSnapshotOutcome(
                status=SnapshotStatus.UNAVAILABLE,
                target=player_name,
                message="世界能力尚未就绪",
            )
        return await gateway.fetch_player_snapshot(connection_id, player_name)
