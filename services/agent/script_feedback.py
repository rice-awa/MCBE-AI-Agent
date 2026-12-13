"""Host 发布账本。只用已发送的关联 ID、可信世界和回执确定故障归属。"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from config.observability import record_step_event
from config.redaction import redact_exception
from services.agent.context import estimate_text_tokens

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
    text = re.sub(r'(?i)(?:#登录|密码|access[_-]?token)\s*[:= ]\s*\S+', '[REDACTED]', text)
    return (redact_exception('!'+text, max_length=limit+1) or '')[1:].replace('<', '＜').replace('>', '＞')


@dataclass(slots=True)
class Fault:
    payload: dict[str, Any]
    delivered: bool = False

    def received(self) -> None:
        record_step_event(self.payload['origin_request_id'], 'script.runtime_error',
                          {**self.payload, 'status': 'received'})

    def report(self, request_id: str, status: str) -> None:
        record_step_event(request_id, 'step.script_feedback', {**self.payload, 'status': status})

    def summary(self) -> str:
        data = {k: v for k, v in self.payload.items() if k not in (
            'feedback_id', 'origin_request_id', 'seq', 'generated_column', 'generated_line'
        )}
        if 'mapping_reason' in data:
            for key in ('generated_line', 'generated_column'):
                if key in self.payload:
                    data[key] = self.payload[key]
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
    version: int | None = None
    expires: float = field(default_factory=lambda: time.monotonic() + _RECENT_SECONDS)
    superseded: bool = False
    buffered: list[dict[str, Any]] = field(default_factory=list)
    errors: dict[int, Fault] = field(default_factory=dict)
    overflow: bool = False

    def matches(self, data: Mapping[str, Any]) -> bool:
        if self.target != data.get('target') or self.execution != data.get('execution_id'):
            return False
        if self.target in ('schedule', 'world') and self.key != data.get('deployment_id'):
            return False
        if self.target == 'subscription' and self.key != data.get('key'):
            return False
        return (self.version is None or self.version == data.get('version')) and _identifier(data.get('instance_id'))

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

    def accept(self, data: dict[str, Any]) -> None:
        seq = data['seq']
        existing = self.errors.get(seq)
        if existing:
            if data['occurrences'] > existing.payload['occurrences']:
                existing.payload['occurrences'] = data['occurrences']
                existing.received()
            return
        if len(self.errors) >= _MAX_ERRORS:
            self.overflow = True
            return
        fault = Fault({**data, 'feedback_id': uuid4().hex})
        self.errors[seq] = fault
        fault.received()


class ScriptRegistry:
    def __init__(self) -> None:
        self._worlds: dict[UUID, str] = {}
        self._records: list[Publication] = []

    def world(self, connection: UUID) -> str:
        return self._worlds.get(connection, f'connection:{connection}')

    def bind(self, connection: UUID, world: str | None) -> None:
        if world:
            self._worlds[connection] = world

    def disconnect(self, connection: UUID) -> None:
        self._worlds.pop(connection, None)
        self._records[:] = [r for r in self._records if r.world != self.world(connection)]

    def _prune(self) -> None:
        now = time.monotonic()
        self._records[:] = [r for r in self._records if r.expires > now]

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
              execution: str, *, workspace: bool = False, source_map: SourceMap | None = None) -> Publication | None:
        self._prune()
        world = self.world(connection)
        if any(r.world == world and r.execution == execution for r in self._records):
            return None
        if not self._reserve():
            return None
        publication = Publication(world, player, request, target, key, execution, workspace, source_map)
        self._records.append(publication)
        return publication

    def discard(self, publication: Publication) -> None:
        if publication in self._records:
            self._records.remove(publication)

    def stop(self, world: str, player: str, target: str, key: str, *, except_record: Publication | None = None) -> None:
        for r in self._records:
            if r is except_record:
                continue
            if (r.world == world and r.target == target and r.key == key
                    and (target == 'world' or r.player == player) and not r.superseded):
                r.superseded = True
                r.expires = time.monotonic() + _RECENT_SECONDS

    def confirm(self, r: Publication, runtime: object) -> bool:
        if r not in self._records or not isinstance(runtime, dict) or not r.matches(runtime):
            return False
        instance = runtime['instance_id']
        if r.instance:
            if r.instance == instance:
                return True
            # 只有持久部署可从定向、已鉴权的查询中恢复为新实例。
            if r.target != 'world' or r.superseded or any(
                old.execution == r.execution and old.world == r.world and old.instance == instance
                for old in self._records
            ):
                return False
            # 在原位置换代，避免把恢复误当作晚于其他 pending 的新发布。
            if runtime.get('state') in ('stopped', 'replaced', 'completed'):
                return False
            r.superseded = True
            r.expires = time.monotonic() + _RECENT_SECONDS
            index = self._records.index(r)
            newer = replace(r, superseded=False, errors={}, buffered=[], overflow=False)
            self._records.insert(index, newer)
            if len(self._records) > _MAX_RECORDS:
                self._records.remove(next(item for item in self._records if item.superseded))
            r = newer
        r.instance = instance
        r.version = runtime.get('version')
        if r.superseded or runtime.get('state') in ('stopped', 'replaced', 'completed'):
            r.superseded = True
        elif r.target != 'temporary':
            self.stop(r.world, r.player, r.target, r.key, except_record=r)
            if r.target != 'subscription' or not r.request:
                r.expires = float('inf')
        for item in r.buffered:
            if item['instance_id'] == instance and item.get('version') == r.version:
                r.accept(item)
        r.buffered.clear()
        return True

    def receive(self, connection: UUID, data: Mapping[str, Any]) -> bool:
        self._prune()
        world = self.world(connection)
        for r in self._records:
            if r.world != world or (r.instance and data.get('instance_id') != r.instance):
                continue
            item = r.parse(data)
            if item is None:
                continue
            if r.instance:
                r.accept(item)
            elif len(r.buffered) < _MAX_ERRORS:
                r.buffered.append(item)
            else:
                r.overflow = True
            return True
        return False

    def owned(self, connection: UUID, player: str) -> list[Publication]:
        self._prune()
        return [r for r in self._records if r.world == self.world(connection) and r.player == player]

    def pending(self, connection: UUID, player: str) -> list[Fault]:
        return [f for r in self.owned(connection, player) if not r.superseded
                for f in r.errors.values() if not f.delivered]


@dataclass(slots=True)
class ScriptInbox:
    registry: ScriptRegistry
    connection: UUID
    player: str
    request: str
    budget: int
    selected: list[Fault] = field(default_factory=list)
    content: str = ""

    def select(self, reserved: str = '') -> str:
        self.selected.clear()
        lines: list[str] = []
        for fault in self.registry.pending(self.connection, self.player):
            line = fault.summary()
            if estimate_text_tokens(reserved + '\n'.join([*lines, line])) > self.budget:
                continue
            self.selected.append(fault)
            lines.append(line)
            fault.report(self.request, 'selected')
        self.content = '\n'.join(lines)
        return self.content

    def delivered(self, content: str) -> None:
        if not self.selected or content != self.content:
            return
        for fault in self.selected:
            fault.delivered = True
            fault.report(self.request, 'delivered')
        self.selected.clear()
