"""执行产物随发布记录保存。仅保存 esbuild 的相对路径与映射，不保留源码。"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeGuard

from services.agent.dynamic_js.guards import GuardRules, GuardViolation, check_code

_DIGITS = {c: i for i, c in enumerate('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/')}


def artifact_version(code: str) -> str:
    """标识实际下发的工作区编译产物。"""
    return hashlib.blake2s(code.encode("utf-8")).hexdigest()


def _vlq(segment: str) -> list[int]:
    values = []
    value = shift = 0
    for char in segment:
        digit = _DIGITS[char]
        value |= (digit & 31) << shift
        if digit & 32:
            shift += 5
        else:
            values.append(-(value >> 1) if value & 1 else value >> 1)
            value = shift = 0
    return values


@dataclass(frozen=True, slots=True)
class SourceMap:
    # 一行包含若干 (生成列, 文件, 源行, 源列)，位置均从 1 开始。
    rows: tuple[tuple[tuple[int, str, int, int], ...], ...]

    @classmethod
    def read(cls, path: Path, sources: set[str]) -> SourceMap:
        raw = json.loads(path.read_bytes())
        names = [s if s in sources else '' for s in raw['sources']]
        rows = []
        index = line = column = 0
        for row in raw['mappings'].split(';'):
            points = []
            generated = 0
            for segment in filter(None, row.split(',')):
                delta = _vlq(segment)
                generated += delta[0]
                if len(delta) == 1:
                    points.append((generated + 1, '', 0, 0))
                    continue
                index += delta[1]
                line += delta[2]
                column += delta[3]
                points.append((generated + 1, names[index], line + 1, column + 1))
            rows.append(tuple(points))
        return cls(tuple(rows))

    def resolve(self, line: int, column: int | None = None) -> dict[str, Any] | None:
        if not 1 <= line <= len(self.rows):
            return None
        row = self.rows[line - 1]
        if column is None:
            candidates = {(name, original) for _, name, original, _ in row}
            if len(candidates) == 1:
                name, original = candidates.pop()
                if name:
                    return {'file': name, 'line': original}
        else:
            for generated, name, original, col in reversed(row):
                if generated <= column:
                    return {'file': name, 'line': original, 'column': col} if name else None
        return None


@dataclass(frozen=True, slots=True)
class _Admission:
    text: str
    rules: GuardRules
    report: dict[str, Any]
    snapshot: dict[str, Any]


class WorkspaceCode(str):
    """Gateway 在发送前取出地图；序列化到游戏的值仍是普通 JS。"""

    source_map: SourceMap
    preflight: dict[str, Any]
    _admission: _Admission | None = None

    def __new__(cls, code: str, source_map: SourceMap, preflight: dict[str, Any]) -> WorkspaceCode:
        result = super().__new__(cls, code)
        result.source_map = source_map
        result.preflight = preflight
        return result

    def _admit(self, rules: GuardRules) -> GuardViolation | None:
        """只在编译器核对打包输入后调用，凭据与最终发送的文本、规则和报告绑定。"""
        code = str(self)
        violation = check_code(code, rules)
        if violation is None and self.preflight.get("typecheck_status") in ("passed", "unavailable"):
            self._admission = _Admission(code, rules, self.preflight, deepcopy(self.preflight))
        return violation

    @staticmethod
    def checked(code: str, rules: GuardRules | None = None) -> TypeGuard[WorkspaceCode]:
        """编译产物绑定同一份报告；复用 Guards 时还须核对当前规则。"""
        if type(code) is not WorkspaceCode or not isinstance(code._admission, _Admission):
            return False
        proof = code._admission
        return (
            code == proof.text
            and code.preflight is proof.report
            and code.preflight == proof.snapshot
            and (rules is None or rules == proof.rules)
        )
