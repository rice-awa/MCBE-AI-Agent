"""动态脚本 RPC 和审计：统一处理传输错误、超时和迟到取消。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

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
    DynamicCodeOutcome,
    DynamicCodeStatus,
)
from services.gateway.agent_gateway import addon_error_code, addon_error_message

logger = get_logger(__name__)
_CANCEL_METHOD = "eval_cancel"
_CANCEL_TIMEOUT_SECONDS = 2.0

# Envelope reasons that mean "the addon could not run this now", not "your code
# was refused".
_ENVELOPE_UNAVAILABLE_REASONS = frozenset(
    {"WORLD_NOT_READY", "EVAL_UNAVAILABLE", "BUSY"}
)
#: 存储状态无法确认时，请求可能已经落盘；必须按未知处理，不能当拒绝重放。
_ENVELOPE_UNKNOWN_REASONS = frozenset({"STORAGE_STATE_UNKNOWN"})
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


@dataclass
class _Receipt:
    """What the host actually observed for one capability request.

    Every field stays ``None`` until that stage was observed, so an audit line
    never claims a cancel, a reply size or a receipt class that did not happen.
    """

    request_bytes: int | None = None
    response_bytes: int | None = None
    #: ``handled`` / ``timeout`` / ``closed`` / ``invalid``.
    receipt: str | None = None
    #: ``hit`` / ``miss`` / ``failed``; ``not_sent`` when no cancel was attempted.
    cancel_outcome: str | None = None
    cancel_ms: float | None = None

    def timing(self) -> dict[str, object]:
        fields: dict[str, object] = {}
        for name in (
            "request_bytes", "response_bytes", "receipt", "cancel_outcome", "cancel_ms",
        ):
            value = getattr(self, name)
            if value is not None:
                fields[name] = value
        return fields


def _string_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str))


def _integer(value: object) -> int:
    return value if type(value) is int else 0


def _envelope_reason(result: dict[str, object]) -> str:
    return _string(result.get("reason"))


def _status_for_envelope(reason: str, code: str) -> DynamicCodeStatus:
    if reason in _ENVELOPE_UNKNOWN_REASONS or code in _ENVELOPE_UNKNOWN_REASONS:
        return DynamicCodeStatus.UNKNOWN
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


class DynamicCodeTransport(ABC):
    @property
    @abstractmethod
    def _deadline(self) -> float: ...

    def __init__(self, bridge: V2Bridge, settings: Settings) -> None:
        self._bridge = bridge
        self._config = settings.agent.dynamic_js
        self._cancel_watchers: set[asyncio.Task[Any]] = set()
        # Execution ids whose cancel the addon acknowledged; a timeout watcher
        # must not send a second cancel and audit it twice.
        self._cancelled_executions: set[str] = set()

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
        report: _Receipt | None = None,
    ) -> tuple[dict[str, Any] | None, DynamicCodeOutcome]:
        if report is not None:
            report.request_bytes = len(json.dumps(params).encode("utf-8"))
        task = asyncio.create_task(
            self._bridge.request(connection_id, method, params)
        )
        try:
            done, _ = await asyncio.wait(
                {task}, timeout=self._deadline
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
            if report is not None:
                report.receipt = "timeout"
            if execution_id:
                # The deadline fired while the addon may still be running the
                # code; ask it to stop at a checkpoint now instead of waiting
                # for the SDK timeout.  The watcher retries if the request had
                # not reached the addon yet.
                await self._observe_cancel(
                    report,
                    connection_id,
                    "",
                    player_name=player_name,
                    code=code,
                    mode=mode,
                    grants=grants,
                    execution_id=execution_id,
                )
            elif report is not None:
                report.cancel_outcome = "not_sent"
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
                report=report,
            )

        try:
            response = task.result()
        except RequestTimeoutError as exc:
            request_id = exc.request_id if isinstance(exc.request_id, str) else ""
            if report is not None:
                report.receipt = "timeout"
            if execution_id:
                await self._observe_cancel(
                    report,
                    connection_id,
                    request_id,
                    player_name=player_name,
                    code=code,
                    mode=mode,
                    grants=grants,
                    execution_id=execution_id,
                )
            elif report is not None:
                report.cancel_outcome = "not_sent"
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
                report=report,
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
            if report is not None:
                report.receipt = "handled"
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
                report=report, remote_receipt=True,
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
                report=report,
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
                report=report,
            )
        except (TimeoutError, RequestClosedError) as exc:
            closed = isinstance(exc, RequestClosedError)
            if report is not None:
                report.receipt = "closed" if closed else "timeout"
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
                report=report,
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
                report=report,
            )

        result = response.get("result") if isinstance(response, dict) else None
        if report is not None and isinstance(response, dict):
            report.response_bytes = len(json.dumps(response).encode("utf-8"))
        if (
            not isinstance(result, dict)
            or type(result.get("ok")) is not bool
            or (
                not result["ok"]
                and not (_envelope_reason(result) or addon_error_code(result) or result.get("phase"))
            )
        ):
            if report is not None:
                report.receipt = "invalid"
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
                report=report,
            )
        if report is not None:
            report.receipt = "handled"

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
        # Order matters: an execution-budget timeout arrives with
        # ``phase="running"`` and must not fall into the completed/failed
        # branch.  It is a real receipt that says "started, outcome unknown".
        if kind == "execute" and (
            envelope_code == "EXECUTION_TIMEOUT" or reason == "EXECUTION_TIMEOUT"
        ):
            status = DynamicCodeStatus.UNKNOWN
            phase = "unknown"
            side_effects = "possible"
            message = (
                "脚本已开始执行但超时，可能已产生部分改动；不要原样重放写操作。"
            )
        elif kind == "execute" and envelope_code == "CANCELLED":
            status = DynamicCodeStatus.CANCELLED
        elif kind == "execute" and phase in {"running", "completed"}:
            status = DynamicCodeStatus.FAILED
        elif envelope_code in {"TIMEOUT", "CANCELLED"} or reason in {"TIMEOUT", "EXECUTION_TIMEOUT"}:
            status = DynamicCodeStatus.UNKNOWN
            phase = "unknown"
            side_effects = "possible"
        workspace = kind == "deployment_put" and params.get("kind") == "workspace"
        if workspace and phase in {"running", "completed"}:
            status = (DynamicCodeStatus.UNKNOWN if reason in {"ENTRY_TIMEOUT", "STORAGE_STATE_UNKNOWN"}
                      else DynamicCodeStatus.FAILED)
            side_effects = "possible"
        if workspace and reason == "STORAGE_STATE_UNKNOWN":
            status = DynamicCodeStatus.UNKNOWN
        return None, DynamicCodeOutcome(
            status=status,
            logs=logs,
            frames=frames,
            reason=reason or envelope_code,
            message=message,
            execution_phase=phase,
            side_effects=side_effects,
            data={**{key: value for key, value in result.items() if key not in {"logs", "frames", "error"}},
                  "remote_receipt": True},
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
        report: _Receipt | None = None,
        remote_receipt: bool = False,
    ) -> tuple[None, DynamicCodeOutcome]:
        timing: dict[str, object] | None = None
        if report is not None:
            if report.cancel_outcome is None:
                # The call ended without a transport timeout, so no cancel was
                # attempted for this execution.
                report.cancel_outcome = "not_sent"
            timing = report.timing()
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
                timing=timing,
            )
        return None, DynamicCodeOutcome(
            status=status, reason=reason, message=message,
            data={"remote_receipt": True} if remote_receipt else None,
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

    async def _observe_cancel(
        self,
        report: _Receipt | None,
        connection_id: UUID,
        request_id: str,
        *,
        player_name: str,
        code: str,
        mode: str,
        grants: object,
        execution_id: str,
    ) -> None:
        """Send one cancel and record what the addon acknowledged.

        The tool audit reports the first attempt; a later retry from the
        timeout watcher only matters when this attempt missed.
        """

        outcome, elapsed_ms = await self._cancel(
            connection_id,
            request_id,
            player_name=player_name,
            code=code,
            mode=mode,
            grants=grants,
            execution_id=execution_id,
        )
        if report is not None:
            report.cancel_outcome = outcome
            report.cancel_ms = elapsed_ms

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
    ) -> tuple[str, float]:
        """Ask the addon to stop one execution; returns ``(outcome, ms)``.

        ``outcome`` is ``hit`` (the addon cancelled it), ``miss`` (the addon
        answered but had nothing to cancel), ``failed`` (the request failed or
        the reply carried no ``cancelled`` flag) or ``not_sent``.  A miss is
        never recorded as cancelled, so the timeout watcher may retry it.
        """

        if execution_id and execution_id in self._cancelled_executions:
            return "hit", 0.0
        if not request_id and not execution_id:
            logger.warning(
                "dynamic_js_cancel_unavailable",
                connection_id=str(connection_id),
                player_name=player_name,
            )
            return "not_sent", 0.0
        params: dict[str, object] = {"id": request_id or execution_id}
        if execution_id:
            params["request_id"] = execution_id
        started = time.monotonic()
        cancelled: bool | None = None
        try:
            response = await asyncio.wait_for(
                self._bridge.request(connection_id, _CANCEL_METHOD, params),
                timeout=_CANCEL_TIMEOUT_SECONDS,
            )
            result = response.get("result") if isinstance(response, dict) else None
            if isinstance(result, dict) and type(result.get("cancelled")) is bool:
                cancelled = result["cancelled"]
            if execution_id and cancelled is True:
                if len(self._cancelled_executions) >= 256:
                    self._cancelled_executions.clear()
                self._cancelled_executions.add(execution_id)
        except Exception as exc:  # noqa: BLE001 - cancellation is best effort
            elapsed_ms = round((time.monotonic() - started) * 1000, 2)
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
                timing={"cancel_ms": elapsed_ms, "cancel_outcome": "failed"},
                execution_id=execution_id,
            )
            return "failed", elapsed_ms
        elapsed_ms = round((time.monotonic() - started) * 1000, 2)
        timing: dict[str, object] = {"cancel_ms": elapsed_ms}
        if cancelled is True:
            timing["cancel_outcome"] = "hit"
            timing["cancelled"] = True
            ok, reason = True, ""
        elif cancelled is False:
            timing["cancel_outcome"] = "miss"
            timing["cancelled"] = False
            ok, reason = True, ""
        else:
            # The addon answered without the boolean: the cancel was delivered
            # but nothing confirms it hit, so it is not recorded as cancelled.
            timing["cancel_outcome"] = "failed"
            ok, reason = False, "INVALID_CANCEL_RESPONSE"
        await self._audit(
            "cancel",
            connection_id,
            player_name,
            code=code,
            mode=mode,
            grants=grants,
            ok=ok,
            reason=reason,
            timing=timing,
            execution_id=execution_id,
        )
        return str(timing["cancel_outcome"]), elapsed_ms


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
        timing: dict[str, object] | None = None,
        execution_id: str = "",
        status: str = "",
    ) -> None:
        bytes_used = (
            len(code.encode("utf-8")) if byte_count is None else byte_count
        )
        payload: dict[str, object] = {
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
            payload.update(timing)
        if execution_id:
            payload["execution_id"] = execution_id
        if status:
            payload["status"] = status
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
