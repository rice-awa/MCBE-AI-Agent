"""逐次读取 chat span；比较相邻请求，绝不从执行回执重建模型输入。"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from typing import Any

from tools.audit.store import parse_json

Row = dict[str, Any]
_FIELDS = {
    "instructions": "gen_ai.system_instructions",
    "tools": "gen_ai.tool.definitions",
    "messages": "gen_ai.input.messages",
}


def _parts(messages: Any) -> list[Row]:
    if not isinstance(messages, list):
        return []
    return [
        part
        for message in messages
        if isinstance(message, dict)
        for part in message.get("parts") or []
        if isinstance(part, dict) and part.get("visible") is not False
    ]


def observed_returns(chats: list[Row]) -> tuple[dict[str, list[Row]], set[str]]:
    """仅匹配本轮模型发起的唯一调用；历史复用 ID、并行重复 ID 都不推断。"""
    issued: Counter[str] = Counter()
    seen: set[str] = set()
    ambiguous: set[str] = set()
    observations: dict[str, list[Row]] = defaultdict(list)
    for span in chats:
        attrs = span.get("attributes") or {}
        inputs = _parts(parse_json(attrs.get("gen_ai.input.messages")))
        calls = Counter(
            p["id"] for p in inputs if isinstance(p.get("id"), str) and p.get("type") == "tool_call"
        )
        returns = Counter(
            p["id"]
            for p in inputs
            if isinstance(p.get("id"), str) and p.get("type") == "tool_call_response"
        )
        seen.update(calls)
        seen.update(returns)
        for part in inputs:
            key = part.get("id")
            if not isinstance(key, str) or part.get("type") != "tool_call_response" or "result" not in part:
                continue
            if returns[key] > 1 or calls[key] > 1:
                ambiguous.add(key)
            if issued[key] == 1 and calls[key] == 1:
                observations[key].append({"span_id": span.get("span_id"), "result": part["result"]})
        for part in _parts(parse_json(attrs.get("gen_ai.output.messages"))):
            key = part.get("id")
            if isinstance(key, str) and key and part.get("type") == "tool_call":
                issued[key] += 1
                if issued[key] > 1 or key in seen:
                    ambiguous.add(key)
    return observations, ambiguous


def _truncated(value: Any) -> bool:
    if isinstance(value, dict):
        return value.get("__truncated__") is True or any(map(_truncated, value.values()))
    return isinstance(value, list) and any(map(_truncated, value))


def _read(span: Row) -> tuple[dict[str, list[Any]], dict[str, str]]:
    attrs = span.get("attributes") or {}
    values: dict[str, list[Any]] = {}
    unavailable: dict[str, str] = {}
    for field, key in _FIELDS.items():
        rows = parse_json(attrs.get(key))
        if attrs.get("__truncated__") or _truncated(rows):
            unavailable[field] = "已截断"
        elif not isinstance(rows, list):
            unavailable[field] = "未记录" if key not in attrs else "记录不完整"
        elif field == "messages":
            values[field] = [
                {"role": message.get("role"), "message": i, "part": j, "value": part}
                for i, message in enumerate(rows)
                if isinstance(message, dict)
                for j, part in enumerate(message.get("parts") or [])
                if isinstance(part, dict) and part.get("visible") is not False
            ]
        else:
            values[field] = [{"value": row} for row in rows]
    return values, unavailable


def _identity(row: Row) -> tuple[Any, ...]:
    value = row["value"]
    if not isinstance(value, dict):
        return (row.get("role"),)
    return row.get("role"), value.get("type"), value.get("id"), value.get("name")


def _changes(old: list[Row], new: list[Row]) -> list[Row]:
    # 用完整内容定位不变的锚点，再按角色、类型与调用 ID 对齐变化区段。
    def signatures(rows: list[Row]) -> list[str]:
        return [json.dumps([r.get("role"), r["value"]], sort_keys=True) for r in rows]

    changes: list[Row] = []
    matcher = SequenceMatcher(None, signatures(old), signatures(new), autojunk=False)
    for op, i, j, k, end in matcher.get_opcodes():
        if op == "equal":
            continue
        left, right = old[i:j], new[k:end]
        pairs = SequenceMatcher(
            None, list(map(_identity, left)), list(map(_identity, right)), autojunk=False
        )
        for kind, a, b, c, d in pairs.get_opcodes():
            if kind == "equal":
                changes.extend(
                    {"op": "replace", "old": x, "new": y}
                    for x, y in zip(left[a:b], right[c:d], strict=True)
                )
            else:
                changes.extend({"op": "delete", "old": x} for x in left[a:b])
                changes.extend({"op": "add", "new": y} for y in right[c:d])
    return changes


def model_context(chats: list[Row], span_id: str) -> Row | None:
    for index, span in enumerate(chats):
        if span.get("span_id") != span_id:
            continue
        values, missing = _read(span)
        response: Row = {"span_id": span_id, "values": values, "missing": missing}
        if index:
            previous = chats[index - 1]
            old, unavailable = _read(previous)
            response.update(
                previous=previous.get("span_id"),
                previous_missing=unavailable,
                changes={
                    key: _changes(old[key], rows) for key, rows in values.items() if key in old
                },
            )
        return response
    return None
