"""Host 发布账本。只用已发送的关联 ID、可信世界和回执确定故障归属。"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from config.observability import record_step_event
from config.redaction import redact_exception

if TYPE_CHECKING:
    from services.agent.workspace_maps import SourceMap

_PHASES = {'interval', 'after', 'batch', 'job', 'event', 'run', 'timeout'}
_RECENT_SECONDS = 3600
_MAX_RECORDS = 512
_MAX_ERRORS = 16
_MAX_SAFE = 2**53 - 1


def _number(value: object, minimum: int = 0) -> bool:
    return type(value) is int and minimum <= value <= _MAX_SAFE


def _identifier(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 128 and value.isprintable()


def _safe(text: str, limit: int = 180) -> str:
    text = ''.join(c if c.isprintable() else ' ' for c in text[:1024])
    text = re.sub(r'(?i)\b(?:sk-[\w-]{8,}|eyJ[\w-]+\.[\w-]+\.[\w-]+)', '[REDACTED]', text)
    text = re.sub(r'(?i)(?:密码|access[_-]?token)\s*[:= ]\s*\S+', '[REDACTED]', text)
    return (redact_exception('!'+text, max_length=limit+1) or '')[1:].replace('<', '＜').replace('>', '＞')


@dataclass(slots=True)
class Fault:
    payload: dict[str, Any]
    delivered: bool = False
    #: 已认领本次消费的请求 ID；空串表示仍可由自然注入或主动诊断接管。
    claimed: str = ''

    def audit_fields(self) -> dict[str, Any]:
        # Identifiers and lifecycle facts only; never copy diagnostic text, source or a stack.
        return {k: self.payload[k] for k in (
            "feedback_id", "origin_request_id", "execution_id", "instance_id", "target",
            "version", "seq", "phase", "occurrences", "faulted_task_stopped",
        ) if k in self.payload}

    def received(self) -> None:
        record_step_event(self.payload['origin_request_id'], 'script.runtime_error',
                          {**self.audit_fields(), 'status': 'received'})

    def report(self, request_id: str, status: str, **extra: Any) -> None:
        record_step_event(request_id, 'step.script_feedback',
                          {**self.audit_fields(), 'status': status, **extra})

    def available(self) -> bool:
        return not self.delivered and not self.claimed

    def claim(self, request_id: str) -> bool:
        if not self.available():
            return False
        self.claimed = request_id
        self.report(request_id, 'claimed')
        return True

    def release(self, request_id: str, reason: str) -> None:
        if self.claimed != request_id:
            return
        self.claimed = ''
        self.report(request_id, 'released', reason=reason)

    def summary(self) -> str:
        data = {k: v for k, v in self.payload.items() if k not in (
            'feedback_id', 'origin_request_id', 'seq', 'generated_column', 'generated_line'
        )}
        if 'mapping_reason' in data:
            for key in ('generated_line', 'generated_column'):
                if key in self.payload:
                    data[key] = self.payload[key]
        return json.dumps(data, ensure_ascii=False, separators=(',', ':'))

    def minimal(self, message: str | None = None) -> str:
        """只保留定位与停止范围的最小诊断；``message`` 可截短。"""

        keys = (
            'name', 'message', 'instance_id', 'deployment_id', 'schedule_key', 'signal',
            'key', 'line', 'file', 'generated_line', 'mapping_reason',
            'faulted_task_stopped', 'phase', 'stage', 'attempts', 'version', 'truncated',
        )
        data = {k: self.payload[k] for k in keys if k in self.payload}
        if message is not None:
            data['message'] = message
        return json.dumps(data, ensure_ascii=False, separators=(',', ':'))


@dataclass(slots=True)
class Publication:
    world: str
    player: str
    request: str
    target: str
    key: str
    execution: str
    workspace: bool = False
    source_map: SourceMap | None = None
    instance: str = ''
    #: 已被替换或恢复换代退下的实例；旧实例故障不能重新接管当前版本。
    retired: frozenset[str] = frozenset()
    version: int | None = None
    #: 发布时该连接的活动会话；只有原会话可以接收或主动诊断这批故障。
    conversation: str = ''
    expires: float = field(default_factory=lambda: time.monotonic() + _RECENT_SECONDS)
    superseded: bool = False
    cleanup_reads_left: int = 0
    restore_failed: bool = False
    #: 每个原发布请求最多一次额外模型请求。
    diagnosis_used: bool = False
    buffered: list[dict[str, Any]] = field(default_factory=list)
    errors: dict[int, Fault] = field(default_factory=dict)
    overflow: bool = False

    def retire(self, *, stopped: bool = False) -> None:
        """停止快照和退订回执可能乱序，只在首次退役时设置保留期和补查额度。"""
        if self.superseded:
            return
        self.superseded = True
        self.expires = time.monotonic() + _RECENT_SECONDS
        if (stopped and self.target == 'subscription' and self.instance and self.request
                and self.conversation and not any(f.payload.get('stage') == 'cleanup'
                                                  for f in self.errors.values())):
            # 首次补查可能早于引擎解绑重试结束，留一次后续请求再查。
            self.cleanup_reads_left = 2

    def matches(self, data: Mapping[str, Any]) -> bool:
        if self.target != data.get('target') or self.execution != data.get('execution_id'):
            return False
        if self.target in ('schedule', 'world') and self.key != data.get('deployment_id'):
            return False
        if self.target == 'subscription' and self.key != data.get('key'):
            return False
        version = data.get('version')
        if version is not None and not _number(version):
            return False
        return (self.version is None or self.version == version) and _identifier(data.get('instance_id'))

    def buffer(self, item: dict[str, Any], pending: list[dict[str, Any]]) -> bool:
        for other in pending:
            if (other["instance_id"], other["seq"]) == (item["instance_id"], item["seq"]):
                other["occurrences"] = max(item["occurrences"], other["occurrences"])
                return True
        if len(pending) >= _MAX_ERRORS:
            self.overflow = True
            return False
        pending.append(item)
        return True

    def locate(self, line: int, column: int | None) -> dict[str, Any]:
        if not self.workspace:
            return {'line': line, **({'column': column} if column else {})}
        location: dict[str, Any] = {'generated_line': line}
        if column:
            location['generated_column'] = column
        mapped = self.source_map.resolve(line, column) if self.source_map else None
        if mapped:
            location.update(mapped)
            location['file'] = _safe(mapped['file'])
        else:
            location['mapping_reason'] = 'unmapped' if self.source_map else 'no_map'
        return location

    def parse(self, data: Mapping[str, Any]) -> dict[str, Any] | None:
        error = data.get('error')
        if (not self.matches(data) or not isinstance(error, dict)
                or not isinstance(data.get('phase'), str) or data['phase'] not in _PHASES
                or not _number(data.get('seq'), 1) or not _number(data.get('occurrences'), 1)
                or not _number(data.get('tick')) or not isinstance(data.get('faulted_task_stopped'), bool)
                or not _identifier(error.get('name')) or not isinstance(error.get('message'), str)):
            return None
        out = {'origin_request_id': self.request, 'target': self.target,
               'execution_id': self.execution, 'instance_id': data['instance_id'],
               'deployment_id': _safe(self.key) if self.target in ('schedule', 'world') else '',
               'name': _safe(error['name'], 64), 'message': _safe(error['message'])}
        for key in ('seq', 'occurrences', 'tick', 'phase', 'faulted_task_stopped'):
            out[key] = data[key]
        if data.get('stage') == 'cleanup':
            out['stage'] = 'cleanup'
            if _number(data.get('attempts')):
                out['attempts'] = data['attempts']
        for key in ('schedule_key', 'signal', 'key'):
            if key in data:
                if not _identifier(data[key]):
                    return None
                out[key] = _safe(data[key])
        if 'version' in data:
            if not _number(data['version']):
                return None
            out['version'] = data['version']
        frames = error.get('frames', [])
        if not isinstance(frames, list):
            return None
        if frames:
            first = frames[0]
            if (not isinstance(first, dict) or not _number(first.get('line'), 1)
                    or ('column' in first and not _number(first['column'], 1))):
                return None
            out.update(self.locate(first['line'], first.get('column')))
        if len(frames) > 1 or len(error['message']) > 180 or error.get('truncated') or data.get('truncated'):
            out['truncated'] = True
        return out

    def accept(self, data: dict[str, Any]) -> bool:
        """收下一条故障；返回是否新增（同一 ``seq`` 只更新次数）。"""

        seq = data['seq']
        existing = self.errors.get(seq)
        if existing:
            if data['occurrences'] > existing.payload['occurrences']:
                existing.payload['occurrences'] = data['occurrences']
                existing.received()
            return False
        if len(self.errors) >= _MAX_ERRORS:
            self.overflow = True
            return False
        fault = Fault({**data, 'feedback_id': uuid4().hex})
        self.errors[seq] = fault
        fault.received()
        return True


class ScriptRegistry:
    """发布记录、故障归属与一次性认领。只通知本次新增故障的连接和发布者。"""

    def __init__(self) -> None:
        self._worlds: dict[UUID, str] = {}
        self._records: list[Publication] = []
        self.on_fault: Callable[[UUID, str], None] | None = None

    def world(self, connection: UUID) -> str:
        return self._worlds.get(connection, f'connection:{connection}')

    def bind(self, connection: UUID, world: str | None) -> None:
        if world:
            self._worlds[connection] = world

    def disconnect(self, connection: UUID) -> None:
        # 待送达故障跨断线保留（有界过期由 ``_prune`` 负责）：重连回到原会话
        # 后才能核实归属并处理。这里只丢弃连接映射。
        self._worlds.pop(connection, None)

    def _prune(self) -> None:
        now = time.monotonic()
        expired = [r for r in self._records if r.expires <= now]
        if not expired:
            return
        self._records[:] = [r for r in self._records if r.expires > now]
        for record in expired:
            for fault in record.errors.values():
                if fault.available():
                    fault.report(record.request, 'skipped', reason='retention_expired')

    def _reserve(self) -> bool:
        self._prune()
        if len(self._records) < _MAX_RECORDS:
            return True
        victim = next((r for r in self._records if r.superseded), None)
        if victim is None:
            return False
        self._records.remove(victim)
        return True

    def begin(self, connection: UUID, player: str, request: str, target: str, key: str,
              execution: str, *, workspace: bool = False, source_map: SourceMap | None = None,
              conversation: str = '') -> Publication | None:
        self._prune()
        world = self.world(connection)
        if any(r.world == world and r.execution == execution for r in self._records):
            return None
        if not self._reserve():
            return None
        publication = Publication(world, player, request, target, key, execution, workspace,
                                  source_map, conversation=conversation,
                                  diagnosis_used=any(r.diagnosis_used for r in self._records
                                      if (r.world, r.player, r.conversation, r.request) ==
                                      (world, player, conversation, request)))
        self._records.append(publication)
        return publication

    def discard(self, publication: Publication) -> None:
        if publication in self._records:
            self._records.remove(publication)

    def settle(
        self, connection: UUID, record: Publication, result: dict[str, Any] | None, *,
        workspace: bool, pending: bool,
    ) -> str:
        """只接受本次发布的凭据；未决写入保留到定向补查。"""
        if result is None:
            if not pending:
                self.discard(record)
            return ""
        runtime = result.get("runtime")
        if workspace and not (
            result.get("persistent") is True and result.get("restore_on_reload") is True
            and result.get("deployment_id") == record.key and type(result.get("version")) is int
            and result["version"] > 0 and result.get("status") == "ready"
            and isinstance(runtime, dict) and record.matches(runtime)
            and runtime.get("version") == result["version"]
        ):
            return "INVALID_RESPONSE"
        if result.get("business_ok") is False:
            self.discard(record)
        elif not self.confirm(record, runtime, connection=connection):
            if record.target in {"schedule", "temporary"} and "runtime" in result:
                return "UNCORRELATED_RUNTIME"
            self.discard(record)
        return ""

    def stop_from_receipt(
        self, world: str, player: str, target: str, key: str, result: dict[str, Any],
    ) -> None:
        """旧请求的迟到回执只能核销明确停止的那次执行。"""
        execution = result.get("stopped_execution_id")
        if not isinstance(execution, str) or not execution:
            return
        if target == "subscription":
            if (result.get("removed") is not True or result.get("owner") != f"player:{player}"
                    or result.get("key") != key):
                return
        elif (result.get("deployment_id") != key or result.get("target", "world") != target
              or result.get("removed") is False):
            return
        self.stop(world, player, target, key, execution=execution)

    def reconcile(
        self, connection: UUID, record: Publication, result: dict[str, Any], *,
        defer_terminal: bool,
    ) -> None:
        """活跃实例须唯一；已退订实例只从本实例终态取回解绑故障。"""
        instances = result.get("instances")
        if (not isinstance(instances, list) or record.world != self.world(connection)
                or record not in self._records):
            return
        matching = [row for row in instances if isinstance(row, dict) and record.matches(row)]
        errors = result.get("errors")
        live = [row for row in matching
                if row.get("state") in ("registered", "waiting_event", "running", "failed")]
        if record.superseded:
            if record.target != "subscription" or not any(
                row["instance_id"] == record.instance and row.get("state") == "stopped"
                for row in matching
            ):
                return
        elif len(live) == 1:
            self.confirm(record, live[0], connection=connection)
        elif not live:
            if isinstance(errors, list) and self.confirm_restore_failure(
                    connection, record, matching, errors):
                return
            for row in matching:
                if (row.get("instance_id") == record.instance
                        and row.get("state") in ("replaced", "stopped", "completed")):
                    if defer_terminal:
                        return
                    self.confirm(record, row, connection=connection)
                    break  # 终态快照也可能带有该实例的解绑失败。
        if isinstance(errors, list):
            for error in errors:
                if isinstance(error, dict) and record.matches(error):
                    self.receive(connection, error)

    def reconcile_signals(
        self, connection: UUID, original: Publication, pending: list[dict[str, Any]],
    ) -> Publication | None:
        """接收已确认的故障；仅当另一个新实例仍待核验时请求尾查。"""
        current = next((r for r in self.records_for(connection, original.player, original.conversation)
                        if r.execution == original.execution and r.version == original.version), None)
        if current is None or current.restore_failed:
            return None
        for item in pending:
            if current.instance == item["instance_id"]:
                self.accept_verified(connection, current, item)
        if any(item["instance_id"] != current.instance and item["instance_id"] not in current.retired
               for item in pending[1:]):
            return current
        return None

    def stop(self, world: str, player: str, target: str, key: str, *,
             execution: str | None = None, except_record: Publication | None = None) -> None:
        for r in self._records:
            if r is except_record:
                break  # a late receipt must not retire a newer in-flight candidate
            if (r.world == world and r.target == target and r.key == key
                    and (execution is None or r.execution == execution)
                    and (target == 'world' or r.player == player)):
                r.retire(stopped=execution is not None)

    def confirm(self, r: Publication, runtime: object, *, connection: UUID | None = None,
                restore_failed: bool = False) -> bool:
        if r not in self._records or r.superseded or not isinstance(runtime, dict) or not r.matches(runtime):
            return False
        instance = runtime['instance_id']
        terminal = runtime.get('state') in ('stopped', 'replaced', 'completed') and not restore_failed
        if r.instance:
            if r.instance == instance:
                if terminal:
                    r.retire(stopped=runtime.get('state') == 'stopped')
                return True
            # 只有持久部署可从定向、已鉴权的查询中恢复为新实例。
            if (r.target != 'world' or r.superseded or instance in r.retired
                    or any(old.execution == r.execution and old.world == r.world
                           and old.instance == instance for old in self._records)):
                return False
            # 在原位置换代，避免把恢复误当作晚于其他 pending 的新发布。
            if terminal:
                return False
            r.retire()
            index = self._records.index(r)
            newer = replace(r, superseded=False, errors={}, buffered=[], overflow=False,
                            retired=r.retired | {r.instance})
            self._records.insert(index, newer)
            if len(self._records) > _MAX_RECORDS:
                self._records.remove(next(item for item in self._records if item.superseded))
            r = newer
        r.instance = instance
        r.version = runtime.get('version')
        r.restore_failed = restore_failed
        if terminal:
            r.retire(stopped=runtime.get('state') == 'stopped')
        elif r.target != 'temporary':
            self.stop(r.world, r.player, r.target, r.key, except_record=r)
            if r.target != 'subscription' or not r.request:
                r.expires = float('inf')
        added = False
        for item in r.buffered:
            if (not r.superseded and item['instance_id'] == instance and item.get('version') == r.version
                    and r.accept(item)):
                added = True
        r.buffered.clear()
        if added and connection is not None and self.world(connection) == r.world:
            self._notify(connection, r)
        return True

    def confirm_restore_failure(self, connection: UUID, record: Publication,
                                rows: list[dict[str, Any]], errors: list[Any]) -> bool:
        # Only a directed registry snapshot can attest a stopped recovery instance.
        phases = {"ENTRY_FAILED": "run", "ENTRY_TIMEOUT": "timeout"}
        failed = [r for r in rows if r.get("state") == "stopped"
                  and isinstance(r.get("restore_failure"), str) and r["restore_failure"] in phases]
        if record.target != "world" or len(failed) != 1 or not record.version:
            return False
        row = failed[0]
        if record.instance == row["instance_id"] and not record.restore_failed:
            return False
        items = [item for error in errors if isinstance(error, dict)
                 and error.get("instance_id") == row["instance_id"]
                 and error.get("phase") == phases[row["restore_failure"]]
                 and error.get("faulted_task_stopped") is True and (item := record.parse(error))]
        if not items or not self.confirm(record, row, connection=connection, restore_failed=True):
            return False
        current = next(r for r in self.records_for(connection, record.player, record.conversation)
                       if r.execution == record.execution and r.instance == row["instance_id"])
        for item in items:
            self.accept_verified(connection, current, item)
        return True

    def unverified_instance(self, connection: UUID, data: Mapping[str, Any]) -> Publication | None:
        """Only a trusted registry read, never a fault packet, may replace a known instance."""
        self._prune()
        return next((r for r in self._records if r.world == self.world(connection) and not r.superseded
                     and r.target == 'world' and r.instance and r.instance != data.get('instance_id')
                     and r.parse(data) is not None and data['instance_id'] not in r.retired), None)

    def receive(self, connection: UUID, data: Mapping[str, Any]) -> bool:
        self._prune()
        world = self.world(connection)
        for r in list(self._records):
            if r.world != world:
                continue
            if r.superseded and (
                data.get('stage') != 'cleanup' or not r.instance or not r.conversation
                or not r.request or connection not in self._worlds
            ):
                continue
            item = r.parse(data)
            if item is None:
                continue
            if r.instance and data.get('instance_id') != r.instance:
                continue
            if r.restore_failed:
                return False
            if r.superseded:
                # 引擎解绑可能在退订回执之后才失败。仅留给原会话，不唤醒主动诊断。
                r.cleanup_reads_left = 0
                r.accept(item)
            elif r.instance:
                self.accept_verified(connection, r, item)
            else:
                r.buffer(item, r.buffered)
            return True
        return False

    def accept_verified(self, connection: UUID, record: Publication, item: dict[str, Any]) -> None:
        if record.accept(item):
            self._notify(connection, record)

    def _notify(self, connection: UUID, record: Publication) -> None:
        if record.conversation and record.request and self.on_fault is not None:
            self.on_fault(connection, record.player)

    def owned(self, connection: UUID, player: str) -> list[Publication]:
        self._prune()
        return [r for r in self._records if r.world == self.world(connection) and r.player == player]

    def pending(self, connection: UUID, player: str) -> list[Fault]:
        return [f for r in self.owned(connection, player) if not r.superseded
                for f in r.errors.values() if not f.delivered]

    def records_for(self, connection: UUID, player: str, conversation: str) -> list[Publication]:
        self._prune()
        return [r for r in self._records
                if r.world == self.world(connection) and r.player == player
                and not r.superseded
                and conversation and r.conversation == conversation]

    def take_cleanup_reads(
        self, connection: UUID, player: str, conversation: str, *, limit: int,
    ) -> list[Publication]:
        """仅在原会话恢复或自然轮次开始时领取一批退订补查。"""
        batch = []
        for record in self.owned(connection, player):
            if record.conversation == conversation and record.cleanup_reads_left:
                record.cleanup_reads_left -= 1
                batch.append(record)
                if len(batch) == limit:
                    break
        return batch

    def pending_for(
        self, connection: UUID, player: str, conversation: str, origin_request: str = ''
    ) -> list[Fault]:
        return [f for r in self.owned(connection, player)
                if conversation and r.conversation == conversation
                and (not origin_request or r.request == origin_request)
                for f in r.errors.values()
                if not r.superseded or (not origin_request and f.payload.get('stage') == 'cleanup')]

    def claimable(
        self, connection: UUID, player: str, conversation: str, origin_request: str = ''
    ) -> list[Fault]:
        """本会话仍可被消费的故障，按到达顺序（发布顺序 + ``seq``）排列。

        ``origin_request`` 只取某个原发布请求的故障：主动诊断合并同一批错误。
        """

        return [f for f in self.pending_for(connection, player, conversation, origin_request)
                if f.available()]

    def diagnosis_due(self, connection: UUID, player: str, conversation: str) -> bool:
        return any(not r.diagnosis_used and any(f.available() for f in r.errors.values())
                   for r in self.records_for(connection, player, conversation))

    def has_pending(self, connection: UUID, player: str, conversation: str) -> bool:
        return bool(self.claimable(connection, player, conversation))

    def release(self, faults: list[Fault], request: str, reason: str) -> None:
        for fault in faults:
            fault.release(request, reason)

    def deliver(self, faults: list[Fault], request: str) -> None:
        for fault in faults:
            if fault.delivered or fault.claimed != request:
                continue
            fault.delivered = True
            fault.report(request, 'delivered')
            fault.claimed = ''

    def take_diagnosis(self, connection: UUID, player: str, conversation: str) -> Publication | None:
        """占用一次主动诊断额度；每个原发布请求最多一次。"""

        for record in self.records_for(connection, player, conversation):
            if record.diagnosis_used:
                continue
            if any(f.available() for f in record.errors.values()):
                for sibling in self._records:
                    if ((sibling.world, sibling.player, sibling.conversation, sibling.request)
                            == (record.world, record.player, record.conversation, record.request)):
                        sibling.diagnosis_used = True
                return record
        return None


@dataclass(slots=True)
class ScriptInbox:
    """一轮请求的故障注入入口；预算按实际渲染含标签的文本计算。"""

    registry: ScriptRegistry
    connection: UUID
    player: str
    request: str
    budget: int
    conversation: str = ''
    #: 只处理某个原发布请求的故障；空串表示本会话全部。
    origin_request: str = ''
    allowed: Callable[[], bool] | None = None
    selected: list[Fault] = field(default_factory=list)
    content: str = ""

    def require(self, check: Callable[[], bool]) -> None:
        """保留网关对发布账本、认证和连接的原始约束。"""
        original = self.allowed
        self.allowed = lambda: check() and (original is None or original())

    def more_diagnoses(self) -> bool:
        return self.registry.diagnosis_due(self.connection, self.player, self.conversation)

    def still_owned(self) -> bool:
        if self.allowed and not self.allowed():
            return False
        current = self.registry.pending_for(
            self.connection, self.player, self.conversation, self.origin_request,
        )
        return all(any(fault is item for item in current) for fault in self.selected)

    def select(self, *, available: int | None = None) -> str:
        """认领并排版本请求可容纳的故障；放不下时保留待处理并记原因。"""

        if not self.still_owned():
            self.release("ownership_changed")
            return ""
        if self.selected:
            # 同一请求的后续模型请求只补新到故障；已认领的不再重复注入。
            return self.content
        self.selected.clear()
        lines: list[str] = []
        for fault in self.registry.claimable(
                self.connection, self.player, self.conversation, self.origin_request):
            line = _fit(fault, lines, self.budget if available is None else min(self.budget, available))
            if line is None:
                fault.report(self.request, 'skipped', reason='budget')
                continue
            if not fault.claim(self.request):
                continue
            self.selected.append(fault)
            lines.append(line)
        self.content = '\n'.join(lines)
        return self.content

    def delivered(self, content: str) -> None:
        if not self.selected or content != self.content:
            return
        if not self.still_owned():
            self.release("ownership_changed")
            return
        self.registry.deliver(self.selected, self.request)
        self.selected.clear()

    def release(self, reason: str) -> None:
        """请求未送达（取消/失败/超时）时退回认领，不自动重试。"""

        self.registry.release(self.selected, self.request, reason)
        self.selected.clear()


def _fit(fault: Fault, lines: list[str], budget: int) -> str | None:
    """在预算内为本故障选一条最小可读的诊断文本；放不下返回 ``None``。

    先尝试完整摘要；不行再保留错误类型、实例、位置与停止标志，从长到短截短
    正文。预算始终按实际渲染文本（含标签与说明）计算。
    """

    from services.agent.reminders import render_fault_tokens

    if budget <= 0:
        return None
    full = fault.summary()
    if render_fault_tokens('\n'.join([*lines, full])) <= budget:
        return full
    message = str(fault.payload.get('message') or '')
    low, high = 0, min(len(message), 180)
    best: str | None = None
    while low <= high:
        middle = (low + high) // 2
        suffix = '…' if middle < len(message) else ''
        candidate = fault.minimal(f'{message[:middle]}{suffix}')
        if render_fault_tokens('\n'.join([*lines, candidate])) <= budget:
            best = candidate
            low = middle + 1
        else:
            high = middle - 1
    return best


__all__ = ["Fault", "Publication", "ScriptInbox", "ScriptRegistry"]
