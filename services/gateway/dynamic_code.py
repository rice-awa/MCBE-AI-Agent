"""MCBEWS/2 adapter for the administrator dynamic-JS executor.

Every call passes the host-side gate first: feature flag, administrator
identity, UTF-8 code size and the shared admission guards.  Rejected calls
never reach ``V2Bridge.request``. The transport deadline (``DEADLINE_SECONDS``)
is independent of the Addon's execution budget and sits below the SDK request
timeout: when it expires the gateway sends one targeted ``eval_cancel`` and the
tool returns ``UNKNOWN``.  Execution requests carry a host-generated
``request_id`` that the addon uses as its active-execution key, so a cancelled
tool run (``#stop`` / disconnect) can send ``eval_cancel`` right away and a
background watcher can retry it when the SDK reports its own timeout.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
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
from services.agent.script_feedback import Publication, ScriptInbox, ScriptRegistry
from services.agent.script_preflight import check_js
from services.agent.workspace_maps import WorkspaceCode
from services.gateway.agent_gateway import addon_error_code, addon_error_message
from services.gateway.auth import is_admin

logger = get_logger(__name__)

_OWNER_PREFIX = "player:"
#: 轮次 → 会话映射的有界记忆；长期在线玩家也不会无限增长。
_MAX_TURN_CONVERSATIONS = 512
_CANCEL_METHOD = "eval_cancel"
_REGISTRY_METHOD = "eval_registry"
_CANCEL_TIMEOUT_SECONDS = 2.0

#: One deadline for the whole dynamic-JS call chain.  ``server.py`` builds the
#: SDK bridge with ``DEADLINE_SECONDS + CANCEL_MARGIN_SECONDS`` so this deadline
#: always fires first: the gateway owns the immediate cancel and the
#: UNKNOWN/TIMEOUT classification, and a late but successful receipt still
#: arrives as data instead of an SDK ``RequestTimeoutError``.
DEADLINE_SECONDS = 15.0
#: Slack above the gateway deadline covering one ``_CANCEL_TIMEOUT_SECONDS``
#: cancel round trip, so the SDK timeout is a fallback and never pre-empts it.
CANCEL_MARGIN_SECONDS = 5.0


class DynamicJsConfigurationError(ValueError):
    """A dynamic-JS deployment asset (guards file or audit directory) is unusable."""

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


def _owner(player_name: str) -> str:
    return f"{_OWNER_PREFIX}{player_name}"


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


def public_deployments(result: dict[str, Any], owned: tuple[Publication, ...] = ()) -> dict[str, Any]:
    public = {k: result[k] for k in ("schema", "storage_bytes", "size") if k in result}
    fields = ("deployment_id", "schema", "kind", "version", "signal", "enabled", "status",
              "updated_at", "runtime_status", "hits", "successes", "failures", "async_tasks",
              "last_trigger_tick", "listeners", "active_tasks", "completed", "last_success_tick",
              "task_failures", "event_failures")
    rows = []
    for raw in result.get("deployments", []):
        if not isinstance(raw, dict):
            continue
        row = {k: raw[k] for k in fields if k in raw and not isinstance(raw[k], (list, dict))}
        for key in ("error", "last_error"):
            # A raw error message does not become public merely by being uppercase.
            if isinstance(value := raw.get(key), str) and value in {
                "ENTRY_FAILED", "ENTRY_TIMEOUT", "REQUEST_CLOSED", "STORAGE_INVALID",
                "STORAGE_WRITE_FAILED", "STORAGE_STATE_UNKNOWN", "GUARD_REJECTED", "INVALID_PARAMS",
                "REGISTRATION_FAILED", "HANDLER_RETURNED_FALSE", "HANDLER_THROW", "HANDLER_REJECTED",
            }:
                row[key] = value
        if isinstance(runtime := raw.get("runtime"), dict):
            row["runtime"] = {k: runtime[k] for k in (
                "target", "state", "listeners", "active_tasks", "completed",
                "last_success_tick", "task_failures", "event_failures", "errors_truncated",
            ) if k in runtime and not isinstance(runtime[k], (list, dict))}
            for pub in owned:
                # Shared Addon summaries omit private IDs. Join only a verified
                # publication, never another revision that happens to share its name.
                if (pub.target == runtime.get("target") == "world" and pub.key == raw.get("deployment_id")
                        and type(raw.get("version")) is int and pub.version == raw["version"]
                        and pub.instance and pub.instance == runtime.get("instance_id")):
                    row["runtime"].update(execution_id=pub.execution, instance_id=pub.instance, version=pub.version)
                    break
        rows.append(row)
    public["deployments"] = rows
    return public


class V2DynamicCodeGateway:
    """Gate, forward, classify and audit dynamic-JS capability calls."""

    def __init__(self, bridge: V2Bridge, settings: Settings) -> None:
        self._bridge = bridge
        self._settings = settings
        self._config = settings.agent.dynamic_js
        self.scripts = ScriptRegistry()
        self._private_access: Callable[[UUID, str, str], bool] | None = None
        self._instance_checks: dict[tuple[UUID, str], asyncio.Task[None]] = {}
        self._instance_slots = asyncio.Semaphore(32)
        self._checked_instances: deque[tuple[UUID, str, str, int]] = deque(maxlen=_MAX_TURN_CONVERSATIONS)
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
        self._cancel_watchers: set[asyncio.Task[Any]] = set()
        # Execution ids whose cancel the addon acknowledged; a timeout watcher
        # must not send a second cancel and audit it twice.
        self._cancelled_executions: set[str] = set()
        self._temporary_requests: dict[tuple[str, str], UUID] = {}
        # 每次发布时的活动会话：故障只回原对话，断线重连不自动选旧对话。
        self._turn_conversations: dict[tuple[UUID, str, str], str] = {}
        self._turn_conversation_order: deque[tuple[UUID, str, str]] = deque()

    async def _publish(
        self, connection_id: UUID, player_name: str, *, request: str, target: str,
        key: str, params: dict[str, object], code: str, mode: str, grants: list[str],
        execution_id: str = "",
        **call: Any,
    ) -> tuple[dict[str, Any] | None, DynamicCodeOutcome]:
        # 只有工作区的同快照产物有这个内部类型；模型参数不能跳过检查。
        if isinstance(code, WorkspaceCode):
            checked = code.preflight
            source_map = code.source_map
        else:
            checked = await check_js(code, mode="function" if params.get("signal") else mode,
                                     signal=_string(params.get("signal")) or None, grants=grants)
            source_map = None
        if checked.get("typecheck_status") != "passed":
            reason = _string(checked.get("reason")) or "TYPECHECK_UNAVAILABLE"
            await self._audit_rejection(connection_id, player_name, code=code, mode=mode,
                                        grants=grants, reason=reason)
            return None, DynamicCodeOutcome(
                status=(DynamicCodeStatus.REJECTED if checked.get("status") == "rejected"
                        else DynamicCodeStatus.UNAVAILABLE),
                reason=reason, message=_string(checked.get("message")), data=checked,
            )
        execution = execution_id or uuid4().hex
        params["execution_id"] = execution
        params["code"] = str(code)
        conversation = self._turn_conversations.get((connection_id, player_name, request), "")
        record = self.scripts.begin(connection_id, player_name, request, target, key, execution,
                                    workspace=isinstance(code, WorkspaceCode), source_map=source_map,
                                    conversation=conversation)
        if record is None:
            return None, DynamicCodeOutcome(status=DynamicCodeStatus.REJECTED,
                                            reason="SCRIPT_REGISTRY_LIMIT",
                                            message="执行关联 ID 冲突或登记已满，未下发。请先核对运行实例。")
        result, outcome = await self._call(connection_id, player_name, params=params, code=code,
                                           mode=mode, grants=grants,
                                           execution_id=execution if target in ("temporary", "schedule") else "", **call)
        if result is None:
            if outcome.status != DynamicCodeStatus.UNKNOWN and not (outcome.data or {}).get("persisted"):
                self.scripts.discard(record)
        elif params.get("kind") == "workspace" and not (
            result.get("persistent") is True and result.get("restore_on_reload") is True
            and result.get("deployment_id") == key and type(result.get("version")) is int
            and result["version"] > 0 and result.get("status") == "ready"
            and isinstance(runtime := result.get("runtime"), dict) and record.matches(runtime)
            and runtime.get("version") == result["version"]
        ):
            # A bare success bit or another execution's receipt cannot confirm this write.
            return None, DynamicCodeOutcome(status=DynamicCodeStatus.UNKNOWN, reason="INVALID_RESPONSE",
                                             message="保存回执缺少本次发布的关联证据。",
                                             execution_phase="unknown", side_effects="possible")
        elif result.get("business_ok") is False:
            self.scripts.discard(record)
        elif not self.scripts.confirm(record, result.get("runtime"), connection=connection_id):
            if target in {"schedule", "temporary"} and "runtime" in result:
                # An explicitly foreign/malformed runtime is evidence about a
                # different instance, not proof of our own registration.
                return None, DynamicCodeOutcome(status=DynamicCodeStatus.UNKNOWN, reason="UNCORRELATED_RUNTIME",
                                                message="运行回执无法关联本次执行；先核对，不要直接重放。",
                                                execution_phase="unknown", side_effects="possible")
            self.scripts.discard(record)
        return result, outcome

    async def _recover(self, connection_id: UUID, record: Publication) -> str | None:
        # 查询也只用本机发布账本中的玩家和执行 ID；不信任通知声称的触发者。
        params = {"player": record.player, "execution_id": record.execution}
        try:
            response = await self._bridge.request(connection_id, _REGISTRY_METHOD, params)
        except Exception as exc:  # 只读补查失败不阻断会话，不打印错误原文
            logger.warning("script_recovery_unavailable", error_type=type(exc).__name__)
            return
        result = response.get("result") if isinstance(response, dict) else None
        if not isinstance(result, dict) or result.get("ok") is not True:
            return
        instances = result.get("instances")
        if not isinstance(instances, list) or record.world != self.scripts.world(connection_id):
            return
        # A retired row can precede the live one in the Addon's historical registry.
        # Require one unambiguous live match before changing the current instance.
        matching = [row for row in instances if isinstance(row, dict) and record.matches(row)]
        terminal = {"replaced", "stopped", "completed"}
        live = [row for row in matching if row.get("state") in {"registered", "waiting_event", "running", "failed"}]
        verified = None
        if len(live) == 1:
            if self.scripts.confirm(record, live[0], connection=connection_id):
                verified = _string(live[0]["instance_id"])
        elif not live:
            for row in matching:
                if row.get("instance_id") == record.instance and row.get("state") in terminal:
                    self.scripts.confirm(record, row, connection=connection_id)
                    break
        errors = result.get("errors")
        if isinstance(errors, list):
            for error in errors:
                if isinstance(error, dict) and record.matches(error):
                    self.scripts.receive(connection_id, error)
        return verified

    async def reconcile_faults(self, connection_id: UUID, world_id: str | None, player_name: str,
                               conversation_id: str) -> None:
        """Resume and natural/list reads: reconcile scoped publications, never poll."""
        if not world_id or not self._config.enabled or not is_admin(self._settings, player_name):
            return
        self.scripts.bind(connection_id, world_id)
        await self._reconcile(connection_id, player_name, conversation_id)

    def disconnect(self, connection_id: UUID) -> None:
        self.scripts.disconnect(connection_id)
        for key, task in tuple(self._instance_checks.items()):
            if key[0] == connection_id:
                self._instance_checks.pop(key, None)
                task.cancel()

    async def _reconcile(self, connection_id: UUID, player_name: str, conversation_id: str) -> None:
        records = self.scripts.records_for(connection_id, player_name, conversation_id)
        if not records:
            return
        # 不为每拍轮询；在相关轮次或显式查看时做有界只读核对。
        try:
            async with asyncio.timeout(2):
                for i in range(0, len(records), 4):
                    await asyncio.gather(*(self._recover(connection_id, r) for r in records[i:i+4]))
        except TimeoutError:
            logger.warning("script_recovery_timeout", connection_id=str(connection_id))

    def set_fault_listener(self, listener: Callable[[UUID, str], None], *,
                           access: Callable[[UUID, str, str], bool] | None = None) -> None:
        self.scripts.on_fault = listener
        self._private_access = access

    def _can_read_private(self, connection: UUID, player: str, conversation: str) -> bool:
        try:
            return bool(conversation and self._private_access and self._private_access(connection, player, conversation))
        except Exception:
            return False

    def receive_runtime_error(self, connection_id: UUID, payload: Mapping[str, Any]) -> bool:
        if self.scripts.receive(connection_id, payload):
            return True
        pub = self.scripts.unverified_instance(connection_id, payload)
        if not pub or not self._can_read_private(connection_id, pub.player, pub.conversation):
            return False
        key = (connection_id, pub.execution)
        instance = (connection_id, pub.execution, str(payload["instance_id"]))
        if key in self._instance_checks:
            return True  # the authoritative lookup includes retained faults for this publication
        event = pub.parse(payload)
        assert event is not None
        signal = (*instance, event["seq"])
        if (*instance, 0) in self._checked_instances or signal in self._checked_instances:
            return False
        # On an inconclusive query suppress duplicate packets, not independent later faults.
        self._checked_instances.append(signal)

        async def verify() -> None:
            try:
                # Only verified, bounded ledger publications can queue; signals
                # coalesce per publication. Limit active lookups, not accepted first faults.
                async with self._instance_slots:
                    if (self.scripts.world(connection_id) != pub.world or pub.superseded
                            or not self._can_read_private(connection_id, pub.player, pub.conversation)):
                        return
                    async with asyncio.timeout(2):
                        verified = await self._recover(connection_id, pub)
                if not self._can_read_private(connection_id, pub.player, pub.conversation):
                    return
                if verified and verified != event["instance_id"]:
                    self._checked_instances.append((*instance, 0))  # definitively obsolete
                    return
                for current in self.scripts.records_for(connection_id, pub.player, pub.conversation):
                    if (current.execution == pub.execution and current.instance == event["instance_id"]
                            and current.version == event.get("version")):
                        self.scripts.accept_verified(connection_id, current, event)
                        break
            except TimeoutError:
                pass  # explicit resume/list/natural reads remain available; never poll

        def finished(task: asyncio.Task[None]) -> None:
            # Runs even if cancelled before verify() had its first timeslice.
            if self._instance_checks.get(key) is task:
                self._instance_checks.pop(key)
            if not task.cancelled() and (error := task.exception()) is not None:
                logger.warning("script_instance_check_failed", error_type=type(error).__name__)

        task = asyncio.create_task(verify())
        self._instance_checks[key] = task
        task.add_done_callback(finished)
        return True

    async def script_inbox(
        self, connection_id: UUID, world_id: str | None, player_name: str, request_id: str,
        budget: int, *, conversation_id: str = '',
    ) -> ScriptInbox | None:
        if not self._config.enabled or not is_admin(self._settings, player_name):
            return None
        conversation = conversation_id or self._turn_conversations.get(
            (connection_id, player_name, request_id), ""
        )
        if not world_id:
            return None
        if conversation_id:
            key = (connection_id, player_name, request_id)
            if key not in self._turn_conversations:
                self._turn_conversation_order.append(key)
                while len(self._turn_conversation_order) > _MAX_TURN_CONVERSATIONS:
                    self._turn_conversations.pop(
                        self._turn_conversation_order.popleft(), None
                    )
            self._turn_conversations[key] = conversation_id
        await self.reconcile_faults(connection_id, world_id, player_name, conversation)
        return ScriptInbox(self.scripts, connection_id, player_name, request_id, budget,
                           conversation=conversation)

    def fault_diagnosis_due(self, connection_id: UUID, player_name: str, conversation_id: str) -> bool:
        return self.scripts.diagnosis_due(connection_id, player_name, conversation_id)

    async def start_fault_diagnosis(
        self, connection_id: UUID, world_id: str | None, player_name: str,
        conversation_id: str, request_id: str, budget: int,
    ) -> ScriptInbox | None:
        """主动诊断入口：占用一次诊断额度并认领该发布请求的故障。"""

        if not self._config.enabled or not is_admin(self._settings, player_name):
            return None
        if not world_id or not self._config.fault_feedback.enabled:
            return None
        self.scripts.bind(connection_id, world_id)
        record = self.scripts.take_diagnosis(connection_id, player_name, conversation_id)
        if record is None:
            return None
        inbox = ScriptInbox(self.scripts, connection_id, player_name, request_id, budget,
                            conversation=conversation_id, origin_request=record.request)
        return inbox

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
        report = _Receipt()
        result, outcome = await self._publish(
            connection_id, player_name, request=turn_id,
            target="schedule" if deployment_id else "temporary", key=deployment_id or "",
            method="eval_execute",
            params=params,
            kind="execute",
            code=code,
            mode=mode,
            grants=grants,
            execution_id=execution_id,
            audit=False,
            report=report,
        )
        if outcome.data and outcome.data.get("typecheck_status") in ("failed", "unavailable"):
            return outcome
        if outcome.reason == "SCRIPT_REGISTRY_LIMIT":
            return outcome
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
        runtime = receipt.get("runtime")
        active_runtime = (isinstance(runtime, dict) and bool(runtime.get("instance_id"))
                          and runtime.get("state") not in {"completed", "stopped", "replaced"})
        if isinstance(runtime, dict):
            details["runtime"] = runtime
        if isinstance(schedules, list) and schedules:
            details["schedules"] = schedules
        if schedule_count:
            details["scheduled_count"] = schedule_count
        await self._audit(
            "execute", connection_id, player_name, code=code, mode=mode, grants=grants,
            ok=result is not None, reason=outcome.reason, ticks=_integer(receipt.get("ticks")),
            frames=len(_string_tuple(receipt.get("frames"))),
            timing={**timing, **report.timing()},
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
            execution_phase=("registered" if details.get("schedules") or schedule_count > 0 or active_runtime
                             else _string(result.get("phase")) or "completed"),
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
        result, outcome = await self._publish(
            connection_id, player_name, request=request_id, target="subscription", key=key,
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
        if isinstance(result.get("runtime"), dict):
            data["runtime"] = result["runtime"]
        if "evicted" in result:
            data["evicted"] = result["evicted"]
        if temporary:
            data.update(lifetime="turn", temporary=True, expires_at="turn_end")
        return DynamicCodeOutcome(
            status=DynamicCodeStatus.EXECUTED,
            message=("仅本轮有效，轮次结束自动清理；回复后仍需触发请用 put_js_deployment。" if temporary else ""),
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
        signal: str = "",
        code: str,
        request_id: str = "",
        kind: str = "event",
        execution_id: str = "",
    ) -> DynamicCodeOutcome:
        if kind not in ("event", "workspace"):
            return DynamicCodeOutcome(
                status=DynamicCodeStatus.REJECTED,
                reason="INVALID_PARAMS",
                message="部署类型必须是 event 或 workspace。",
            )
        grants = ["world_write"]
        rejection = await self._authorize(
            connection_id, player_name, code=code, mode="", grants=grants
        )
        if rejection is not None:
            return rejection
        if kind == "event":
            violation = check_subscription_signal(signal)
            if violation is not None:
                return self._violation_outcome(violation)
        if not deployment_id or len(deployment_id) > 128:
            return DynamicCodeOutcome(
                status=DynamicCodeStatus.REJECTED,
                reason="INVALID_DEPLOYMENT_ID",
                message="deployment_id 必须是 1 到 128 个字符。",
            )
        params: dict[str, object] = {
            "deployment_id": deployment_id,
            "code": code,
            "player": player_name,
        }
        if kind == "workspace":
            params["kind"] = "workspace"
        else:
            params["signal"] = signal
        result, outcome = await self._publish(
            connection_id, player_name, request=request_id, target="world", key=deployment_id,
            method="eval_deployment_put",
            execution_id=execution_id, params=params,
            kind="deployment_put", audit=kind != "workspace",
            code=code,
            mode="function" if kind == "workspace" else "deployment",
            grants=grants,
        )
        if result is not None:
            outcome = self._deployment_outcome(result, "deployment_put", kind=kind)
        if kind == "workspace" and params.get("execution_id"):
            execution = _string(params["execution_id"])
            # Record the validated outcome, not just an uncorrelated bridge success bit.
            await self._audit("deployment_put", connection_id, player_name, code=code,
                              mode="function", grants=grants, ok=result is not None,
                              reason=outcome.reason, execution_id=execution, status=outcome.status.value)
            return replace(outcome, data={**(outcome.data or {}), "execution_id": execution})
        return outcome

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
        return await self.put_deployment(
            connection_id,
            player_name,
            deployment_id=deployment_id,
            code=code,
            request_id=request_id,
            kind="workspace", execution_id=execution_id,
        )

    async def list_deployments(
        self, connection_id: UUID, player_name: str, *, conversation_id: str = ""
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
        # 世界共享列表只允许公共状态；私有故障另外从已验证归属的账本提取。
        if self._can_read_private(connection_id, player_name, conversation_id):
            await self._reconcile(connection_id, player_name, conversation_id)
        if rejection := await self._authorize(connection_id, player_name, code="", mode="", grants=()):
            return rejection
        owned = (tuple(r for r in self.scripts.records_for(connection_id, player_name, conversation_id)
                       if r.target == "world") if self._can_read_private(connection_id, player_name, conversation_id) else ())
        result = public_deployments(result, owned)
        self._attach_faults(result, owned)
        return self._deployment_outcome(result, "deployment_list")

    @staticmethod
    def _attach_faults(result: dict[str, Any], records: tuple[Publication, ...]) -> None:
        faults = [f.payload for r in reversed(records) if not r.superseded for f in r.errors.values()]
        if faults:
            result["errors"] = faults[:4]
        if len(faults) > 4 or any(r.overflow for r in records):
            result["errors_truncated"] = True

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
        self.scripts.stop(self.scripts.world(connection_id), player_name, target, deployment_id)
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
        result: dict[str, Any], operation: str, *, kind: str = "event"
    ) -> DynamicCodeOutcome:
        data = {key: value for key, value in result.items() if key != "ok"}
        if operation == "deployment_put" and kind == "workspace":
            data.setdefault("kind", "workspace")
            data.setdefault("target", "world")
            data["lifecycle"] = "persistent"
        message = {
            "deployment_put": (
                "已保存到世界并注册，世界重载后会恢复；尚未验证首拍、触发或实际效果。"
                "请用 list_js_deployments 核对版本、实例和最近成功刻。"
                if kind == "workspace"
                else "仅确认持久化与注册，尚未验证触发或实际效果。请用 list_js_deployments 核对。"
            ),
            "deployment_list": "hits 是事件派发数；回调正常返回也可能只做了过滤，不证明目标效果。",
        }.get(operation, "")
        return DynamicCodeOutcome(
            status=DynamicCodeStatus.EXECUTED,
            value_type="deployment",
            message=message,
            data=data,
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
        self.scripts.stop(self.scripts.world(connection_id), player_name, "subscription", key)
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
        self, connection_id: UUID, player_name: str, *, conversation_id: str = ""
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
        if self._can_read_private(connection_id, player_name, conversation_id):
            await self._reconcile(connection_id, player_name, conversation_id)
        if rejection := await self._authorize(connection_id, player_name, code="", mode="", grants=()):
            return rejection
        owned = (tuple(r for r in self.scripts.records_for(connection_id, player_name, conversation_id)
                       if r.target != "world") if self._can_read_private(connection_id, player_name, conversation_id) else ())

        def scoped(runtime: object) -> bool:
            return isinstance(runtime, dict) and any(
                r.matches(runtime) and r.instance == runtime.get("instance_id") for r in owned
            )

        # Keep public status and counters. Raw SDK rows may also contain error
        # bodies, execution/turn IDs and other players' trigger information.
        def public(row: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
            return {k: row[k] for k in fields if k in row and not isinstance(row[k], (dict, list))}

        entries = []
        for entry in result.get("entries") or ():
            if not isinstance(entry, dict) or entry.get("owner") != owner:
                continue
            fields = ("key", "signal", "owner", "owner_only", "hits", "successes", "failures",
                      "async_tasks", "version", "last_trigger_tick")
            row = public(entry, fields)
            if scoped(entry.get("runtime")):
                row["runtime"] = entry["runtime"]
            entries.append(row)
        registry: dict[str, object] = {"size": len(entries), "entries": entries}
        if isinstance(schedules := result.get("schedules"), list):
            rows = []
            for item in schedules:
                if not isinstance(item, dict) or item.get("owner") != owner:
                    continue
                fields = ("deployment_id", "owner", "key", "kind", "status", "last_success_tick",
                          "completed", "total", "generation")
                row = public(item, fields)
                if any(r.target == "schedule" and r.execution == item.get("request_id")
                       and r.instance == item.get("instance_id") and r.key == item.get("deployment_id")
                       for r in owned):
                    row.update(public(item, ("request_id", "turn_id", "instance_id")))
                    if item.get("error"):
                        row["error"] = "TASK_FAILED"  # private diagnostic text comes from the ledger below
                rows.append(row)
            registry["schedules"] = rows
        if isinstance(instances := result.get("instances"), list):
            registry["instances"] = [row for row in instances if scoped(row)]
        self._attach_faults(registry, owned)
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
                {task}, timeout=DEADLINE_SECONDS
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


__all__ = [
    "CANCEL_MARGIN_SECONDS",
    "DEADLINE_SECONDS",
    "DynamicJsConfigurationError",
    "V2DynamicCodeGateway",
]
