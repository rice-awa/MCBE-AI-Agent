"""逐次读取 chat span；比较相邻请求，绝不从执行回执重建模型输入。"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from typing import Any

from tools.audit.context_semantics import Projection, TurnEvidence, project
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


def instruction_meta(attrs: Row) -> list[Row | None] | None:
    rows = parse_json(attrs.get("gen_ai.system_instructions"))
    meta = parse_json(attrs.get("pydantic_ai.instructions"))
    if (not isinstance(rows, list) or not isinstance(meta, list) or len(rows) != len(meta)
            or _truncated(rows) or _truncated(meta) or any(
                not isinstance(row, dict) or row.get("type") != "text" or
                not isinstance(row.get("content"), str) for row in rows
            )):
        return None
    result: list[Row | None] = []
    for item in meta:
        clean: Row = {}
        if isinstance(item, dict):
            source = item.get("source")
            if isinstance(source, dict) and isinstance(source.get("kind"), str):
                identity = {"kind": source["kind"]}
                if isinstance(source.get("id"), str) and "://" not in source["id"]:
                    identity["id"] = source["id"]
                clean["source"] = identity
            elif "source" in item and source is None:
                clean["source"] = None
            if "name" in item and (item["name"] is None or isinstance(item["name"], str)):
                clean["name"] = item["name"]
            if isinstance(item.get("dynamic"), bool):
                clean["dynamic"] = item["dynamic"]
        result.append(clean or None)
    # run_agent 的唯一匿名运行级指令是 skill_catalog，框架将其记为非动态。
    # 只认本 Agent 的完整身份记录，不根据内容或「第 2 段」猜测。保留原始 name。
    if attrs.get("gen_ai.agent.name") == "mcbe-ai-agent":
        anonymous = [item for item in result if item and item.get("source", {}) is None]
        if len(anonymous) == 1 and anonymous[0] == {"source": None, "name": None, "dynamic": False}:
            anonymous[0]["label"] = "技能目录"
    return result


def instruction_injections(attrs: Row) -> list[tuple[Row, str]] | None:
    """仅投影有来源的额外指令。缺少观测与明确的空列表不同。"""
    meta = instruction_meta(attrs)
    if meta is None:
        return None
    rows = parse_json(attrs["gen_ai.system_instructions"])
    items = []
    for index, (row, identity) in enumerate(zip(rows, meta, strict=True)):
        text = row["content"]
        if not identity or row.get("visible") is False or not text.strip():
            continue
        source = identity.get("source") or {}
        kind = source.get("kind")
        name = identity.get("name") or identity.get("label")
        if kind == "capability" and source.get("id") == "announce_working_directory":
            name = name or "工作目录"
        elif not (identity.get("dynamic") or kind == "capability"
                  or (identity.get("source", {}) is None and name)):
            continue
        items.append(({
            "instruction_index": index,
            "label": name or f"系统指令 {index + 1}",
            "source": source.get("id") or kind or "运行时指令",
            "nature": "指令",
        }, text))
    return items


def _read_array(attrs: Row, key: str) -> tuple[list[Any], str | None]:
    raw = attrs.get(key)
    rows = parse_json(raw)
    if (attrs.get("__truncated__") or _truncated(rows)
            or isinstance(raw, str) and raw.endswith("…[truncated]")):
        return [], "已截断"
    if not isinstance(rows, list):
        return [], "未记录" if key not in attrs else "记录不完整"
    if key.endswith(".messages") and any(
        not isinstance(m, dict) or not isinstance(m.get("parts"), list)
        or any(not isinstance(p, dict) for p in m["parts"]) for m in rows
    ):
        return [], "记录不完整"
    return rows, None


def _flatten(rows: list[Row], projection: Projection | None = None) -> list[Row]:
    labels = {
        (item["message"], j): item for item in projection.injections
        for j in range(item["part"], int(item.get("end_part") or item["part"]) + 1)
    } if projection else {}
    semantics = {(r["message"], r["part"]): r["semantic"] for r in projection.semantics} if projection else {}
    parts = []
    for i, message in enumerate(rows):
        for j, part in enumerate(message["parts"]):
            if part.get("visible") is False:
                continue
            row = {"role": message.get("role"), "message": i, "part": j, "value": part}
            if (i, j) in labels:
                row["injection"] = labels[i, j]
            if (i, j) in semantics:
                row["semantic"] = semantics[i, j]
            parts.append(row)
    return parts


def input_projection(span: Row, evidence: TurnEvidence) -> Projection:
    rows, _ = _read_array(span.get("attributes") or {}, _FIELDS["messages"])
    return project(span, rows, evidence)


def _read(span: Row, evidence: TurnEvidence) -> tuple[Row, dict[str, str], int | None]:
    attrs = span.get("attributes") or {}
    values: Row = {}
    unavailable: dict[str, str] = {}
    turn_start = None
    for field, key in _FIELDS.items():
        rows, reason = _read_array(attrs, key)
        if reason:
            unavailable[field] = reason
        elif field == "messages":
            projection = project(span, rows, evidence)
            turn_start = projection.turn_start
            values[field] = _flatten(rows, projection)
        else:
            values[field] = [{"value": row} for row in rows]
            if field == "instructions" and (meta := instruction_meta(attrs)):
                for row, identity in zip(values[field], meta, strict=True):
                    if identity:
                        row["instruction"] = identity
    return values, unavailable, turn_start


def _identity(row: Row) -> tuple[Any, ...]:
    value = row["value"]
    if not isinstance(value, dict):
        return (row.get("role"),)
    # 不把同在 user 通道的提醒移除与玩家补充配成一次替换。
    source = (row.get("injection") or {}).get("label") or row.get("semantic")
    return row.get("role"), value.get("type"), value.get("id"), value.get("name"), source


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


def model_context(
    chats: list[Row], span_id: str, evidence: TurnEvidence | None = None,
) -> Row | None:
    evidence = evidence or TurnEvidence()
    for index, span in enumerate(chats):
        if span.get("span_id") != span_id:
            continue
        values, missing, turn_start = _read(span, evidence)
        response: Row = {"span_id": span_id, "values": values, "missing": missing}
        if turn_start is not None:
            response["turn_start"] = turn_start
        output, reason = _read_array(span.get("attributes") or {}, "gen_ai.output.messages")
        parts = _flatten(output)
        if reason or not parts:
            missing["output"] = reason or "未记录"
        else:
            response["output"] = parts
        if index:
            previous = chats[index - 1]
            old, unavailable, _ = _read(previous, evidence)
            response.update(
                previous=previous.get("span_id"),
                previous_missing=unavailable,
                changes={
                    key: _changes(old[key], rows) for key, rows in values.items() if key in old
                },
            )
        return response
    return None
