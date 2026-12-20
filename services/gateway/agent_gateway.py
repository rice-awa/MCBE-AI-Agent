"""World-capability adapter for the Agent.

The Agent asks for the current player's snapshot through
``services.agent.contracts.SnapshotGateway``.  The host fulfils that request
with an MCBEWS/2 capability call into the companion addon and classifies every
outcome instead of leaking SDK exceptions into the model tool layer.
"""

from __future__ import annotations

import asyncio
from uuid import UUID

from mcbe_ws_sdk import (
    ConnectionManager,
    FrameTooLargeError,
    NegotiationError,
    PlayerSnapshotResult,
    RemoteCallError,
    RequestClosedError,
    RequestLimitError,
    RequestTimeoutError,
    SendClosedError,
    SendQueueFullError,
    V2Bridge,
)
from pydantic import ValidationError

from config.logging import get_logger
from services.agent.contracts import (
    CommandExecutor,
    CommandOutcome,
    CommandStatus,
    PlayerSnapshotOutcome,
    SnapshotStatus,
    WorldQueryOutcome,
)

logger = get_logger(__name__)

_SNAPSHOT_METHOD = "get_player_snapshot"
#: Snapshot, query and command calls keep their original fast-failure deadline.
#: The SDK bridge timeout is shared with dynamic JS (which needs the longer
#: gateway deadline), so these callers bound their own wait instead.
_REQUEST_TIMEOUT_SECONDS = 5.0


async def _bounded_request(
    bridge: V2Bridge, connection_id: UUID, method: str, params: dict[str, object]
) -> dict[str, object]:
    """Bound one snapshot-side call to the original 5s wait.

    The shared ``V2Bridge`` timeout sits above the dynamic-JS gateway deadline,
    so these calls carry their own shorter deadline and map the wait expiry
    onto the SDK timeout the callers already classify.
    """

    try:
        return await asyncio.wait_for(
            bridge.request(connection_id, method, params),
            timeout=_REQUEST_TIMEOUT_SECONDS,
        )
    except TimeoutError as exc:
        raise RequestTimeoutError(method, _REQUEST_TIMEOUT_SECONDS) from exc
_ADDON_TIMEOUT_CODE = "TIMEOUT"
_ADDON_NOT_EXECUTED_CODES = frozenset(
    {"INVALID_PARAMS", "INVALID_REQUEST", "LIMIT_EXCEEDED"}
)


def addon_error(result: object) -> dict[str, object]:
    if isinstance(result, dict):
        error = result.get("error")
        if isinstance(error, dict):
            return error
    return {}


def addon_error_message(result: object, fallback: str) -> str:
    message = addon_error(result).get("message")
    if isinstance(message, str) and message.strip():
        return message.strip()
    payload = result.get("payload") if isinstance(result, dict) else None
    if isinstance(payload, dict):
        output = payload.get("output")
        if isinstance(output, str) and output.strip():
            return output.strip()
    return fallback


def addon_error_code(result: object) -> str:
    code = addon_error(result).get("code")
    return code if isinstance(code, str) else ""


class V2SnapshotGateway:
    """Fetch the bound player's snapshot over MCBEWS/2.

    Outcomes are mapped so the tool layer can distinguish "the addon has no
    answer" from "the request was rejected before it ran" and "the request may
    or may not have reached the world":

    ================================  ===============
    condition                         status
    ================================  ===============
    validated successful reply        ``OK``
    invalid params / rejected request ``NOT_EXECUTED``
    addon replied ``ok: false``       ``FAILED``
    reply timed out                   ``UNKNOWN``
    request closed / not ready        ``UNAVAILABLE``
    method unsupported                ``UNAVAILABLE``
    malformed reply                   ``FAILED``
    ================================  ===============
    """

    # Codes that mean the request was rejected before any world side effect.
    _NOT_EXECUTED_CODES = frozenset(
        {"INVALID_PARAMS", "INVALID_REQUEST", "LIMIT_EXCEEDED"}
    )

    def __init__(self, bridge: V2Bridge) -> None:
        self._bridge = bridge

    async def world_identity(self, connection_id: UUID) -> str | None:
        """Bind recovery only to an identity returned by the negotiated Addon."""
        try:
            response = await _bounded_request(
                self._bridge, connection_id, "get_world_identity", {}
            )
            result = response.get("result")
            if isinstance(result, dict) and result.get("ok") is True:
                value = result.get("world_id")
                parsed: UUID | None = None
                if isinstance(value, str):
                    try:
                        parsed = UUID(value)
                    except ValueError:
                        parsed = None
                if parsed is not None and parsed.version == 4:
                    world_id = str(parsed)
                    source = result.get("source")
                    logger.info(
                        "world_identity_resolved",
                        connection_id=str(connection_id),
                        world_id=world_id,
                        source=source if isinstance(source, str) else "unknown",
                    )
                    return world_id
                # Never log the raw invalid value: it came from persisted world state.
                logger.warning(
                    "world_identity_invalid",
                    connection_id=str(connection_id),
                    stage="host_validation",
                )
                return None
            stage = "unknown"
            reason: str | None = None
            if isinstance(result, dict):
                if isinstance(result.get("stage"), str):
                    stage = result["stage"]
                if isinstance(result.get("reason"), str):
                    reason = result["reason"]
            logger.warning(
                "world_identity_unavailable",
                connection_id=str(connection_id),
                stage=stage,
                reason=reason,
            )
        except Exception as exc:
            logger.warning(
                "world_identity_unavailable",
                connection_id=str(connection_id),
                stage="request_failed",
                error_type=type(exc).__name__,
            )
        return None

    async def fetch_player_snapshot(
        self, connection_id: UUID, player_name: str
    ) -> PlayerSnapshotOutcome:
        target = player_name.strip()
        if not target:
            # The addon treats an absent/empty target as "@a" (all players).
            # This capability must only ever resolve the bound player, so a
            # blank identity is rejected before anything leaves the host.
            return PlayerSnapshotOutcome(
                status=SnapshotStatus.NOT_EXECUTED,
                target=target,
                message="玩家身份为空，未请求世界快照。",
            )
        try:
            response = await _bounded_request(
                self._bridge, connection_id, _SNAPSHOT_METHOD, {"target": target}
            )
        except RequestTimeoutError:
            return PlayerSnapshotOutcome(
                status=SnapshotStatus.UNKNOWN,
                target=target,
                message="等待玩家快照超时，无法确认请求是否已执行。",
            )
        except (RequestClosedError, NegotiationError):
            return PlayerSnapshotOutcome(
                status=SnapshotStatus.UNAVAILABLE,
                target=target,
                message="世界快照能力当前不可用。",
            )
        except RemoteCallError as exc:
            code = exc.code if isinstance(exc.code, str) else ""
            if code == "TIMEOUT":
                return PlayerSnapshotOutcome(
                    status=SnapshotStatus.UNKNOWN,
                    target=target,
                    message="等待玩家快照超时，无法确认请求是否已执行。",
                )
            if code == "UNSUPPORTED_METHOD":
                return PlayerSnapshotOutcome(
                    status=SnapshotStatus.UNAVAILABLE,
                    target=target,
                    message="附加包没有提供玩家快照能力。",
                )
            if code in self._NOT_EXECUTED_CODES:
                return PlayerSnapshotOutcome(
                    status=SnapshotStatus.NOT_EXECUTED,
                    target=target,
                    message=exc.message or "附加包拒绝了玩家快照请求，未执行。",
                )
            return PlayerSnapshotOutcome(
                status=SnapshotStatus.FAILED,
                target=target,
                message=exc.message or "玩家快照请求失败。",
            )
        except ValueError:
            # Invalid parameters are rejected before anything reaches the world.
            return PlayerSnapshotOutcome(
                status=SnapshotStatus.NOT_EXECUTED,
                target=target,
                message="玩家快照请求参数无效，未执行。",
            )
        except Exception:
            logger.exception(
                "snapshot_request_failed",
                connection_id=str(connection_id),
                player_name=target,
            )
            return PlayerSnapshotOutcome(
                status=SnapshotStatus.FAILED,
                target=target,
                message="玩家快照请求失败。",
            )

        result = response.get("result")
        if not isinstance(result, dict) or result.get("ok") is not True:
            message = addon_error_message(result, "附加包拒绝了玩家快照请求。")
            code = addon_error_code(result)
            status = (
                SnapshotStatus.NOT_EXECUTED
                if code in self._NOT_EXECUTED_CODES
                else SnapshotStatus.FAILED
            )
            return PlayerSnapshotOutcome(status=status, target=target, message=message)

        try:
            snapshot = PlayerSnapshotResult.model_validate(result.get("payload"))
        except ValidationError:
            return PlayerSnapshotOutcome(
                status=SnapshotStatus.FAILED,
                target=target,
                message="附加包返回了无法识别的玩家快照。",
            )

        data = snapshot.model_dump(mode="json", by_alias=True)
        return PlayerSnapshotOutcome(status=SnapshotStatus.OK, target=target, data=data)

    async def notify_addon_ready(self, connection_id: UUID) -> None:
        """Best-effort ``host.ready`` notification after ``READY_V2``."""
        try:
            await self._bridge.notify(connection_id, "host.ready", {})
        except Exception as exc:  # noqa: BLE001 - notification is best effort
            logger.debug(
                "addon_ready_notify_failed",
                connection_id=str(connection_id),
                error_type=type(exc).__name__,
            )


class V2WorldGateway:
    """World queries and command execution over MCBEWS/2.

    Read-only queries go through addon capabilities. Commands use either the
    native ``commandRequest`` client on the connection (``SERVER``) or the
    addon's ``run_world_command`` capability (``ADDON``). Policy is applied by
    the Agent tool layer before this gateway is called.
    """

    def __init__(self, bridge: V2Bridge, manager: ConnectionManager) -> None:
        self._bridge = bridge
        self._manager = manager

    async def fetch_look_block(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        max_distance: int,
        include_liquid_blocks: bool,
        include_passable_blocks: bool,
    ) -> WorldQueryOutcome:
        return await self._query(
            "get_look_block",
            connection_id,
            player_name,
            {
                "target": player_name,
                "max_distance": max_distance,
                "include_liquid_blocks": include_liquid_blocks,
                "include_passable_blocks": include_passable_blocks,
            },
            "视线方块查询",
        )

    async def fetch_inventory(
        self, connection_id: UUID, player_name: str
    ) -> WorldQueryOutcome:
        return await self._query(
            "get_inventory_snapshot",
            connection_id,
            player_name,
            {"target": player_name},
            "背包快照",
        )

    async def find_entities(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        entity_type: str,
        radius: int,
    ) -> WorldQueryOutcome:
        return await self._query(
            "find_entities",
            connection_id,
            player_name,
            {
                "target": player_name,
                "entity_type": entity_type,
                "radius": radius,
            },
            "实体查询",
        )

    async def run_command(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        command: str,
        executor: CommandExecutor,
    ) -> CommandOutcome:
        target = player_name.strip()
        if not target:
            return CommandOutcome(
                status=CommandStatus.NOT_EXECUTED,
                executor=executor,
                command=command,
                message="玩家身份为空，未执行命令。",
            )
        if executor is CommandExecutor.SERVER:
            return await self._run_native(connection_id, command)
        return await self._run_addon(connection_id, target, command)

    async def _query(
        self,
        method: str,
        connection_id: UUID,
        player_name: str,
        params: dict[str, object],
        label: str,
    ) -> WorldQueryOutcome:
        target = player_name.strip()
        if not target:
            return WorldQueryOutcome(
                status=SnapshotStatus.NOT_EXECUTED,
                target=target,
                message="玩家身份为空，未请求世界数据。",
            )
        try:
            response = await _bounded_request(
                self._bridge, connection_id, method, params
            )
        except RequestTimeoutError:
            return WorldQueryOutcome(
                status=SnapshotStatus.UNKNOWN,
                target=target,
                message=f"等待{label}超时，无法确认请求是否已执行。",
            )
        except (RequestClosedError, NegotiationError):
            return WorldQueryOutcome(
                status=SnapshotStatus.UNAVAILABLE,
                target=target,
                message=f"{label}能力当前不可用。",
            )
        except RemoteCallError as exc:
            code = exc.code if isinstance(exc.code, str) else ""
            if code == _ADDON_TIMEOUT_CODE:
                return WorldQueryOutcome(
                    status=SnapshotStatus.UNKNOWN,
                    target=target,
                    message=f"等待{label}超时，无法确认请求是否已执行。",
                )
            if code == "UNSUPPORTED_METHOD":
                return WorldQueryOutcome(
                    status=SnapshotStatus.UNAVAILABLE,
                    target=target,
                    message=f"附加包没有提供{label}能力。",
                )
            status = (
                SnapshotStatus.NOT_EXECUTED
                if code in _ADDON_NOT_EXECUTED_CODES
                else SnapshotStatus.FAILED
            )
            return WorldQueryOutcome(
                status=status,
                target=target,
                message=exc.message or f"{label}请求失败。",
            )
        except ValueError:
            return WorldQueryOutcome(
                status=SnapshotStatus.NOT_EXECUTED,
                target=target,
                message=f"{label}请求参数无效，未执行。",
            )
        except Exception:
            logger.exception(
                "world_query_failed",
                method=method,
                connection_id=str(connection_id),
                player_name=target,
            )
            return WorldQueryOutcome(
                status=SnapshotStatus.FAILED,
                target=target,
                message=f"{label}请求失败。",
            )

        result = response.get("result")
        if not isinstance(result, dict) or result.get("ok") is not True:
            code = addon_error_code(result)
            status = (
                SnapshotStatus.NOT_EXECUTED
                if code in _ADDON_NOT_EXECUTED_CODES
                else SnapshotStatus.FAILED
            )
            return WorldQueryOutcome(
                status=status,
                target=target,
                message=addon_error_message(result, f"{label}失败。"),
            )
        payload = result.get("payload")
        if not isinstance(payload, dict):
            return WorldQueryOutcome(
                status=SnapshotStatus.FAILED,
                target=target,
                message=f"附加包返回了无法识别的{label}数据。",
            )
        return WorldQueryOutcome(
            status=SnapshotStatus.OK,
            target=target,
            data=payload,
        )

    async def _run_native(self, connection_id: UUID, command: str) -> CommandOutcome:
        state = self._manager.get_connection(connection_id)
        client = state.command_client if state is not None else None
        if client is None:
            return CommandOutcome(
                status=CommandStatus.UNAVAILABLE,
                executor=CommandExecutor.SERVER,
                command=command,
                message="连接不可用，命令未执行。",
            )
        try:
            response = await client.run(command)
        except (RequestTimeoutError, RequestClosedError) as exc:
            return CommandOutcome(
                status=CommandStatus.UNKNOWN,
                executor=CommandExecutor.SERVER,
                command=command,
                message="连接中断，无法确认是否已执行。" if isinstance(exc, RequestClosedError)
                else "等待命令响应超时，无法确认是否已执行。",
            )
        except (SendClosedError, NegotiationError):
            return CommandOutcome(
                status=CommandStatus.UNAVAILABLE,
                executor=CommandExecutor.SERVER,
                command=command,
                message="连接已关闭或不可用，命令未执行。",
            )
        except (FrameTooLargeError, RequestLimitError, SendQueueFullError):
            # Rejected before the send completed; the world saw nothing.
            return CommandOutcome(
                status=CommandStatus.NOT_EXECUTED,
                executor=CommandExecutor.SERVER,
                command=command,
                message="命令未被发送（超过字节预算或发送队列已满），未执行。",
            )
        except RemoteCallError as exc:
            code = exc.code if isinstance(exc.code, str) else ""
            status = _remote_command_status(code)
            return CommandOutcome(
                status=status,
                executor=CommandExecutor.SERVER,
                command=command,
                message=exc.message or "命令执行失败。",
            )
        except Exception:
            logger.exception(
                "native_command_failed",
                connection_id=str(connection_id),
            )
            return CommandOutcome(
                status=CommandStatus.UNKNOWN,
                executor=CommandExecutor.SERVER,
                command=command,
                message="命令响应异常，无法确认是否已执行。",
            )

        body = getattr(response, "body", None)
        if not isinstance(body, dict) or type(body.get("statusCode")) is not int:
            return CommandOutcome(
                status=CommandStatus.UNKNOWN, executor=CommandExecutor.SERVER,
                command=command, message="命令响应无效，无法确认是否已执行。",
            )
        status_code = body.get("statusCode")
        raw_output = body.get("statusMessage")
        output = raw_output if isinstance(raw_output, str) else ""
        raw_count = body.get("successCount")
        success_count = raw_count if type(raw_count) is int else None
        ok = type(status_code) is int and status_code == 0
        return CommandOutcome(
            status=CommandStatus.OK if ok else CommandStatus.FAILED,
            executor=CommandExecutor.SERVER,
            command=command,
            output=output,
            success_count=success_count,
            message="" if ok else (output or f"命令返回状态码 {status_code}。"),
        )

    async def _run_addon(
        self, connection_id: UUID, player_name: str, command: str
    ) -> CommandOutcome:
        try:
            response = await _bounded_request(
                self._bridge,
                connection_id,
                "run_world_command",
                {"command": command, "player": player_name},
            )
        except (RequestTimeoutError, RequestClosedError) as exc:
            return CommandOutcome(
                status=CommandStatus.UNKNOWN,
                executor=CommandExecutor.ADDON,
                command=command,
                message="连接中断，无法确认是否已执行。" if isinstance(exc, RequestClosedError)
                else "等待命令响应超时，无法确认是否已执行。",
            )
        except (SendClosedError, NegotiationError):
            return CommandOutcome(
                status=CommandStatus.UNAVAILABLE,
                executor=CommandExecutor.ADDON,
                command=command,
                message="附加包能力当前不可用，命令未执行。",
            )
        except RemoteCallError as exc:
            code = exc.code if isinstance(exc.code, str) else ""
            status = _remote_command_status(code)
            return CommandOutcome(
                status=status,
                executor=CommandExecutor.ADDON,
                command=command,
                message=exc.message or "命令执行失败。",
            )
        except (FrameTooLargeError, RequestLimitError, SendQueueFullError):
            return CommandOutcome(
                status=CommandStatus.NOT_EXECUTED,
                executor=CommandExecutor.ADDON,
                command=command,
                message="命令未被发送（超过字节预算或发送队列已满），未执行。",
            )
        except Exception:
            logger.exception(
                "addon_command_failed",
                connection_id=str(connection_id),
            )
            return CommandOutcome(
                status=CommandStatus.UNKNOWN,
                executor=CommandExecutor.ADDON,
                command=command,
                message="命令响应异常，无法确认是否已执行。",
            )

        result = response.get("result") if isinstance(response, dict) else None
        if not isinstance(result, dict) or type(result.get("ok")) is not bool:
            return CommandOutcome(
                status=CommandStatus.UNKNOWN, executor=CommandExecutor.ADDON,
                command=command, message="命令响应无效，无法确认是否已执行。",
            )
        payload = result.get("payload")
        output = ""
        success_count: int | None = None
        if isinstance(payload, dict):
            raw_output = payload.get("output")
            output = raw_output if isinstance(raw_output, str) else ""
            raw_count = payload.get("successCount")
            success_count = raw_count if type(raw_count) is int else None

        if result["ok"]:
            return CommandOutcome(
                status=CommandStatus.OK,
                executor=CommandExecutor.ADDON,
                command=command,
                output=output,
                success_count=success_count,
            )

        code = addon_error_code(result)
        status = _remote_command_status(code)
        if not code and (output or success_count is not None):
            status = CommandStatus.FAILED
        return CommandOutcome(
            status=status,
            executor=CommandExecutor.ADDON,
            command=command,
            output=output,
            success_count=success_count,
            message=addon_error_message(
                result, "无法确认命令是否已执行。" if status is CommandStatus.UNKNOWN
                else "附加包命令执行失败。",
            ),
        )


def _remote_command_status(code: str) -> CommandStatus:
    if code == _ADDON_TIMEOUT_CODE:
        return CommandStatus.UNKNOWN
    if code == "UNSUPPORTED_METHOD":
        return CommandStatus.UNAVAILABLE
    if code in _ADDON_NOT_EXECUTED_CODES:
        return CommandStatus.NOT_EXECUTED
    return CommandStatus.UNKNOWN


__all__ = ["V2SnapshotGateway", "V2WorldGateway"]
