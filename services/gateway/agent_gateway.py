"""World-capability adapter for the minimal Agent.

The Agent asks for the current player's snapshot through
``services.agent.contracts.SnapshotGateway``.  The host fulfils that request
with an MCBEWS/2 capability call into the companion addon and classifies every
outcome instead of leaking SDK exceptions into the model tool layer.
"""

from __future__ import annotations

from uuid import UUID

from mcbe_ws_sdk import (
    NegotiationError,
    PlayerSnapshotResult,
    RemoteCallError,
    RequestClosedError,
    RequestTimeoutError,
    V2Bridge,
)
from pydantic import ValidationError

from config.logging import get_logger
from services.agent.contracts import PlayerSnapshotOutcome, SnapshotStatus

logger = get_logger(__name__)

_SNAPSHOT_METHOD = "get_player_snapshot"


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
            response = await self._bridge.request(
                connection_id, _SNAPSHOT_METHOD, {"target": target}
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
            message = self._addon_error_message(result)
            code = self._addon_error_code(result)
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

    @staticmethod
    def _addon_error(result: object) -> dict[str, object]:
        if isinstance(result, dict):
            error = result.get("error")
            if isinstance(error, dict):
                return error
        return {}

    @classmethod
    def _addon_error_message(cls, result: object) -> str:
        message = cls._addon_error(result).get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()
        return "附加包拒绝了玩家快照请求。"

    @classmethod
    def _addon_error_code(cls, result: object) -> str:
        code = cls._addon_error(result).get("code")
        return code if isinstance(code, str) else ""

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


__all__ = ["V2SnapshotGateway"]
