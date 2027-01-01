"""Agent 与世界能力适配器之间的契约。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Literal, Protocol
from uuid import UUID

if TYPE_CHECKING:
    from services.agent.script_feedback import ScriptInbox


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


class DynamicCodeStatus(StrEnum):
    """一次动态代码请求的终态。"""

    EXECUTED = "executed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    DISABLED = "disabled"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class DynamicCodeOutcome:
    """动态代码执行 / 订阅操作的结构化结果。

    ``value_preview`` / ``value_type`` / ``logs`` / ``frames`` 描述一次性执行；
    订阅与注册表操作把 Addon 返回的结构放进 ``data``。``reason`` 是稳定的失败
    原因码（如 ``WORLD_NOT_READY`` / ``GUARD_REJECTED``），``message`` 面向模型。
    """

    status: DynamicCodeStatus
    value_preview: str = ""
    value_type: str = ""
    logs: tuple[str, ...] = ()
    frames: tuple[str, ...] = ()
    message: str = ""
    reason: str = ""
    data: dict[str, object] | None = None
    execution_phase: str = "not_started"
    side_effects: str = "none"

    def as_tool_result(self) -> dict[str, object]:
        result: dict[str, object] = {
            "ok": self.status is DynamicCodeStatus.EXECUTED,
            "status": self.status.value,
            "message": self.message,
            "execution_phase": self.execution_phase,
            "side_effects": self.side_effects,
        }
        if self.reason:
            result["reason"] = self.reason
        if self.value_preview:
            result["value_preview"] = self.value_preview
        if self.value_type:
            result["value_type"] = self.value_type
        if self.logs:
            result["logs"] = list(self.logs)
        if self.frames:
            result["frames"] = list(self.frames)
        if self.data is not None:
            result["data"] = self.data
            for key in ("typecheck_status", "diagnostics", "type_profile", "truncated", "remote_receipt", "execution_id"):
                if key in self.data:
                    result[key] = self.data[key]
        return result


DeploymentTarget = Literal["world", "schedule"]


class DynamicCodeGateway(Protocol):
    """宿主实现的动态 JS 执行与订阅能力。"""

    async def script_inbox(
        self, connection_id: UUID, world_id: str | None, player_name: str, request_id: str,
        budget: int, *, conversation_id: str = "",
    ) -> ScriptInbox | None: ...

    async def reconcile_faults(self, connection_id: UUID, world_id: str | None, player_name: str,
                               conversation_id: str) -> None: ...

    def disconnect(self, connection_id: UUID) -> None: ...

    def fault_diagnosis_due(self, connection_id: UUID, player_name: str, conversation_id: str) -> bool:
        ...

    async def start_fault_diagnosis(
        self, connection_id: UUID, world_id: str | None, player_name: str,
        conversation_id: str, request_id: str, budget: int,
    ) -> ScriptInbox | None: ...

    async def execute(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        code: str,
        mode: str,
        deployment_id: str | None = None,
        turn_id: str = "",
        execution_id: str = "",
        command_allowed: bool = True,
    ) -> DynamicCodeOutcome: ...

    async def subscribe(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        key: str,
        signal: str,
        code: str,
        temporary: bool = False,
        request_id: str = "",
    ) -> DynamicCodeOutcome: ...

    async def cleanup(self, player_name: str, request_id: str) -> DynamicCodeOutcome: ...

    async def put_deployment(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        deployment_id: str,
        signal: str = "",
        code: str,
        request_id: str = "",
        kind: str = "event",
    ) -> DynamicCodeOutcome: ...

    async def put_workspace_deployment(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        deployment_id: str,
        code: str,
        request_id: str = "",
        execution_id: str = "",
    ) -> DynamicCodeOutcome: ...

    async def list_deployments(
        self, connection_id: UUID, player_name: str, *, conversation_id: str = ""
    ) -> DynamicCodeOutcome: ...

    async def disable_deployment(
        self, connection_id: UUID, player_name: str, *, deployment_id: str,
        target: DeploymentTarget = "world",
    ) -> DynamicCodeOutcome: ...

    async def delete_deployment(
        self, connection_id: UUID, player_name: str, *, deployment_id: str,
        target: DeploymentTarget = "world",
    ) -> DynamicCodeOutcome: ...

    async def unsubscribe(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        key: str,
    ) -> DynamicCodeOutcome: ...

    async def list_subscriptions(
        self, connection_id: UUID, player_name: str, *, conversation_id: str = ""
    ) -> DynamicCodeOutcome: ...


class DynamicCodeBinding:
    """晚绑定动态代码能力；未绑定期间的请求返回 ``UNAVAILABLE``。"""

    def __init__(self) -> None:
        self._gateway: DynamicCodeGateway | None = None

    async def script_inbox(
        self, connection_id: UUID, world_id: str | None, player_name: str, request_id: str,
        budget: int, *, conversation_id: str = "",
    ) -> ScriptInbox | None:
        if self._gateway is None:
            return None
        return await self._gateway.script_inbox(
            connection_id, world_id, player_name, request_id, budget,
            conversation_id=conversation_id,
        )

    async def reconcile_faults(self, connection_id: UUID, world_id: str | None, player_name: str,
                               conversation_id: str) -> None:
        if self._gateway is not None:
            await self._gateway.reconcile_faults(connection_id, world_id, player_name, conversation_id)

    def disconnect(self, connection_id: UUID) -> None:
        if self._gateway is not None:
            self._gateway.disconnect(connection_id)

    def fault_diagnosis_due(self, connection_id: UUID, player_name: str, conversation_id: str) -> bool:
        return (self._gateway is not None
                and self._gateway.fault_diagnosis_due(connection_id, player_name, conversation_id))

    async def start_fault_diagnosis(
        self, connection_id: UUID, world_id: str | None, player_name: str,
        conversation_id: str, request_id: str, budget: int,
    ) -> ScriptInbox | None:
        if self._gateway is None:
            return None
        return await self._gateway.start_fault_diagnosis(
            connection_id, world_id, player_name, conversation_id, request_id, budget
        )

    def bind(self, gateway: DynamicCodeGateway) -> None:
        self._gateway = gateway

    @staticmethod
    def _unavailable(message: str = "动态 JS 执行能力尚未就绪") -> DynamicCodeOutcome:
        return DynamicCodeOutcome(
            status=DynamicCodeStatus.UNAVAILABLE,
            reason="UNAVAILABLE",
            message=message,
        )

    async def execute(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        code: str,
        mode: str,
        deployment_id: str | None = None,
        turn_id: str = "",
        execution_id: str = "",
        command_allowed: bool = True,
    ) -> DynamicCodeOutcome:
        gateway = self._gateway
        if gateway is None:
            return self._unavailable()
        return await gateway.execute(
            connection_id, player_name, code=code, mode=mode,
            deployment_id=deployment_id, turn_id=turn_id, execution_id=execution_id,
            command_allowed=command_allowed,
        )

    async def subscribe(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        key: str,
        signal: str,
        code: str,
        temporary: bool = False,
        request_id: str = "",
    ) -> DynamicCodeOutcome:
        gateway = self._gateway
        if gateway is None:
            return self._unavailable()
        return await gateway.subscribe(
            connection_id,
            player_name,
            key=key,
            signal=signal,
            code=code,
            temporary=temporary,
            request_id=request_id,
        )

    async def cleanup(self, player_name: str, request_id: str) -> DynamicCodeOutcome:
        gateway = self._gateway
        if gateway is None:
            return self._unavailable()
        return await gateway.cleanup(player_name, request_id)

    async def put_deployment(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        deployment_id: str,
        signal: str = "",
        code: str,
        request_id: str = "",
        kind: str = "event",
    ) -> DynamicCodeOutcome:
        gateway = self._gateway
        if gateway is None:
            return self._unavailable()
        return await gateway.put_deployment(
            connection_id,
            player_name,
            deployment_id=deployment_id,
            signal=signal,
            code=code,
            request_id=request_id,
            kind=kind,
        )

    async def put_workspace_deployment(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        deployment_id: str,
        code: str,
        request_id: str = "",
        execution_id: str = "",
    ) -> DynamicCodeOutcome:
        gateway = self._gateway
        if gateway is None:
            return self._unavailable()
        return await gateway.put_workspace_deployment(
            connection_id, player_name, deployment_id=deployment_id, code=code,
            request_id=request_id, execution_id=execution_id,
        )

    async def list_deployments(
        self, connection_id: UUID, player_name: str, *, conversation_id: str = ""
    ) -> DynamicCodeOutcome:
        gateway = self._gateway
        if gateway is None:
            return self._unavailable()
        return await gateway.list_deployments(connection_id, player_name, conversation_id=conversation_id)

    async def disable_deployment(
        self, connection_id: UUID, player_name: str, *, deployment_id: str,
        target: DeploymentTarget = "world",
    ) -> DynamicCodeOutcome:
        gateway = self._gateway
        if gateway is None:
            return self._unavailable()
        return await gateway.disable_deployment(
            connection_id, player_name, deployment_id=deployment_id, target=target
        )

    async def delete_deployment(
        self, connection_id: UUID, player_name: str, *, deployment_id: str,
        target: DeploymentTarget = "world",
    ) -> DynamicCodeOutcome:
        gateway = self._gateway
        if gateway is None:
            return self._unavailable()
        return await gateway.delete_deployment(
            connection_id, player_name, deployment_id=deployment_id, target=target
        )

    async def unsubscribe(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        key: str,
    ) -> DynamicCodeOutcome:
        gateway = self._gateway
        if gateway is None:
            return self._unavailable()
        return await gateway.unsubscribe(connection_id, player_name, key=key)

    async def list_subscriptions(
        self, connection_id: UUID, player_name: str, *, conversation_id: str = ""
    ) -> DynamicCodeOutcome:
        gateway = self._gateway
        if gateway is None:
            return self._unavailable()
        return await gateway.list_subscriptions(connection_id, player_name, conversation_id=conversation_id)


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

    async def world_identity(self, connection_id: UUID) -> str | None:
        resolve = getattr(self._gateway, "world_identity", None)
        return await resolve(connection_id) if resolve is not None else None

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
