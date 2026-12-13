"""MCBEWS/2 adapter for the administrator dynamic-JS executor.

Every call passes the host-side gate first: feature flag, administrator
identity, UTF-8 code size and the shared admission guards.  Rejected calls
never reach ``V2Bridge.request``. The transport deadline is independent of the
Addon's execution budget; when the deadline expires the
tool returns ``UNKNOWN`` immediately.  Execution requests carry a host-generated
``request_id`` that the addon uses as its active-execution key, so a cancelled
tool run (``#stop`` / disconnect) can send ``eval_cancel`` right away and a
background watcher can retry it when the SDK reports its own timeout.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from mcbe_ws_sdk import (
    FrameTooLargeError,
    NegotiationError,
    RemoteCallError,
    RequestClosedError,
    RequestLimitError,
    RequestTimeoutError,
    SendClosedError,
    SendQueueFullError,
    V2Bridge,
)

from config.logging import get_logger
from config.settings import Settings
from services.agent.contracts import (
    DeploymentTarget,
    DynamicCodeOutcome,
    DynamicCodeStatus,
)
from services.agent.dynamic_js.guards import (
    GuardRules,
    GuardViolation,
    check_code,
    check_subscription_signal,
    load_guard_rules,
)
from services.gateway.agent_gateway import addon_error_code, addon_error_message
from services.gateway.auth import is_admin

logger = get_logger(__name__)

_OWNER_PREFIX = "player:"
_CANCEL_METHOD = "eval_cancel"
_REGISTRY_METHOD = "eval_registry"
_CANCEL_TIMEOUT_SECONDS = 2.0


class DynamicJsConfigurationError(ValueError):
    """A dynamic-JS deployment asset (guards file or audit directory) is unusable."""

# Envelope reasons that mean "the addon could not run this now", not "your code
# was refused".
_ENVELOPE_UNAVAILABLE_REASONS = frozenset(
    {"WORLD_NOT_READY", "EVAL_UNAVAILABLE", "BUSY"}
)
_REMOTE_UNAVAILABLE_CODES = frozenset(
    {"UNSUPPORTED_METHOD", "UNSUPPORTED_CAPABILITY"}
)
_REMOTE_REJECTED_CODES = frozenset(
    {
        "GUARD_REJECTED",
        "INVALID_PARAMS",
        "INVALID_REQUEST",
        "LIMIT_EXCEEDED",
    }
)


def _string(value: object) -> str:
    return value if isinstance(value, str) else ""


def _string_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str))


def _integer(value: object) -> int:
    return value if type(value) is int else 0


def _owner(player_name: str) -> str:
    return f"{_OWNER_PREFIX}{player_name}"


def _envelope_reason(result: dict[str, object]) -> str:
    return _string(result.get("reason"))


def _status_for_envelope(reason: str, code: str) -> DynamicCodeStatus:
    if reason in _ENVELOPE_UNAVAILABLE_REASONS:
        return DynamicCodeStatus.UNAVAILABLE
    if code in _REMOTE_UNAVAILABLE_CODES:
        return DynamicCodeStatus.UNAVAILABLE
    return DynamicCodeStatus.REJECTED


def _status_for_remote_code(code: str) -> tuple[DynamicCodeStatus, str]:
    if code == "TIMEOUT":
        return DynamicCodeStatus.UNKNOWN, "TIMEOUT"
    if code in _REMOTE_UNAVAILABLE_CODES:
        return DynamicCodeStatus.UNAVAILABLE, code
    if code in _REMOTE_REJECTED_CODES:
        return DynamicCodeStatus.REJECTED, code
    return DynamicCodeStatus.UNKNOWN, code or "REMOTE_ERROR"


class V2DynamicCodeGateway:
    """Gate, forward, classify and audit dynamic-JS capability calls."""

    def __init__(self, bridge: V2Bridge, settings: Settings) -> None:
        self._bridge = bridge
        self._settings = settings
        self._config = settings.agent.dynamic_js
        # Both paths are deployment assets, not runtime feature toggles: a
        # missing guards file or audit directory must stop ``serve`` whether
        # dynamic JS is enabled or not.
        self._rules: GuardRules = load_guard_rules(self._config.guards_file)
        audit_parent = Path(self._config.audit_file).parent
        if not audit_parent.is_dir():
            raise DynamicJsConfigurationError(
                "agent.dynamic_js.audit_file parent directory does not exist: "
                f"{audit_parent}"
            )
        self._cancel_watchers: set[asyncio.Task[None]] = set()
        # Execution ids whose cancel the addon acknowledged; a timeout watcher
        # must not send a second cancel and audit it twice.
        self._cancelled_executions: set[str] = set()
        self._temporary_requests: dict[tuple[str, str], UUID] = {}

    # -- public capabilities --------------------------------------------------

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
    ) -> DynamicCodeOutcome:
        grants = self._grants()
        rejection = await self._authorize(
            connection_id,
            player_name,
            code=code,
            mode=mode,
            grants=grants,
        )
        if rejection is not None:
            return rejection

        if deployment_id is not None and (
            not deployment_id.strip() or len(deployment_id) > 128
        ):
            return DynamicCodeOutcome(
                status=DynamicCodeStatus.REJECTED, reason="INVALID_DEPLOYMENT_ID",
                message="deployment_id 必须是 1 到 128 个字符。",
            )

        # The Addon keys active executions by this id, so a cancel does not have
        # to wait for the SDK's wire id (which only the timeout exception
        # exposes) and cannot hit a later execution by mistake.
        execution_id = execution_id or uuid4().hex
        params: dict[str, object] = {
            "code": code,
            "mode": mode,
            "grants": grants,
            "player": player_name,
            "timeout_ms": self._config.timeout_ms,
            "notify_risk": self._config.notify_risk,
            "request_id": execution_id,
        }
        if deployment_id is not None:
            params["deployment_id"] = deployment_id
        if turn_id:
            params["turn_id"] = turn_id
            if deployment_id is None:
                self._temporary_requests[(player_name, turn_id)] = connection_id
        started = time.monotonic()
        result, outcome = await self._call(
            connection_id,
            player_name,
            method="eval_execute",
            params=params,
            kind="execute",
            code=code,
            mode=mode,
            grants=grants,
            execution_id=execution_id,
            audit=False,
        )
        elapsed = round((time.monotonic() - started) * 1000, 2)
        receipt = result or outcome.data or {}
        timing: dict[str, float] = {"round_trip_ms": elapsed}
        for field in ("queue_ms", "execution_ms"):
            value = receipt.get(field)
            if isinstance(value, (float, int)) and not isinstance(value, bool) and value >= 0:
                timing[field] = value
        if "queue_ms" in timing and "execution_ms" in timing:
            timing["transport_estimate_ms"] = max(
                0.0, round(elapsed - timing["queue_ms"] - timing["execution_ms"], 2)
            )
        schedules = receipt.get("schedules")
        schedule_count = _integer(receipt.get("scheduled_count"))
        if result is not None and result.get("business_ok") is False:
            outcome = DynamicCodeOutcome(
                status=DynamicCodeStatus.FAILED, reason="BUSINESS_FAILED",
                message="脚本已执行，但业务返回失败；请核实可能已生效的改动。",
                execution_phase="completed", side_effects="possible",
                value_preview=_string(result.get("value_preview")),
                logs=_string_tuple(result.get("logs")),
            )
            result = None
        details = dict(outcome.data or {})
        details.update(timing)
        details["execution_id"] = execution_id
        if deployment_id:
            details["deployment_id"] = deployment_id
        if isinstance(schedules, list) and schedules:
            details["schedules"] = schedules
        if schedule_count:
            details["scheduled_count"] = schedule_count
        await self._audit(
            "execute", connection_id, player_name, code=code, mode=mode, grants=grants,
            ok=result is not None, reason=outcome.reason, ticks=_integer(receipt.get("ticks")),
            frames=len(_string_tuple(receipt.get("frames"))), timing=timing,
            execution_id=execution_id, status=outcome.status.value,
        )
        if result is None:
            if outcome.status is DynamicCodeStatus.UNKNOWN:
                outcome = replace(outcome, execution_phase="unknown", side_effects="possible")
            return replace(outcome, data=details)
        return DynamicCodeOutcome(
            status=outcome.status,
            value_preview=_string(result.get("value_preview")),
            value_type=_string(result.get("value_type")),
            logs=_string_tuple(result.get("logs")),
            frames=_string_tuple(result.get("frames")),
            reason=_string(result.get("reason")),
            execution_phase="registered" if schedules or schedule_count else _string(result.get("phase")) or "completed",
            data=details,
            side_effects=_string(result.get("side_effects")) or "possible",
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
        grants = ["world_write"]
        rejection = await self._authorize(
            connection_id,
            player_name,
            code=code,
            mode="",
            grants=grants,
        )
        if rejection is not None:
            return rejection

        violation = check_subscription_signal(signal)
        if violation is not None:
            await self._audit_rejection(
                connection_id,
                player_name,
                code=code,
                mode="",
                grants=grants,
                reason=violation.reason,
            )
            return self._violation_outcome(violation)

        params: dict[str, object] = {
            "key": key,
            "signal": signal,
            "code": code,
            "owner": _owner(player_name),
            "max_subscriptions": self._config.max_subscriptions,
            "temporary": temporary,
            "owner_only": True,
        }
        if temporary:
            params["request_id"] = request_id
            self._temporary_requests[(player_name, request_id)] = connection_id
        result, outcome = await self._call(
            connection_id,
            player_name,
            method="eval_subscribe",
            params=params,
            kind="subscribe",
            code=code,
            mode="",
            grants=grants,
        )
        if result is None:
            return outcome

        data: dict[str, object] = {
            "key": _string(result.get("key")) or key,
            "signal": _string(result.get("signal")) or signal,
            "active": result.get("active") is not False,
        }
        if "evicted" in result:
            data["evicted"] = result["evicted"]
        return DynamicCodeOutcome(
            status=DynamicCodeStatus.EXECUTED,
            value_preview=_string(data.get("key")),
            value_type="subscription",
            data=data,
            execution_phase="registered",
            side_effects="subscription",
        )

    async def cleanup(self, player_name: str, request_id: str) -> DynamicCodeOutcome:
        connection_id = self._temporary_requests.pop((player_name, request_id), None)
        if connection_id is None:
            return DynamicCodeOutcome(
                status=DynamicCodeStatus.EXECUTED,
                value_type="cleanup",
                data={"removed": 0},
                execution_phase="completed",
                side_effects="none",
            )
        owner = _owner(player_name)
        result, outcome = await self._call(
            connection_id,
            player_name,
            method="eval_cleanup",
            params={"owner": owner, "request_id": request_id},
            kind="cleanup",
            code="",
            mode="",
            grants=(),
        )
        if result is None:
            return outcome
        return DynamicCodeOutcome(
            status=DynamicCodeStatus.EXECUTED,
            value_type="cleanup",
            data={"removed": _integer(result.get("removed"))},
            execution_phase="completed",
            side_effects="subscription_cleanup",
        )

    async def put_deployment(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        deployment_id: str,
        signal: str,
        code: str,
    ) -> DynamicCodeOutcome:
        grants = ["world_write"]
        rejection = await self._authorize(
            connection_id, player_name, code=code, mode="", grants=grants
        )
        if rejection is not None:
            return rejection
        violation = check_subscription_signal(signal)
        if violation is not None:
            return self._violation_outcome(violation)
        if not deployment_id or len(deployment_id) > 128:
            return DynamicCodeOutcome(
                status=DynamicCodeStatus.REJECTED,
                reason="INVALID_DEPLOYMENT_ID",
                message="deployment_id 必须是 1 到 128 个字符。",
            )
        result, outcome = await self._call(
            connection_id,
            player_name,
            method="eval_deployment_put",
            params={"deployment_id": deployment_id, "signal": signal, "code": code},
            kind="deployment_put",
            code=code,
            mode="deployment",
            grants=grants,
        )
        if result is None:
            return outcome
        return self._deployment_outcome(result, "deployment_put")

    async def list_deployments(
        self, connection_id: UUID, player_name: str
    ) -> DynamicCodeOutcome:
        rejection = await self._authorize(
            connection_id, player_name, code="", mode="", grants=()
        )
        if rejection is not None:
            return rejection
        result, outcome = await self._call(
            connection_id,
            player_name,
            method="eval_deployment_list",
            params={},
            kind="deployment_list",
            code="",
            mode="",
            grants=(),
        )
        if result is None:
            return outcome
        return self._deployment_outcome(result, "deployment_list")

    async def disable_deployment(
        self, connection_id: UUID, player_name: str, *, deployment_id: str,
        target: DeploymentTarget = "world",
    ) -> DynamicCodeOutcome:
        return await self._deployment_action(
            connection_id, player_name, deployment_id, "eval_deployment_disable", target
        )

    async def delete_deployment(
        self, connection_id: UUID, player_name: str, *, deployment_id: str,
        target: DeploymentTarget = "world",
    ) -> DynamicCodeOutcome:
        return await self._deployment_action(
            connection_id, player_name, deployment_id, "eval_deployment_delete", target
        )

    async def _deployment_action(
        self, connection_id: UUID, player_name: str, deployment_id: str, method: str,
        target: DeploymentTarget,
    ) -> DynamicCodeOutcome:
        rejection = await self._authorize(
            connection_id, player_name, code="", mode="", grants=()
        )
        if rejection is not None:
            return rejection
        if target not in ("world", "schedule"):
            return DynamicCodeOutcome(
                status=DynamicCodeStatus.REJECTED, reason="INVALID_TARGET",
                message="target 必须指定 world 或 schedule。",
            )
        if not deployment_id or len(deployment_id) > 128:
            return DynamicCodeOutcome(
                status=DynamicCodeStatus.REJECTED,
                reason="INVALID_DEPLOYMENT_ID",
                message="deployment_id 必须是 1 到 128 个字符。",
            )
        result, outcome = await self._call(
            connection_id,
            player_name,
            method=method,
            params={"deployment_id": deployment_id, "player": player_name, "target": target},
            kind=method.removeprefix("eval_"),
            code="",
            mode="",
            grants=(),
        )
        if result is None:
            return outcome
        if target == "schedule":
            return DynamicCodeOutcome(
                status=DynamicCodeStatus.EXECUTED,
                value_type="schedule",
                data={key: value for key, value in result.items() if key != "ok"},
                execution_phase="completed",
                side_effects="schedule_cleanup",
            )
        return self._deployment_outcome(result, method.removeprefix("eval_"))

    @staticmethod
    def _deployment_outcome(
        result: dict[str, Any], operation: str
    ) -> DynamicCodeOutcome:
        return DynamicCodeOutcome(
            status=DynamicCodeStatus.EXECUTED,
            value_type="deployment",
            data={key: value for key, value in result.items() if key != "ok"},
            execution_phase="persisted",
            side_effects="deployment_state",
        )

    async def unsubscribe(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        key: str,
    ) -> DynamicCodeOutcome:
        rejection = await self._authorize(
            connection_id,
            player_name,
            code="",
            mode="",
            grants=(),
        )
        if rejection is not None:
            return rejection

        registry_result, registry_outcome = await self._call(
            connection_id,
            player_name,
            method=_REGISTRY_METHOD,
            params={},
            kind="unsubscribe",
            code="",
            mode="",
            grants=(),
            audit=False,
        )
        if registry_result is None:
            await self._audit(
                "unsubscribe",
                connection_id,
                player_name,
                ok=False,
                reason=registry_outcome.reason or "REGISTRY_FAILED",
            )
            return registry_outcome

        entry = self._find_owned_entry(registry_result, player_name, key)
        if entry is None:
            await self._audit(
                "unsubscribe",
                connection_id,
                player_name,
                ok=False,
                reason="NOT_FOUND",
            )
            return DynamicCodeOutcome(
                status=DynamicCodeStatus.REJECTED,
                reason="NOT_FOUND",
                message=f"没有属于你的订阅：{key}",
            )

        result, outcome = await self._call(
            connection_id,
            player_name,
            method="eval_unsubscribe",
            params={"key": key, "owner": _owner(player_name)},
            kind="unsubscribe",
            code="",
            mode="",
            grants=(),
        )
        if result is None:
            return outcome
        return DynamicCodeOutcome(
            status=DynamicCodeStatus.EXECUTED,
            value_preview=key,
            value_type="subscription",
            data={
                "key": _string(result.get("key")) or key,
                "removed": result.get("removed") is True,
            },
        )

    async def list_subscriptions(
        self, connection_id: UUID, player_name: str
    ) -> DynamicCodeOutcome:
        rejection = await self._authorize(
            connection_id,
            player_name,
            code="",
            mode="",
            grants=(),
        )
        if rejection is not None:
            return rejection

        result, outcome = await self._call(
            connection_id,
            player_name,
            method=_REGISTRY_METHOD,
            params={"player": player_name},
            kind="registry",
            code="",
            mode="",
            grants=(),
            audit=False,
        )
        if result is None:
            return outcome

        owner = _owner(player_name)
        raw_entries = result.get("entries")
        entries = [
            dict(entry)
            for entry in raw_entries
            if isinstance(entry, dict) and entry.get("owner") == owner
        ] if isinstance(raw_entries, list) else []
        registry: dict[str, object] = {"size": len(entries), "entries": entries}
        schedules = result.get("schedules")
        if isinstance(schedules, list):
            registry["schedules"] = [
                item for item in schedules
                if isinstance(item, dict) and item.get("owner") == owner
            ]
        return DynamicCodeOutcome(
            status=DynamicCodeStatus.EXECUTED, value_type="subscriptions", data=registry
        )

    # -- admission ------------------------------------------------------------

    def _grants(self) -> list[str]:
        grants = ["world_write"]
        if self._config.allow_commands:
            grants.append("command")
        return grants

    async def _authorize(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        code: str,
        mode: str,
        grants: object,
    ) -> DynamicCodeOutcome | None:
        if not self._config.enabled:
            return DynamicCodeOutcome(
                status=DynamicCodeStatus.DISABLED,
                reason="DISABLED",
                message="动态 JS 执行未启用。",
            )
        if not is_admin(self._settings, player_name):
            await self._audit_rejection(
                connection_id,
                player_name,
                code=code,
                mode=mode,
                grants=grants,
                reason="FORBIDDEN",
            )
            return DynamicCodeOutcome(
                status=DynamicCodeStatus.REJECTED,
                reason="FORBIDDEN",
                message="仅管理员可以使用动态 JS 工具。",
            )

        size = len(code.encode("utf-8"))
        if size > self._config.max_code_bytes:
            await self._audit_rejection(
                connection_id,
                player_name,
                code=code,
                mode=mode,
                grants=grants,
                reason="CODE_TOO_LARGE",
                byte_count=size,
            )
            return DynamicCodeOutcome(
                status=DynamicCodeStatus.REJECTED,
                reason="CODE_TOO_LARGE",
                message=(
                    f"代码超过 {self._config.max_code_bytes} 字节上限，未执行。"
                ),
            )

        rules = self._rules
        if code:
            violation = check_code(code, rules)
            if violation is not None:
                await self._audit_rejection(
                    connection_id,
                    player_name,
                    code=code,
                    mode=mode,
                    grants=grants,
                    reason=violation.reason,
                    byte_count=size,
                )
                return self._violation_outcome(violation)
        return None

    @staticmethod
    def _violation_outcome(violation: GuardViolation) -> DynamicCodeOutcome:
        return DynamicCodeOutcome(
            status=DynamicCodeStatus.REJECTED,
            reason=violation.reason,
            message=violation.detail,
        )

    async def _audit_rejection(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        code: str,
        mode: str,
        grants: object,
        reason: str,
        byte_count: int | None = None,
    ) -> None:
        await self._audit(
            "reject",
            connection_id,
            player_name,
            code=code,
            mode=mode,
            grants=grants,
            ok=False,
            reason=reason,
            byte_count=byte_count,
        )

    # -- transport ------------------------------------------------------------

    def _deadline_seconds(self) -> float:
        return 15.0

    async def _call(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        method: str,
        params: dict[str, object],
        kind: str,
        code: str,
        mode: str,
        grants: object,
        audit: bool = True,
        execution_id: str = "",
    ) -> tuple[dict[str, Any] | None, DynamicCodeOutcome]:
        task = asyncio.create_task(
            self._bridge.request(connection_id, method, params)
        )
        try:
            done, _ = await asyncio.wait(
                {task}, timeout=self._deadline_seconds()
            )
        except asyncio.CancelledError:
            if not task.done():
                self._watch_for_cancel(
                    task,
                    connection_id,
                    player_name,
                    code=code,
                    mode=mode,
                    grants=grants,
                    execution_id=execution_id,
                )
                if execution_id:
                    # The tool run was cancelled (#stop / disconnect): ask the
                    # addon to stop at its next checkpoint without waiting for
                    # the SDK timeout.
                    self._spawn_cancel(
                        connection_id,
                        player_name,
                        execution_id=execution_id,
                        code=code,
                        mode=mode,
                        grants=grants,
                    )
            raise

        if not done:
            self._watch_for_cancel(
                task,
                connection_id,
                player_name,
                code=code,
                mode=mode,
                grants=grants,
                execution_id=execution_id,
            )
            if execution_id:
                # The deadline fired while the addon may still be running the
                # code; ask it to stop at a checkpoint now instead of waiting
                # for the SDK timeout.  The watcher retries if the request had
                # not reached the addon yet.
                self._spawn_cancel(
                    connection_id,
                    player_name,
                    execution_id=execution_id,
                    code=code,
                    mode=mode,
                    grants=grants,
                )
            return await self._transport_failure(
                DynamicCodeStatus.UNKNOWN,
                "TIMEOUT",
                "等待执行结果超时，无法确认是否已执行。",
                audit=audit,
                connection_id=connection_id,
                player_name=player_name,
                kind=kind,
                code=code,
                mode=mode,
                grants=grants,
            )

        try:
            response = task.result()
        except RequestTimeoutError as exc:
            request_id = exc.request_id if isinstance(exc.request_id, str) else ""
            if execution_id:
                await self._cancel(
                    connection_id,
                    request_id,
                    player_name=player_name,
                    code=code,
                    mode=mode,
                    grants=grants,
                    execution_id=execution_id,
                )
            return await self._transport_failure(
                DynamicCodeStatus.UNKNOWN,
                "TIMEOUT",
                "等待执行结果超时，无法确认是否已执行。",
                audit=audit,
                connection_id=connection_id,
                player_name=player_name,
                kind=kind,
                code=code,
                mode=mode,
                grants=grants,
            )
        except NegotiationError:
            return await self._transport_failure(
                DynamicCodeStatus.UNAVAILABLE,
                "UNAVAILABLE",
                "动态 JS 能力当前不可用。",
                audit=audit,
                connection_id=connection_id,
                player_name=player_name,
                kind=kind,
                code=code,
                mode=mode,
                grants=grants,
            )
        except RemoteCallError as exc:
            remote_code = exc.code if isinstance(exc.code, str) else ""
            status, reason = _status_for_remote_code(remote_code)
            return await self._transport_failure(
                status,
                reason,
                exc.message or "动态 JS 请求失败。",
                audit=audit,
                connection_id=connection_id,
                player_name=player_name,
                kind=kind,
                code=code,
                mode=mode,
                grants=grants,
            )
        except FrameTooLargeError:
            return await self._transport_failure(
                DynamicCodeStatus.REJECTED,
                "FRAME_TOO_LARGE",
                "代码超过传输字节预算，未发送；不要原样重试。",
                audit=audit,
                connection_id=connection_id,
                player_name=player_name,
                kind=kind,
                code=code,
                mode=mode,
                grants=grants,
            )
        except (
            RequestLimitError,
            SendQueueFullError,
            SendClosedError,
        ) as exc:
            return await self._transport_failure(
                DynamicCodeStatus.UNAVAILABLE,
                type(exc).__name__,
                "请求未能发送，动态 JS 能力暂不可用。",
                audit=audit,
                connection_id=connection_id,
                player_name=player_name,
                kind=kind,
                code=code,
                mode=mode,
                grants=grants,
            )
        except (TimeoutError, RequestClosedError) as exc:
            closed = isinstance(exc, RequestClosedError)
            return await self._transport_failure(
                DynamicCodeStatus.UNKNOWN,
                "REQUEST_CLOSED" if closed else "TIMEOUT",
                "连接断开，执行结果未知。" if closed else "等待执行结果超时，无法确认是否已执行。",
                audit=audit,
                connection_id=connection_id,
                player_name=player_name,
                kind=kind,
                code=code,
                mode=mode,
                grants=grants,
            )
        except Exception:
            logger.exception(
                "dynamic_js_request_failed",
                method=method,
                connection_id=str(connection_id),
                player_name=player_name,
            )
            return await self._transport_failure(
                DynamicCodeStatus.UNKNOWN,
                "REQUEST_FAILED",
                "动态 JS 请求失败，执行结果未知。",
                audit=audit,
                connection_id=connection_id,
                player_name=player_name,
                kind=kind,
                code=code,
                mode=mode,
                grants=grants,
            )

        result = response.get("result") if isinstance(response, dict) else None
        if (
            not isinstance(result, dict)
            or type(result.get("ok")) is not bool
            or (
                not result["ok"]
                and not (_envelope_reason(result) or addon_error_code(result) or result.get("phase"))
            )
        ):
            return await self._transport_failure(
                DynamicCodeStatus.UNKNOWN,
                "INVALID_RESPONSE",
                "附加包返回了无法识别的动态 JS 结果，无法确认是否已执行。",
                audit=audit,
                connection_id=connection_id,
                player_name=player_name,
                kind=kind,
                code=code,
                mode=mode,
                grants=grants,
            )

        ticks = _integer(result.get("ticks"))
        frames = _string_tuple(result.get("frames"))
        logs = _string_tuple(result.get("logs"))

        if result.get("ok") is True:
            if audit:
                await self._audit(
                    kind,
                    connection_id,
                    player_name,
                    code=code,
                    mode=mode,
                    grants=grants,
                    ok=True,
                    reason="",
                    ticks=ticks,
                    frames=len(frames),
                )
            return result, DynamicCodeOutcome(status=DynamicCodeStatus.EXECUTED)

        reason = _envelope_reason(result)
        envelope_code = addon_error_code(result)
        status = _status_for_envelope(reason, envelope_code)
        message = addon_error_message(result, "附加包拒绝了动态 JS 请求。")
        if audit:
            await self._audit(
                kind,
                connection_id,
                player_name,
                code=code,
                mode=mode,
                grants=grants,
                ok=False,
                reason=reason or envelope_code or "FAILED",
                ticks=ticks,
                frames=len(frames),
            )
        phase = _string(result.get("phase")) or "not_started"
        side_effects = _string(result.get("side_effects")) or (
            "possible" if phase in {"running", "completed"} else "none"
        )
        if kind == "execute" and phase in {"running", "completed"}:
            status = (
                DynamicCodeStatus.CANCELLED
                if envelope_code == "CANCELLED"
                else DynamicCodeStatus.FAILED
            )
        elif envelope_code in {"TIMEOUT", "CANCELLED"} or reason in {"TIMEOUT", "EXECUTION_TIMEOUT"}:
            status = DynamicCodeStatus.UNKNOWN
            phase = "unknown"
            side_effects = "possible"
        return None, DynamicCodeOutcome(
            status=status,
            logs=logs,
            frames=frames,
            reason=reason or envelope_code,
            message=message,
            execution_phase=phase,
            side_effects=side_effects,
            data={
                key: value
                for key, value in result.items()
                if key not in {"logs", "frames", "error"}
            },
        )

    async def _transport_failure(
        self,
        status: DynamicCodeStatus,
        reason: str,
        message: str,
        *,
        audit: bool,
        connection_id: UUID,
        player_name: str,
        kind: str,
        code: str,
        mode: str,
        grants: object,
    ) -> tuple[None, DynamicCodeOutcome]:
        if audit:
            await self._audit(
                kind,
                connection_id,
                player_name,
                code=code,
                mode=mode,
                grants=grants,
                ok=False,
                reason=reason,
            )
        return None, DynamicCodeOutcome(
            status=status, reason=reason, message=message,
            execution_phase="unknown" if status is DynamicCodeStatus.UNKNOWN else "not_started",
            side_effects="possible" if status is DynamicCodeStatus.UNKNOWN else "none",
        )

    # -- cancellation ---------------------------------------------------------

    def _watch_for_cancel(
        self,
        task: asyncio.Task[dict[str, Any]],
        connection_id: UUID,
        player_name: str,
        *,
        code: str,
        mode: str,
        grants: object,
        execution_id: str = "",
    ) -> None:
        """Keep the request alive and cancel it when the SDK finally times out.

        A request that finishes normally needs no cancellation.  The inner
        ``eval_cancel`` carries both the SDK wire id (when known) and the
        host-generated ``execution_id`` the addon registered, so it cannot hit
        a different execution.
        """

        watcher = asyncio.create_task(
            self._await_cancellable(
                task,
                connection_id,
                player_name,
                code=code,
                mode=mode,
                grants=grants,
                execution_id=execution_id,
            )
        )
        self._cancel_watchers.add(watcher)
        watcher.add_done_callback(self._cancel_watchers.discard)

    def _spawn_cancel(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        execution_id: str,
        code: str,
        mode: str,
        grants: object,
    ) -> None:
        """Best-effort immediate cancel; used when the tool run is cancelled."""

        if not execution_id:
            return
        task = asyncio.create_task(
            self._cancel(
                connection_id,
                "",
                player_name=player_name,
                code=code,
                mode=mode,
                grants=grants,
                execution_id=execution_id,
            )
        )
        self._cancel_watchers.add(task)
        task.add_done_callback(self._cancel_watchers.discard)

    async def _await_cancellable(
        self,
        task: asyncio.Task[dict[str, Any]],
        connection_id: UUID,
        player_name: str,
        *,
        code: str,
        mode: str,
        grants: object,
        execution_id: str = "",
    ) -> None:
        try:
            await task
        except RequestTimeoutError as exc:
            request_id = exc.request_id if isinstance(exc.request_id, str) else ""
            if execution_id:
                await self._cancel(
                    connection_id,
                    request_id,
                    player_name=player_name,
                    code=code,
                    mode=mode,
                    grants=grants,
                    execution_id=execution_id,
                )
        except Exception:  # noqa: BLE001 - the result is already UNKNOWN
            return

    async def _cancel(
        self,
        connection_id: UUID,
        request_id: str,
        *,
        player_name: str,
        code: str,
        mode: str,
        grants: object,
        execution_id: str = "",
    ) -> None:
        if execution_id and execution_id in self._cancelled_executions:
            return
        if not request_id and not execution_id:
            logger.warning(
                "dynamic_js_cancel_unavailable",
                connection_id=str(connection_id),
                player_name=player_name,
            )
            return
        params: dict[str, object] = {"id": request_id or execution_id}
        if execution_id:
            params["request_id"] = execution_id
        try:
            response = await asyncio.wait_for(
                self._bridge.request(connection_id, _CANCEL_METHOD, params),
                timeout=_CANCEL_TIMEOUT_SECONDS,
            )
            result = response.get("result") if isinstance(response, dict) else None
            if (
                execution_id
                and isinstance(result, dict)
                and result.get("cancelled") is True
            ):
                if len(self._cancelled_executions) >= 256:
                    self._cancelled_executions.clear()
                self._cancelled_executions.add(execution_id)
        except Exception as exc:  # noqa: BLE001 - cancellation is best effort
            logger.debug(
                "dynamic_js_cancel_failed",
                connection_id=str(connection_id),
                player_name=player_name,
                error_type=type(exc).__name__,
            )
            await self._audit(
                "cancel",
                connection_id,
                player_name,
                code=code,
                mode=mode,
                grants=grants,
                ok=False,
                reason=type(exc).__name__,
            )
            return
        await self._audit(
            "cancel",
            connection_id,
            player_name,
            code=code,
            mode=mode,
            grants=grants,
            ok=True,
            reason="",
        )

    # -- registry -------------------------------------------------------------

    @staticmethod
    def _find_owned_entry(
        result: dict[str, object], player_name: str, key: str
    ) -> dict[str, object] | None:
        raw_entries = result.get("entries")
        if not isinstance(raw_entries, list):
            return None
        owner = _owner(player_name)
        for entry in raw_entries:
            if (
                isinstance(entry, dict)
                and entry.get("key") == key
                and entry.get("owner") == owner
            ):
                return entry
        return None

    # -- audit ----------------------------------------------------------------

    async def _audit(
        self,
        kind: str,
        connection_id: UUID,
        player_name: str,
        *,
        code: str = "",
        mode: str = "",
        grants: object = (),
        ok: bool,
        reason: str,
        ticks: int = 0,
        frames: int = 0,
        byte_count: int | None = None,
        timing: dict[str, float] | None = None,
        execution_id: str = "",
        status: str = "",
    ) -> None:
        bytes_used = (
            len(code.encode("utf-8")) if byte_count is None else byte_count
        )
        payload = {
            "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
            "kind": kind,
            "player": player_name,
            "connection_id": str(connection_id),
            "code_hash": (
                hashlib.sha256(code.encode("utf-8")).hexdigest()[:16]
                if code
                else ""
            ),
            "mode": mode,
            "grants": list(grants) if isinstance(grants, (list, tuple)) else [],
            "ok": ok,
            "reason": reason or None,
            "ticks": ticks,
            "bytes": bytes_used,
            "frames": frames,
        }
        if timing is not None:
            payload.update(timing, execution_id=execution_id, status=status)
        try:
            await asyncio.to_thread(self._append_audit_line, payload)
        except Exception as exc:  # noqa: BLE001 - audit never changes the result
            logger.warning(
                "dynamic_js_audit_failed",
                path=str(self._config.audit_file),
                error_type=type(exc).__name__,
            )

    def _append_audit_line(self, payload: dict[str, object]) -> None:
        path = Path(self._config.audit_file)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


__all__ = ["DynamicJsConfigurationError", "V2DynamicCodeGateway"]
