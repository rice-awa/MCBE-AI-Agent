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


class CommandExecutor(StrEnum):
    """命令执行通道。"""

    SERVER = "server"
    ADDON = "addon"


class CommandStatus(StrEnum):
    """一次命令执行的终态。"""

    OK = "ok"
    DENIED = "denied"
    UNAVAILABLE = "unavailable"
    NOT_EXECUTED = "not_executed"
    FAILED = "failed"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class WorldQueryOutcome:
    """只读世界查询的结构化结果。"""

    status: SnapshotStatus
    target: str
    data: dict[str, object] | None = None
    message: str = ""

    def as_tool_result(self) -> dict[str, object]:
        result: dict[str, object] = {
            "ok": self.status is SnapshotStatus.OK,
            "status": self.status.value,
            "target": self.target,
            "message": self.message,
        }
        if self.data is not None:
            result["data"] = self.data
        return result


@dataclass(frozen=True, slots=True)
class CommandOutcome:
    """一次命令执行的结构化结果。"""

    status: CommandStatus
    executor: CommandExecutor
    command: str
    output: str = ""
    success_count: int | None = None
    message: str = ""

    def as_tool_result(self) -> dict[str, object]:
        result: dict[str, object] = {
            "ok": self.status is CommandStatus.OK,
            "status": self.status.value,
            "executor": self.executor.value,
            "command": self.command,
            "message": self.message,
        }
        if self.output:
            result["output"] = self.output
        if self.success_count is not None:
            result["success_count"] = self.success_count
        return result


class SnapshotGateway(Protocol):
    """宿主实现的世界能力适配器（当前只有本人快照）。"""

    async def fetch_player_snapshot(
        self, connection_id: UUID, player_name: str
    ) -> PlayerSnapshotOutcome: ...


class WorldGateway(Protocol):
    """宿主实现的世界查询与命令执行能力。"""

    async def fetch_look_block(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        max_distance: int,
        include_liquid_blocks: bool,
        include_passable_blocks: bool,
    ) -> WorldQueryOutcome: ...

    async def fetch_inventory(
        self, connection_id: UUID, player_name: str
    ) -> WorldQueryOutcome: ...

    async def find_entities(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        entity_type: str,
        radius: int,
    ) -> WorldQueryOutcome: ...

    async def run_command(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        command: str,
        executor: CommandExecutor,
    ) -> CommandOutcome: ...


class WikiGateway(Protocol):
    """宿主实现的 Wiki 检索能力。"""

    async def search(self, query: str, *, limit: int) -> dict[str, object]: ...

    async def get_page(
        self,
        page_name: str,
        *,
        format: str,
        offset: int,
        max_chars: int,
    ) -> dict[str, object]: ...


class WorldBinding:
    """晚绑定世界能力；未绑定期间的请求返回 ``UNAVAILABLE``。"""

    def __init__(self) -> None:
        self._gateway: WorldGateway | None = None

    def bind(self, gateway: WorldGateway) -> None:
        self._gateway = gateway

    async def fetch_look_block(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        max_distance: int,
        include_liquid_blocks: bool,
        include_passable_blocks: bool,
    ) -> WorldQueryOutcome:
        gateway = self._gateway
        if gateway is None:
            return WorldQueryOutcome(
                status=SnapshotStatus.UNAVAILABLE,
                target=player_name,
                message="世界能力尚未就绪",
            )
        return await gateway.fetch_look_block(
            connection_id,
            player_name,
            max_distance=max_distance,
            include_liquid_blocks=include_liquid_blocks,
            include_passable_blocks=include_passable_blocks,
        )

    async def fetch_inventory(
        self, connection_id: UUID, player_name: str
    ) -> WorldQueryOutcome:
        gateway = self._gateway
        if gateway is None:
            return WorldQueryOutcome(
                status=SnapshotStatus.UNAVAILABLE,
                target=player_name,
                message="世界能力尚未就绪",
            )
        return await gateway.fetch_inventory(connection_id, player_name)

    async def find_entities(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        entity_type: str,
        radius: int,
    ) -> WorldQueryOutcome:
        gateway = self._gateway
        if gateway is None:
            return WorldQueryOutcome(
                status=SnapshotStatus.UNAVAILABLE,
                target=player_name,
                message="世界能力尚未就绪",
            )
        return await gateway.find_entities(
            connection_id, player_name, entity_type=entity_type, radius=radius
        )

    async def run_command(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        command: str,
        executor: CommandExecutor,
    ) -> CommandOutcome:
        gateway = self._gateway
        if gateway is None:
            return CommandOutcome(
                status=CommandStatus.UNAVAILABLE,
                executor=executor,
                command=command,
                message="世界能力尚未就绪",
            )
        return await gateway.run_command(
            connection_id, player_name, command=command, executor=executor
        )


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
