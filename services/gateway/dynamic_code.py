"""MCBEWS/2 adapter for the dynamic-JS executor.

Every call passes the host-side gate first: feature flag, player permissions, UTF-8 code size and the shared admission guards.  Rejected calls
never reach ``V2Bridge.request``. The transport deadline (``DEADLINE_SECONDS``)
is independent of the Addon's execution budget and sits below the SDK request
timeout: when it expires the gateway sends one targeted ``eval_cancel`` and the
tool returns ``UNKNOWN``.  Execution requests carry a host-generated
``request_id`` that the addon uses as its active-execution key, so a cancelled
tool run (``#stop`` / disconnect) can send ``eval_cancel`` right away and a
background watcher retries a confirmed miss only if the SDK also times out.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from mcbe_ws_sdk import NegotiationError, RequestClosedError, V2Bridge

from config.logging import get_logger
from config.observability import step_event_recorder
from config.settings import Settings
from services.agent.contracts import (
    DeploymentTarget,
    DynamicCodeOutcome,
    DynamicCodeStatus,
)
from services.agent.dynamic_js.access import script_rejection
from services.agent.dynamic_js.guards import (
    WORLD_DEPLOYMENT_ID,
    GuardRules,
    GuardViolation,
    check_code,
    check_subscription_signal,
    load_guard_rules,
)
from services.agent.dynamic_js.public import (
    ENTRY_FIELDS,
    OWNED_RUNTIME_FIELDS,
    SCHEDULE_FIELDS,
    WORLD_RUNTIME_FIELDS,
    public,
    public_deployments,
)
from services.agent.export.compiler import workspace_entry
from services.agent.script_feedback import Publication, ScriptInbox, ScriptRegistry
from services.agent.script_preflight import check_js
from services.agent.tools.manager import ToolManager
from services.agent.workspace_maps import WorkspaceCode, artifact_version
from services.gateway.dynamic_receipts import (
    _integer,
    _string,
    _string_tuple,
    interpret,
)
from services.gateway.dynamic_transport import Cancellation, DynamicCodeTransport, Receipt
from services.permissions import PermissionService

logger = get_logger(__name__)

_OWNER_PREFIX = "player:"
#: 轮次 → 会话映射的有界记忆；长期在线玩家也不会无限增长。
_MAX_TURN_CONVERSATIONS = 512
_REGISTRY_METHOD = "eval_registry"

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


def _owner(player_name: str) -> str:
    return f"{_OWNER_PREFIX}{player_name}"


class V2DynamicCodeGateway:
    """Gate, forward, classify and audit dynamic-JS capability calls."""

    def __init__(
        self, bridge: V2Bridge, settings: Settings, *, permissions: PermissionService | None = None,
        world_id_nowait: Callable[[UUID], str | None] | None = None,
    ) -> None:
        self._bridge = bridge
        self._transport = DynamicCodeTransport(bridge)
        self._config = settings.agent.dynamic_js
        self._permissions = permissions or PermissionService(settings)
        self._world_id_nowait = world_id_nowait
        self._enabled = frozenset(spec.name for spec in ToolManager.from_settings(settings.agent).enabled)
        self.scripts = ScriptRegistry()
        self._private_access: Callable[[UUID, str, str], bool] | None = None
        self._reconcile_scopes: dict[UUID, object] = {}
        self._instance_checks: dict[tuple[UUID, str], asyncio.Task[None]] = {}
        self._checking_events: dict[tuple[UUID, str], list[dict[str, Any]]] = {}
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
        self._temporary_requests: dict[tuple[str, str], UUID] = {}
        # 每次发布时的活动会话：故障只回原对话，断线重连不自动选旧对话。
        self._turn_conversations: dict[tuple[UUID, str, str], str] = {}
        self._turn_conversation_order: deque[tuple[UUID, str, str]] = deque()

    async def _call(
        self, connection_id: UUID, player_name: str, *, method: str, params: dict[str, object],
        kind: str, code: str, mode: str, grants: object, audit: bool = True,
        execution_id: str = "", report: Receipt | None = None,
        publication: Publication | None = None,
    ) -> tuple[dict[str, Any] | None, DynamicCodeOutcome]:
        async def audit_cancel(cancel: Cancellation) -> None:
            timing: dict[str, object] = {"cancel_ms": cancel.elapsed_ms, "cancel_outcome": cancel.outcome}
            if cancel.outcome in ("hit", "miss"):
                timing["cancelled"] = cancel.outcome == "hit"
            await self._audit(
                "cancel", connection_id, player_name, code=code, mode=mode, grants=grants,
                cancel=cancel, timing=timing, execution_id=execution_id,
            )

        observed = await self._transport.request(
            connection_id, method, params, deadline=DEADLINE_SECONDS, execution_id=execution_id,
            on_cancel=audit_cancel, report=report,
        )
        workspace = kind == "deployment_put" and params.get("kind") == "workspace"
        # 停用和删除共用桥方法，个人调度不使用世界部署存储。
        receipt_kind = "schedule" if params.get("target") == "schedule" else kind
        result, outcome = interpret(observed, receipt_kind, workspace=workspace)
        if publication is not None:
            failure = self.scripts.settle(
                connection_id, publication, result, workspace=workspace,
                pending=outcome.status is DynamicCodeStatus.UNKNOWN or bool((outcome.data or {}).get("persisted")),
            )
            if failure:
                result = None
                outcome = DynamicCodeOutcome(
                    status=DynamicCodeStatus.UNKNOWN, reason=failure,
                    message=("保存回执缺少本次发布的关联证据。" if failure == "INVALID_RESPONSE"
                             else "运行回执无法关联本次执行。"),
                    execution_phase="unknown", side_effects="possible",
                )
        if kind == "unsubscribe" and result is not None and result.get("removed") is not True:
            result = None
            outcome = DynamicCodeOutcome(
                status=DynamicCodeStatus.REJECTED, reason="NOT_FOUND",
                message=f"没有属于你的订阅：{params['key']}", data={"remote_receipt": True},
            )
        if audit:
            receipt = result or outcome.data or {}
            await self._audit(
                kind, connection_id, player_name, code=code, mode=mode, grants=grants,
                outcome=outcome, ticks=_integer(receipt.get("ticks")),
                execution_id=publication.execution if workspace and publication else "",
                frames=len(_string_tuple(receipt.get("frames"))) if result else len(outcome.frames),
            )
        return result, outcome

    async def _publish(
        self, connection_id: UUID, player_name: str, *, request: str, target: str,
        key: str, params: dict[str, object], code: str, mode: str, grants: list[str],
        method: str, kind: str, execution_id: str = "",
        report: Receipt | None = None, tool: str,
    ) -> tuple[dict[str, Any] | None, DynamicCodeOutcome]:
        if mode == "function" and WorkspaceCode.checked(code):
            checked = code.preflight
            source_map = code.source_map
            if target == "world":
                entry = workspace_entry(_string(checked.get("entry")))
                if entry is not None:
                    params.update(entry=entry.as_posix(), compile_hash=artifact_version(code))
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
        # 预检可能跨过一次改权。登记和下发之间不再等待；已发请求只按真实回执结算。
        if rejection := await self._access(
            connection_id, player_name, tool, deploy=target == "world", code=code, mode=mode, grants=grants,
        ):
            return None, rejection
        if "command" in grants and not self._commands_allowed(connection_id, player_name):
            grants.remove("command")
        execution = execution_id or uuid4().hex
        params["execution_id"] = execution
        params["code"] = str(code)
        conversation = self._turn_conversations.get((connection_id, player_name, request), "")
        record = self.scripts.begin(connection_id, player_name, request, target, key, execution,
                                    workspace=source_map is not None, source_map=source_map,
                                    conversation=conversation)
        if record is None:
            return None, DynamicCodeOutcome(status=DynamicCodeStatus.REJECTED,
                                            reason="SCRIPT_REGISTRY_LIMIT",
                                            message="执行关联 ID 冲突或登记已满，未下发。")
        if request and (target == "temporary" or params.get("temporary") is True):
            # 下发后的取消或超时仍可能留下本轮资源。
            self._temporary_requests[(player_name, request)] = connection_id
        result, outcome = await self._call(
            connection_id, player_name, params=params, code=code, mode=mode, grants=grants,
            execution_id=execution if target in ("temporary", "schedule") else "",
            publication=record, method=method, kind=kind, audit=kind != "execute", report=report,
        )

        if target == "world" and result is not None:
            runtime = result.get("runtime")
            result = public(result, (
                "ok", "kind", "deployment_id", "version", "status", "persistent", "restore_on_reload",
            ))
            # 只有已确认属于本次发布的实例才能带回关联 ID。
            if isinstance(runtime, dict) and record.instance and record.instance == runtime.get("instance_id"):
                result["runtime"] = public(runtime, WORLD_RUNTIME_FIELDS + (
                    "deployment_id", "version", "instance_id", "execution_id",
                ))

        # 工作区由 run_workspace 合并预检报告。短脚本的 truncated 留给游戏回执。
        if source_map is None:
            details = dict(outcome.data or {})
            if "typecheck_ms" in checked:
                details["typecheck_ms"] = checked["typecheck_ms"]
            if checked.get("diagnostics"):
                details["diagnostics"] = checked["diagnostics"]
            outcome = replace(
                outcome,
                data=details,
                message=outcome.message + ("预检诊断已截断。" if checked.get("truncated") else ""),
            )
        return result, outcome

    async def _recover(self, connection_id: UUID, record: Publication, *,
                       checking: list[dict[str, Any]] | None = None,
                       still_current: Callable[[], bool] | None = None) -> None:
        # 查询也只用本机发布账本中的玩家和执行 ID；不信任通知声称的触发者。
        if still_current is not None and not still_current():
            return
        observed = await self._transport.query(
            connection_id, _REGISTRY_METHOD, {"player": record.player, "execution_id": record.execution},
        )
        if observed.error is not None:
            logger.warning("script_recovery_unavailable", error_type=type(observed.error).__name__)
            return
        response = observed.response
        result = response.get("result") if isinstance(response, dict) else None
        if not isinstance(result, dict) or result.get("ok") is not True:
            return
        if still_current is not None and not still_current():
            return
        if self._private_access is not None and not self._can_read_private(
                connection_id, record.player, record.conversation):
            return
        verifier = self._instance_checks.get((connection_id, record.execution))
        self.scripts.reconcile(
            connection_id, record, result,
            defer_terminal=bool(
                (verifier and not verifier.done() and verifier is not asyncio.current_task())
                or (checking and len(checking) > 1)
            ),
        )

    def _diagnostics_allowed(
        self, connection: UUID, world: str | None, player: str, conversation: str,
    ) -> bool:
        if not world or not self._config.enabled or not self._permissions.allows(player, world, "mcai.script"):
            return False
        if self._world_id_nowait is not None and self._world_id_nowait(connection) != world:
            return False
        try:
            return self._private_access is None or bool(conversation and self._private_access(
                connection, player, conversation,
            ))
        except Exception:
            return False

    async def reconcile_faults(self, connection_id: UUID, world_id: str | None, player_name: str,
                               conversation_id: str) -> None:
        """恢复和自然轮次核对活跃实例，并为原会话补查退订后的解绑故障。"""
        if not self._diagnostics_allowed(connection_id, world_id, player_name, conversation_id):
            return
        self.scripts.bind(connection_id, world_id)
        await self._reconcile(connection_id, player_name, conversation_id, include_cleanup=True)

    def disconnect(self, connection_id: UUID) -> None:
        self.scripts.disconnect(connection_id)
        self._reconcile_scopes.pop(connection_id, None)
        for key, task in tuple(self._instance_checks.items()):
            if key[0] == connection_id:
                self._instance_checks.pop(key, None)
                self._checking_events.pop(key, None)
                task.cancel()

    async def _reconcile(
        self, connection_id: UUID, player_name: str, conversation_id: str, *,
        include_cleanup: bool = False,
    ) -> None:
        records = self.scripts.records_for(connection_id, player_name, conversation_id)
        if not records and not include_cleanup:
            return
        # 即使重连复用连接标识和世界，断线前的普通补查也不能写回账本。
        scope = self._reconcile_scopes.setdefault(connection_id, object())
        world = self.scripts.world(connection_id)

        def valid() -> bool:
            return (self._reconcile_scopes.get(connection_id) is scope
                    and self.scripts.world(connection_id) == world
                    and self._diagnostics_allowed(connection_id, world, player_name, conversation_id))

        # 不为每拍轮询；在相关轮次或显式查看时做有界只读核对。
        try:
            async with asyncio.timeout(2):
                for i in range(0, len(records), 4):
                    if not valid():
                        return
                    await asyncio.gather(*(
                        self._recover(connection_id, r, still_current=valid)
                        for r in records[i:i+4] if not r.superseded
                    ))
                if include_cleanup and valid():
                    cleanup = self.scripts.take_cleanup_reads(
                        connection_id, player_name, conversation_id, limit=4,
                    )
                    await asyncio.gather(*(
                        self._recover(connection_id, r, still_current=valid) for r in cleanup
                    ))
        except TimeoutError:
            logger.warning("script_recovery_timeout", connection_id=str(connection_id))

    def set_fault_listener(self, listener: Callable[[UUID, str], None], *,
                           access: Callable[[UUID, str, str], bool] | None = None) -> None:
        self.scripts.on_fault = listener
        self._private_access = access

    def _can_read_private(self, connection: UUID, player: str, conversation: str) -> bool:
        world = self._world(connection)
        return (self._private_access is not None and world == self.scripts.world(connection)
                and self._diagnostics_allowed(connection, world, player, conversation))

    def receive_runtime_error(self, connection_id: UUID, payload: Mapping[str, Any]) -> bool:
        if self.scripts.receive(connection_id, payload):
            return True
        pub = self.scripts.unverified_instance(connection_id, payload)
        if not pub or not self._can_read_private(connection_id, pub.player, pub.conversation):
            return False
        key = (connection_id, pub.execution)
        instance = (connection_id, pub.execution, str(payload["instance_id"]))
        event = pub.parse(payload)
        assert event is not None
        signal = (*instance, event["seq"])
        pending = self._checking_events.get(key)
        if pending is not None and not self._instance_checks[key].done():
            if signal in self._checked_instances and not any(
                    (x["instance_id"], x["seq"]) == signal[-2:] for x in pending):
                return False
            if not pub.buffer(event, pending):
                return False
            if signal not in self._checked_instances:
                self._checked_instances.append(signal)
            return True
        if signal in self._checked_instances:
            return False
        self._checked_instances.append(signal)
        pending = [event]
        self._checking_events[key] = pending

        def valid() -> bool:
            return (self._instance_checks.get(key) is asyncio.current_task()
                    and self.scripts.world(connection_id) == pub.world
                    and self._can_read_private(connection_id, pub.player, pub.conversation))

        async def verify() -> None:
            # A distinct signal during the first query earns one trailing read.
            current = pub
            for attempt in range(2):
                async with self._instance_slots:
                    if not valid() or current.superseded:
                        return
                    try:
                        async with asyncio.timeout(2):
                            await self._recover(
                                connection_id, current, checking=pending if not attempt else None,
                                still_current=valid)
                    except TimeoutError:
                        pass
                if not valid():
                    return
                refreshed = self.scripts.reconcile_signals(connection_id, pub, pending)
                if refreshed is None:
                    return
                current = refreshed

        def finished(task: asyncio.Task[None]) -> None:
            # Runs even if cancelled before verify() had its first timeslice.
            if self._instance_checks.get(key) is task:
                self._instance_checks.pop(key)
                self._checking_events.pop(key, None)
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
        if not self._diagnostics_allowed(connection_id, world_id, player_name, conversation_id):
            return None
        # READY_V2 后只读取本连接已协商的传输特性，不额外发探测或推断产品版本。
        audit = step_event_recorder(request_id)
        if audit is not None:
            try:
                ready = await self._bridge.ready(connection_id)
            except (RequestClosedError, NegotiationError):
                pass
            else:
                audit("step.bridge_ready", {"version": ready.version, "features": sorted(ready.features)})
        conversation = conversation_id or self._turn_conversations.get(
            (connection_id, player_name, request_id), ""
        )
        if not self._diagnostics_allowed(connection_id, world_id, player_name, conversation):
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

        def allowed() -> bool:
            return (self.scripts.world(connection_id) == world_id
                    and self._diagnostics_allowed(connection_id, world_id, player_name, conversation))

        if not allowed():
            return None
        return ScriptInbox(self.scripts, connection_id, player_name, request_id, budget,
                           conversation=conversation, allowed=allowed)

    def fault_diagnosis_due(self, connection_id: UUID, player_name: str, conversation_id: str) -> bool:
        return (self._config.fault_feedback.enabled
                and self._diagnostics_allowed(connection_id, self._world(connection_id), player_name, conversation_id)
                and self.scripts.diagnosis_due(connection_id, player_name, conversation_id))

    async def start_fault_diagnosis(
        self, connection_id: UUID, world_id: str | None, player_name: str,
        conversation_id: str, request_id: str, budget: int,
    ) -> ScriptInbox | None:
        """主动诊断入口：占用一次诊断额度并认领该发布请求的故障。"""

        if not self._diagnostics_allowed(connection_id, world_id, player_name, conversation_id):
            return None
        if not world_id or not self._config.fault_feedback.enabled:
            return None
        self.scripts.bind(connection_id, world_id)
        record = self.scripts.take_diagnosis(connection_id, player_name, conversation_id)
        if record is None:
            return None
        inbox = ScriptInbox(self.scripts, connection_id, player_name, request_id, budget,
                            conversation=conversation_id, origin_request=record.request,
                            allowed=lambda: self.scripts.world(connection_id) == world_id
                            and self._diagnostics_allowed(connection_id, world_id, player_name, conversation_id))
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
        command_allowed: bool = True,
    ) -> DynamicCodeOutcome:
        if mode != "function" or type(code) is not WorkspaceCode:
            code = str.__str__(code)
        tool = "run_workspace" if type(code) is WorkspaceCode else "execute_js"
        grants = ["world_write"]
        if command_allowed and self._commands_allowed(connection_id, player_name):
            grants.append("command")
        rejection = await self._authorize(
            connection_id,
            player_name,
            tool=tool,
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
        report = Receipt()
        result, outcome = await self._publish(
            connection_id, player_name, request=turn_id,
            target="schedule" if deployment_id else "temporary", key=deployment_id or "",
            method="eval_execute",
            params=params,
            tool=tool,
            kind="execute",
            code=code,
            mode=mode,
            grants=grants,
            execution_id=execution_id,
            report=report,
        )
        # 预检或登记失败时没有桥请求，不合成往返耗时。
        elapsed = report.round_trip_ms
        if elapsed is None:
            return outcome
        receipt = result or outcome.data or {}
        timing: dict[str, float] = {"round_trip_ms": elapsed}
        typecheck_ms = (outcome.data or {}).get("typecheck_ms")
        if isinstance(typecheck_ms, int):
            timing["typecheck_ms"] = typecheck_ms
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
            outcome = replace(
                outcome, status=DynamicCodeStatus.FAILED, reason="BUSINESS_FAILED",
                message=outcome.message + "业务执行失败。",
                execution_phase="completed", side_effects="possible",
                value_preview=_string(result.get("value_preview")),
                logs=_string_tuple(result.get("logs")),
            )
            result = None
        details = dict(outcome.data or {})
        if receipt.get("truncated") is True:
            details["truncated"] = True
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
        if result is None:
            if outcome.status is DynamicCodeStatus.UNKNOWN:
                outcome = replace(outcome, execution_phase="unknown", side_effects="possible")
            outcome = replace(outcome, data=details)
        else:
            message = outcome.message
            if deployment_id and not active_runtime:
                message += "入口已完成，未登记新调度，未替换同名旧版。"
            outcome = DynamicCodeOutcome(
                status=outcome.status,
                value_preview=_string(result.get("value_preview")),
                value_type=_string(result.get("value_type")),
                logs=_string_tuple(result.get("logs")),
                frames=_string_tuple(result.get("frames")),
                reason=_string(result.get("reason")),
                execution_phase="registered" if active_runtime else "completed",
                message=message,
                data=details,
                side_effects=_string(result.get("side_effects")) or "possible",
            )
        await self._audit(
            "execute", connection_id, player_name, code=code, mode=mode, grants=grants,
            outcome=outcome, ticks=_integer(receipt.get("ticks")),
            frames=len(outcome.frames) or len(_string_tuple(receipt.get("frames"))),
            timing={**timing, **report.timing()},
            execution_id=execution_id,
        )
        return outcome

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
        code = str.__str__(code)
        grants = ["world_write"]
        rejection = await self._authorize(
            connection_id,
            player_name,
            tool="subscribe_js",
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
        result, outcome = await self._publish(
            connection_id, player_name, request=request_id, target="subscription", key=key,
            method="eval_subscribe",
            params=params,
            tool="subscribe_js",
            kind="subscribe",
            code=code,
            mode="",
            grants=grants,
        )
        if result is None:
            return outcome

        data: dict[str, object] = {
            **(outcome.data or {}),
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
            message=outcome.message,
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
        if kind != "workspace" or type(code) is not WorkspaceCode:
            code = str.__str__(code)
        grants = ["world_write"]
        tool = "run_workspace" if kind == "workspace" else "put_js_deployment"
        rejection = await self._authorize(
            connection_id, player_name, tool=tool, deploy=True, code=code, mode="", grants=grants
        )
        if rejection is not None:
            return rejection
        if kind == "event":
            violation = check_subscription_signal(signal)
            if violation is not None:
                return self._violation_outcome(violation)
        mode = "function" if kind == "workspace" else "deployment"
        if not WORLD_DEPLOYMENT_ID.fullmatch(deployment_id):
            await self._audit_rejection(
                connection_id, player_name, code=code, mode=mode,
                grants=grants, reason="INVALID_DEPLOYMENT_ID",
            )
            return DynamicCodeOutcome(
                status=DynamicCodeStatus.REJECTED,
                reason="INVALID_DEPLOYMENT_ID",
                message="世界部署 ID 仅允许 1–128 个 ASCII 字母、数字、下划线或连字符，例如 fireworks-1。",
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
            kind="deployment_put", tool=tool,
            code=code,
            mode=mode,
            grants=grants,
        )
        if result is not None:
            deployed = self._deployment_outcome({**result, **(outcome.data or {})}, "deployment_put", kind=kind)
            outcome = replace(deployed, message=outcome.message + deployed.message)
        if kind == "workspace" and params.get("execution_id"):
            execution = _string(params["execution_id"])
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
        listed = await self._read_list(connection_id, player_name, conversation_id, world=True)
        if isinstance(listed, DynamicCodeOutcome):
            return listed
        # 世界共享列表只允许公共状态；私有故障另外从已验证归属的账本提取。
        result, owned = listed
        result = public_deployments(result, owned)
        self._attach_faults(result, owned)
        return self._deployment_outcome(result, "deployment_list")

    async def _read_list(
        self, connection_id: UUID, player_name: str, conversation_id: str, *, world: bool,
    ) -> tuple[dict[str, Any], tuple[Publication, ...]] | DynamicCodeOutcome:
        tool = "list_js_deployments" if world else "list_js_subscriptions"
        if rejection := await self._access(connection_id, player_name, tool):
            return rejection
        scope = self.scripts.world(connection_id)
        allowed = self._can_read_private(connection_id, player_name, conversation_id)

        def same_scope() -> bool:
            return (allowed and scope == self.scripts.world(connection_id)
                    and self._can_read_private(connection_id, player_name, conversation_id))

        result, outcome = await self._call(
            connection_id, player_name, method="eval_deployment_list" if world else _REGISTRY_METHOD,
            params={} if world else {"player": player_name}, kind="deployment_list" if world else "registry",
            code="", mode="", grants=(), audit=world,
        )
        if result is None:
            # 失败信封也可能带原始实例、日志和错误正文。只保留失败类型和回执来源。
            return replace(
                outcome, message="脚本列表查询失败。", logs=(), frames=(),
                data={"remote_receipt": True} if (outcome.data or {}).get("remote_receipt") else None,
            )
        if same_scope():
            await self._reconcile(connection_id, player_name, conversation_id)
        if rejection := await self._access(connection_id, player_name, tool):
            return rejection
        if not same_scope():
            return result, ()
        return result, tuple(r for r in self.scripts.records_for(connection_id, player_name, conversation_id)
                             if (r.target == "world") == world)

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
        outcome = await self._deployment_action(
            connection_id, player_name, deployment_id, "eval_deployment_disable", target
        )
        if (
            target == "world"
            and outcome.status is DynamicCodeStatus.REJECTED
            and outcome.reason == "STORAGE_BUDGET_EXCEEDED"
        ):
            return replace(
                outcome,
                message="存储空间不足，停用状态未保存，原任务仍在运行。",
            )
        return outcome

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
        if target not in ("world", "schedule"):
            return DynamicCodeOutcome(
                status=DynamicCodeStatus.REJECTED, reason="INVALID_TARGET",
                message="target 必须指定 world 或 schedule。",
            )
        tool = "disable_js_deployment" if method == "eval_deployment_disable" else "delete_js_deployment"
        if rejection := await self._access(connection_id, player_name, tool, deploy=target == "world"):
            return rejection
        if not deployment_id or len(deployment_id) > 128:
            return DynamicCodeOutcome(
                status=DynamicCodeStatus.REJECTED,
                reason="INVALID_DEPLOYMENT_ID",
                message="deployment_id 必须是 1 到 128 个字符。",
            )
        world = self.scripts.world(connection_id)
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
        # 元数据仅供账本核销，不向执行停用操作的其他管理员披露发布关联。
        result = result.copy()
        self.scripts.stop_from_receipt(world, player_name, target, deployment_id, result)
        result.pop("stopped_execution_id", None)
        if target == "schedule":
            return DynamicCodeOutcome(
                status=DynamicCodeStatus.EXECUTED,
                value_type="schedule",
                data={key: value for key, value in result.items() if key != "ok"},
                execution_phase="completed",
                side_effects="schedule_cleanup",
            )
        result = public(result, ("kind", "deployment_id", "enabled", "removed", "version", "target"))
        outcome = self._deployment_outcome(result, method.removeprefix("eval_"))
        if method == "eval_deployment_disable":
            return replace(outcome, message="已停用，部署记录仍占用世界持久部署空间。")
        return outcome

    @staticmethod
    def _deployment_outcome(
        result: dict[str, Any], operation: str, *, kind: str = "event"
    ) -> DynamicCodeOutcome:
        data = {key: value for key, value in result.items() if key != "ok"}
        if operation == "deployment_put" and kind == "workspace":
            data.setdefault("kind", "workspace")
            data.setdefault("target", "world")
        if operation == "deployment_put":
            data.update(lifecycle="persistent", effect_verified=False)
        return DynamicCodeOutcome(
            status=DynamicCodeStatus.EXECUTED,
            value_type="deployment",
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
            tool="unsubscribe_js",
            code="",
            mode="",
            grants=(),
        )
        if rejection is not None:
            return rejection

        world = self.scripts.world(connection_id)
        owner = _owner(player_name)
        result, outcome = await self._call(
            connection_id,
            player_name,
            method="eval_unsubscribe",
            params={"key": key, "owner": owner},
            kind="unsubscribe",
            code="",
            mode="",
            grants=(),
        )
        if result is None:
            return outcome
        self.scripts.stop_from_receipt(world, player_name, "subscription", key, result)
        return DynamicCodeOutcome(
            status=DynamicCodeStatus.EXECUTED,
            value_preview=key,
            value_type="subscription",
            data={"key": key, "removed": True},
        )

    async def list_subscriptions(
        self, connection_id: UUID, player_name: str, *, conversation_id: str = ""
    ) -> DynamicCodeOutcome:
        listed = await self._read_list(connection_id, player_name, conversation_id, world=False)
        if isinstance(listed, DynamicCodeOutcome):
            return listed
        result, owned = listed
        owner = _owner(player_name)

        def scoped(runtime: object) -> bool:
            return isinstance(runtime, dict) and any(
                r.matches(runtime) and r.instance == runtime.get("instance_id") for r in owned
            )

        # Keep public status and counters. Raw SDK rows may also contain error
        # bodies, execution/turn IDs and other players' trigger information.
        entries = []
        for entry in result.get("entries") or ():
            if not isinstance(entry, dict) or entry.get("owner") != owner:
                continue
            row = public(entry, ENTRY_FIELDS)
            if scoped(entry.get("runtime")):
                row["runtime"] = public(entry["runtime"], OWNED_RUNTIME_FIELDS)
            entries.append(row)
        registry: dict[str, object] = {"size": len(entries), "entries": entries}
        rows = []
        if isinstance(schedules := result.get("schedules"), list):
            for item in schedules:
                if not isinstance(item, dict) or item.get("owner") != owner:
                    continue
                row = public(item, SCHEDULE_FIELDS)
                if any(r.target == "schedule" and r.execution == item.get("request_id")
                       and r.instance == item.get("instance_id") and r.key == item.get("deployment_id")
                       for r in owned):
                    row.update(public(item, ("request_id", "turn_id", "instance_id")))
                    if item.get("error"):
                        row["error"] = "TASK_FAILED"  # private diagnostic text comes from the ledger below
                rows.append(row)
            registry["schedules"] = rows
        if result.get("truncated") is True:
            registry["truncated"] = True
            registry["size"] = None  # 未确认归属时不能用返回条数冒充总量
        if result.get("owner") == owner:
            for field, items in (("size", entries), ("schedule_size", rows)):
                total = result.get(field)
                if type(total) is int and total >= len(items):
                    registry[field] = total
        if isinstance(instances := result.get("instances"), list):
            registry["instances"] = [public(row, OWNED_RUNTIME_FIELDS) for row in instances if scoped(row)]
        self._attach_faults(registry, owned)
        return DynamicCodeOutcome(
            status=DynamicCodeStatus.EXECUTED, value_type="subscriptions", data=registry
        )

    # -- admission ------------------------------------------------------------

    def _world(self, connection_id: UUID) -> str | None:
        if self._world_id_nowait is not None:
            return self._world_id_nowait(connection_id)
        world = self.scripts.world(connection_id)
        return None if world.startswith("connection:") else world

    def _commands_allowed(self, connection_id: UUID, player_name: str) -> bool:
        return self._config.allow_commands and self._permissions.allows(
            player_name, self._world(connection_id), "mcai.script", "mcai.command",
        )

    async def _access(
        self, connection_id: UUID, player_name: str, tool: str, *, deploy: bool = False,
        code: str = "", mode: str = "", grants: object = (),
    ) -> DynamicCodeOutcome | None:
        if not self._config.enabled:
            return DynamicCodeOutcome(
                status=DynamicCodeStatus.DISABLED, reason="DISABLED", message="动态 JS 执行未启用。",
            )
        world = self._world(connection_id)
        rejection = script_rejection(
            tool, lambda *nodes: self._permissions.allows(player_name, world, *nodes),
            self._enabled.__contains__, deploy=deploy,
        )
        if not rejection and not world and (deploy or tool == "run_workspace"):
            rejection = DynamicCodeOutcome(
                status=DynamicCodeStatus.REJECTED, reason="WORLD_NOT_READY", message="世界身份尚未就绪。",
            )
        if rejection:
            await self._audit_rejection(
                connection_id, player_name, code=code, mode=mode, grants=grants, reason=rejection.reason,
            )
        return rejection

    async def _authorize(
        self, connection_id: UUID, player_name: str, *, tool: str, deploy: bool = False,
        code: str, mode: str, grants: object,
    ) -> DynamicCodeOutcome | None:
        if rejection := await self._access(
            connection_id, player_name, tool, deploy=deploy, code=code, mode=mode, grants=grants,
        ):
            return rejection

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
        if code and not WorkspaceCode.checked(code, rules):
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
        message = violation.detail
        if violation.line is not None and violation.column is not None:
            message = f"{violation.line}:{violation.column} {message}"
        return DynamicCodeOutcome(
            status=DynamicCodeStatus.REJECTED,
            reason=violation.reason,
            message=message,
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
            rejection=reason,
            byte_count=byte_count,
        )

    async def _audit(
        self,
        kind: str,
        connection_id: UUID,
        player_name: str,
        *,
        code: str = "",
        mode: str = "",
        grants: object = (),
        outcome: DynamicCodeOutcome | None = None,
        cancel: Cancellation | None = None,
        rejection: str = "",
        ticks: int = 0,
        frames: int = 0,
        byte_count: int | None = None,
        timing: dict[str, object] | None = None,
        execution_id: str = "",
    ) -> None:
        bytes_used = (
            len(code.encode("utf-8")) if byte_count is None else byte_count
        )
        if outcome is not None:
            ok, reason = outcome.status is DynamicCodeStatus.EXECUTED, outcome.reason
        elif cancel is not None:
            ok, reason = cancel.outcome in ("hit", "miss"), cancel.reason
        else:
            ok, reason = False, rejection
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
        if outcome is not None:
            payload["status"] = outcome.status.value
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
