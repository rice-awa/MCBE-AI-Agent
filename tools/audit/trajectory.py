"""轨迹拼装：把一次请求的 ``request`` 行 + spans + messages 拼成有序步骤。

纯函数，不碰数据库、不导入 OTel / store，调用方（``tools/audit/server.py``）负责
取数。字段名与 ``tools/audit/web/src/types.ts`` 的 ``TrajectoryStep`` 一一对应。

拼装规则（顺序敏感，见 ``design.md`` §3）：

1. 从根 span attributes 读 ``pydantic_ai.new_message_index``；缺失时把 ``messages``
   全部视为本轮（``has_new_message_index = False``）。
2. 按原始片段位置区分玩家输入与上下文注入。玩家首句和补充各自生成 ``user`` 行，
   每次 chat 中可见且来源明确的新增注入生成 ``remind`` 行，历史重放只保留输入标注。
   ``thinking`` → ``think`` 行（有 ``step.think_*`` 事件时用真实块时钟），``tool_call`` →
   ``tool`` 行，``tool_call_response`` 按调用 ID 并入对应工具行。每次模型响应的
   assistant ``text`` 拼成一条 ``answer`` 行。
3. ``chat`` span → ``model`` 行；``execute_tool`` span → ``tool`` 行；
   ``opentelemetry.instrumentation.httpx`` 子 span → ``sub`` 行。``sub`` 的父行按三级
   顺序判定：最近的 ``execute_tool`` / ``chat`` 祖先；MCP 请求匹配唯一的工具窗口；
   会话初始化按 host 汇总。其余请求保留独立 HTTP 明细，父 span 到达后再归属。
4. 关联键：message part 的 ``tool_call.id`` ↔ ``execute_tool`` span 的
   ``gen_ai.tool.call.id``。有 span 用 span 的 ``start_ns`` / ``end_ns``；没有 span
   的 part 用请求 ``started_at`` 兜底，``t1 = t0``（请求仍在运行时 ``t1`` 为 ``None``）。
5. ``error`` 行：请求终态 ``status == "error"`` 时追加一条。
6. ``compact`` 行：``events`` 里的 ``step.compaction_started`` /
   ``step.compaction_finished`` / ``step.compaction_failed`` 配对成压缩周期，每个周期
   一条（没有压缩事件时完全不产生）。
7. ``script`` 行：异步脚本故障和模型提醒单独计时，不改变聊天或工具终态。
8. 排序：``t0`` 升序，同 ``t0`` 按 kind 优先级
   ``user < remind < think < model < tool < sub < answer < error < compact < script``，再按产生顺序稳定排序。

步骤 id 方案（前端按 id 合并 SSE 增量，必须稳定可预测）::

    ${request_id}:user:0 · ${request_id}:user:${enqueue_id} · ${request_id}:answer:${index} · ${request_id}:think:${index}
    ${request_id}:remind:${index} · ${request_id}:remind:instruction:${span_id}:${index}
    ${request_id}:tool:${call_id} · ${request_id}:sub:${span_id}
    ${request_id}:sub:setup:${host}
    ${request_id}:model:${span_id} · ${request_id}:error:0
    ${request_id}:compact:${index} · ${request_id}:script:${seq}

单请求 trajectory 的 ``turn`` 恒为 1，``n`` 是请求内 1..k 的连续序号；前端按会话
聚合时自行重新编号。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any
from urllib.parse import urlsplit

from tools.audit.context_semantics import Projection, TurnEvidence, reminder_block
from tools.audit.model_context import (
    input_projection,
    instruction_injections,
    instruction_meta,
    observed_returns,
)
from tools.audit.usage import CACHE_KEYS, COST_KEY, REASONING_KEY

#: 排序用的 kind 优先级（``t0`` 相同时的次级键）。
KIND_PRIORITY: dict[str, int] = {
    "user": 0,
    "remind": 1,
    "think": 2,
    "model": 3,
    "tool": 4,
    "sub": 5,
    "answer": 6,
    "error": 7,
    "compact": 8,
    "script": 9,
}

_HTTP_SCOPE = "opentelemetry.instrumentation.httpx"
#: 时间包含归属的容差（秒）：fastmcp 的 HTTP span 与 ``tools/call`` 窗口并不严格同界。
_SUB_CONTAINMENT_TOLERANCE = 0.02
#: MCP 会话初始化请求的汇总行。
_SETUP_TOOL = "MCP 会话"
#: 走 HTTP 的工具（Wiki 检索）；其余只读世界工具经附加包能力执行。
_HTTP_TOOLS = frozenset({"wiki_search", "wiki_get_page"})
_ADDON_TOOLS = frozenset(
    {
        "get_player_snapshot",
        "get_look_block",
        "get_inventory_snapshot",
        "find_entities",
    }
)
#: 轮次（turn）在单请求 trajectory 里恒为 1。
TURN = 1

#: 上下文压缩的审计事件（见 ``design.md`` §8）：started 开一个周期，finished / failed 收尾。
_COMPACTION_STARTED = "step.compaction_started"
_COMPACTION_FINISHED = "step.compaction_finished"
_COMPACTION_FAILED = "step.compaction_failed"
_COMPACTION_EVENTS = frozenset(
    {_COMPACTION_STARTED, _COMPACTION_FINISHED, _COMPACTION_FAILED}
)

#: 思考块的 block 级时钟（见 ``services/agent/agent_core.py``）：part 事件本身不带
#: 时间戳，时钟由宿主在流事件到达时记录。
_THINK_STARTED = "step.think_started"
_THINK_FINISHED = "step.think_finished"
_THINK_EVENTS = frozenset({_THINK_STARTED, _THINK_FINISHED})

#: model 步骤附带的真实请求 / 响应属性（inspector 用，避免界面造假数据）。
_MODEL_PAYLOAD_FIELDS: tuple[tuple[str, str], ...] = (
    ("tools", "gen_ai.tool.definitions"),
    ("request_params", "model_request_parameters"),
    ("input_messages", "gen_ai.input.messages"),
    ("output_messages", "gen_ai.output.messages"),
    ("system_instructions", "gen_ai.system_instructions"),
)
#: 单字段限长：字符串超过 4000 字符 / 数组超过 50 项就截断（不切序列化后的 JSON）。
MODEL_FIELD_STRING_LIMIT = 4_000
MODEL_FIELD_ARRAY_LIMIT = 50


def _float(value: Any, default: float | None = None) -> float | None:
    if value is None or isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value: Any, default: int | None = None) -> int | None:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _string(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def parse_json_value(value: Any) -> Any:
    """把 span attribute 里的 JSON 文本还原成对象；不是 JSON 就原样返回。"""

    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text or text[0] not in "[{":
        return value
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return value


def parse_messages(value: Any) -> list[Any] | None:
    """接受已解析的 list 或原始 JSON 文本。

    截断（``MAX_ATTRIBUTES_CHARS``）会破坏 JSON 合法性；此时返回 ``None``，
    调用方据此回落到 spans-only，而不是静默返回空轨迹。
    """

    if value is None:
        return None
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            return None
        return parsed if isinstance(parsed, list) else None
    return None


def tool_status(span_status: Any, result: Any) -> Any:
    """工具结果里的 ``ok`` 布尔是成败权威，span 状态只是兜底。

    Agent 工具刻意不抛异常，因此 pydantic-ai 的 ``execute_tool`` span 通常是 ``OK``。
    结果 dict 带 ``ok`` 时直接按它判定（``status`` 是工具自定义状态字，如 ``executed`` /
    ``rejected`` / ``unavailable``，不表达成败）；没有 ``ok`` 的结果（MCP 文本、旧数据）
    才回落到 ``status != "ok"`` 判失败，最后才用 span 状态。
    """

    if isinstance(result, dict):
        ok = result.get("ok")
        if isinstance(ok, bool):  # bool 必须先判：True 也是 int
            return "OK" if ok else "ERROR"
        status = result.get("status")
        if isinstance(status, str) and status and status != "ok":
            return "ERROR"
    return span_status


def tool_channel(name: Any, args: Any, result: Any) -> str | None:
    """推断工具执行通道：``server`` / ``addon`` / ``http`` / ``mcp``。

    ``run_command`` 的 ``executor`` 参数（或结果里的 ``executor``）是权威来源；
    其余工具按已注册的工具名归类，MCP 工具统一带 ``mcp_`` 前缀，未知工具返回
    ``None``（界面不猜）。
    """

    for source in (args, result):
        if not isinstance(source, dict):
            continue
        executor = source.get("executor")
        if isinstance(executor, str) and executor in ("server", "addon"):
            return executor
    tool = name if isinstance(name, str) else ""
    if tool.startswith("mcp_"):
        return "mcp"
    if tool in _HTTP_TOOLS:
        return "http"
    if tool in _ADDON_TOOLS:
        return "addon"
    return None


def _attributes(span: Any) -> dict[str, Any]:
    if not isinstance(span, dict):
        return {}
    attributes = span.get("attributes")
    return attributes if isinstance(attributes, dict) else {}


def _span_time(span: dict[str, Any]) -> tuple[float, float | None]:
    start_ns = _int(span.get("start_ns"), 0) or 0
    end_ns = _int(span.get("end_ns"))
    t0 = start_ns / 1_000_000_000
    if end_ns is None or end_ns <= 0:
        return t0, None
    return t0, end_ns / 1_000_000_000


def _span_status(span: dict[str, Any], *, result: Any = None) -> str:
    """span 行状态：未结束 → ``running``；失败 → ``error``；其余 ``ok``。"""

    if _int(span.get("end_ns")) in (None, 0):
        return "running"
    raw = tool_status(span.get("status"), result)
    return "error" if str(raw).upper() == "ERROR" else "ok"


def _sub_parent(span: dict[str, Any], spans_by_id: dict[str, dict[str, Any]]) -> str | None:
    """``sub`` 行最近的 ``execute_tool`` / ``chat`` 祖先；解析不到返回 ``None``。"""

    resolved = span.get("parent_id")
    seen: set[str] = set()
    while isinstance(resolved, str) and resolved and resolved not in seen:
        seen.add(resolved)
        parent = spans_by_id.get(resolved)
        if parent is None:
            return None
        if parent.get("operation") in ("execute_tool", "chat"):
            return resolved
        resolved = parent.get("parent_id")
    return None


def _mcp_parents(
    span: dict[str, Any], windows: list[tuple[dict[str, Any], str]]
) -> set[str]:
    """fastmcp 的 HTTP 直接挂在根下。只考虑 MCP 调用，重叠时不猜最短者。"""

    t0, t1 = _span_time(span)
    end = t1 if t1 is not None else t0
    matches = set()
    for tool, parent_id in windows:
        start, tool_end = _span_time(tool)
        if tool_end is None:
            continue
        if t0 < start - _SUB_CONTAINMENT_TOLERANCE:
            continue
        if end > tool_end + _SUB_CONTAINMENT_TOLERANCE:
            continue
        matches.add(parent_id)
    return matches


def _mcp_host(attributes: dict[str, Any]) -> str | None:
    """不能从缺失的父 span 推断协议。只对 MCP 端点做会话归并。"""

    url = attributes.get("http.url")
    if not isinstance(url, str) or not url:
        return None
    try:
        parsed = urlsplit(url)
        if parsed.path.rstrip("/").endswith("/mcp"):
            return parsed.hostname
    except ValueError:
        return None
    return None


def _root_span(spans: list[dict[str, Any]]) -> dict[str, Any] | None:
    for span in spans:
        if not isinstance(span, dict):
            continue
        name = span.get("name")
        if span.get("operation") == "invoke_agent" or (
            isinstance(name, str) and name.startswith("invoke_agent")
        ):
            return span
    return None


def new_message_index(spans: list[dict[str, Any]]) -> int | None:
    """根 span 的 ``pydantic_ai.new_message_index``；缺失返回 ``None``。"""

    root = _root_span(spans)
    if root is None:
        return None
    return _int(_attributes(root).get("pydantic_ai.new_message_index"))


def _exception_stack(spans: list[dict[str, Any]]) -> str | None:
    root = _root_span(spans)
    if root is None:
        return None
    events = root.get("events")
    if not isinstance(events, list):
        return None
    for event in events:
        if not isinstance(event, dict) or event.get("name") != "exception":
            continue
        attributes = event.get("attributes")
        if not isinstance(attributes, dict):
            continue
        stack = attributes.get("exception.stacktrace")
        if isinstance(stack, str) and stack:
            return stack
    return None


def _turn_messages(
    messages: list[Any] | None, index: int | None
) -> list[Any]:
    if not messages:
        return []
    if index is None:
        return list(messages)
    if index < 0 or index > len(messages):
        return list(messages)
    return list(messages[index:])


def _part_text(part: Any) -> str:
    if not isinstance(part, dict):
        return ""
    if part.get("type") != "text":
        return ""
    content = part.get("content")
    return content if isinstance(content, str) else ""


_LEGACY_ABORT = re.compile(
    r"<turn_aborted>本轮中断（[A-Z0-9_]+）。未收到回执的操作结果未知，可能已部分生效。"
    r"以新消息为准，新问题不要续做旧任务；续做前先核对现场，不要盲目重放。</turn_aborted>"
)


def _legacy_abort_index(message: Any, preview: Any) -> int | None:
    """旧回执、宿主中断标记与本轮输入可能合并成一条 user 消息。"""
    if not isinstance(message, dict) or message.get("role") != "user" or not preview:
        return None
    parts = message.get("parts")
    if not isinstance(parts, list):
        return None
    for i, part in enumerate(parts):
        if isinstance(part, dict) and part.get("type") == "tool_call_response":
            continue
        if (i > 0 and i + 1 < len(parts) and _LEGACY_ABORT.fullmatch(_part_text(part))
                and _part_text(parts[i + 1]) == preview):
            return i
        break
    return None


def _matches_before_failed_chat(
    assistants: list[dict[str, Any]], chats: list[dict[str, Any]],
) -> bool:
    """仅末次请求失败且没有输出时，逐条核对之前的响应，避免按数量猜测归属。"""
    if not assistants or len(chats) != len(assistants) + 1 or _span_status(chats[-1]) != "error":
        return False
    raw = _attributes(chats[-1]).get("gen_ai.output.messages")
    if raw is not None:
        outputs = parse_messages(raw)
        if outputs is None or any(
            not isinstance(m, dict) or m.get("role") != "assistant" or m.get("parts") != []
            for m in outputs
        ):
            return False
    return all(
        message.get("parts") and parse_messages(_attributes(span).get("gen_ai.output.messages")) == [message]
        for message, span in zip(assistants, chats[:-1], strict=True)
    )


def _step(
    *,
    request_id: str,
    kind: str,
    key: str,
    t0: float,
    t1: float | None,
    status: str,
    **fields: Any,
) -> dict[str, Any]:
    step: dict[str, Any] = {
        "id": f"{request_id}:{kind}:{key}",
        "n": 0,
        "kind": kind,
        "status": status,
        "t0": t0,
        "t1": t1,
        "turn": TURN,
        # SSE 增量按 span_id 合并；没有 span 的行显式给 null，避免 undefined。
        "span_id": None,
        "parent_span_id": None,
    }
    step.update(fields)
    return step


def _finish_reason(attributes: dict[str, Any]) -> str | None:
    reasons = attributes.get("gen_ai.response.finish_reasons")
    if isinstance(reasons, str):
        return reasons or None
    if isinstance(reasons, (list, tuple)):
        items = [str(item) for item in reasons if item]
        return ",".join(items) or None
    return None


def chat_usage(attributes: dict[str, Any]) -> dict[str, int | None] | None:
    input_tokens = _int(attributes.get("gen_ai.usage.input_tokens"))
    output_tokens = _int(attributes.get("gen_ai.usage.output_tokens"))
    reasoning = _int(attributes.get(REASONING_KEY))
    cache = {}
    for name, (primary, alias) in CACHE_KEYS.items():
        value = _int(attributes.get(primary))
        cache[name] = value if value is not None else _int(attributes.get(alias))
    if all(v is None for v in (input_tokens, output_tokens, reasoning, *cache.values())):
        return None
    return {
        "in": input_tokens or 0,
        "out": output_tokens or 0,
        "reasoning": reasoning,
        **cache,
    }


def _event_payload(event: Any) -> dict[str, Any]:
    if not isinstance(event, dict):
        return {}
    payload = event.get("payload")
    return payload if isinstance(payload, dict) else {}


def _script_location(data: dict[str, Any]) -> str | None:
    line = _int(data.get("line"))
    if line:
        source = _string(data.get("file")) or "JS"
        column = _int(data.get("column"))
    else:
        line = _int(data.get("generated_line"))
        if not line:
            return None
        source = "生成代码"
        column = _int(data.get("generated_column"))
    return f"{source}:{line}" + (f":{column}" if column else "")


def _script_steps(request_id: str, events: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """同一首错合并计数，提醒按消费请求展示。仅明确的 delivered 算送达。"""

    rows: dict[tuple[str, str], dict[str, Any]] = {}
    feedback: dict[str, dict[str, Any]] = {}
    for event in events or []:
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind not in ("script.runtime_error", "step.script_feedback"):
            continue
        data = _event_payload(event)
        fault_id = _string(data.get("feedback_id"))
        origin = _string(data.get("origin_request_id"))
        stamp = _float(event.get("created_at"))
        if not fault_id or not origin or stamp is None:
            continue
        runtime = kind == "script.runtime_error"
        key = (kind, fault_id)
        if runtime:
            if origin != request_id:
                continue
            if key in rows:
                script = rows[key]["script"]
                script["occurrences"] = max(script.get("occurrences", 0), _int(data.get("occurrences")) or 0)
                continue
        else:
            consumer = event.get("request_id", request_id)
            status = data.get("status")
            if status not in ("selected", "delivered"):
                continue
            receipt = {"status": status, "consumer_request_id": consumer, "feedback_at": stamp}
            if origin == request_id and feedback.get(fault_id, {}).get("status") != "delivered":
                feedback[fault_id] = receipt
            if consumer != request_id:
                continue
            if key in rows:
                if rows[key]["script"]["status"] != "delivered":
                    rows[key]["script"].update(receipt)
                continue

        script = {
            name: data[name] for name in (
                "feedback_id", "origin_request_id", "target", "deployment_id", "execution_id",
                "instance_id", "version", "phase", "schedule_key", "signal", "key", "tick",
                "occurrences", "faulted_task_stopped", "mapping_reason", "truncated",
            ) if isinstance(data.get(name), (str, int))
        }
        script["location"] = _script_location(data)
        if runtime:
            script["status"] = "received"
        else:
            script.update(receipt)
        rows[key] = _step(
            request_id=request_id, kind="script", key=str(event["seq"]), t0=stamp, t1=stamp,
            status="error" if runtime else "ok", script=script,
            code=_string(data.get("name")), message=_string(data.get("message")),
        )
    for fault_id, receipt in feedback.items():
        row = rows.get(("script.runtime_error", fault_id))
        if row:
            row["script"].update(receipt)
    return list(rows.values())


def _think_timings(
    events: list[Any] | None,
) -> dict[int, tuple[float, float | None, bool]]:
    """把 ``step.think_started`` / ``step.think_finished`` 配成每个 think part 的时钟。

    返回 ``index → (t0, t1, interrupted)``。``t1`` 为 ``None`` 表示没有完成事件；
    ``interrupted`` 表示思考被取消 / 异常打断。旧数据没有这两类事件时返回空表，
    调用方回落到原来的 span 时间。
    """

    started: dict[int, float] = {}
    timings: dict[int, tuple[float, float | None, bool]] = {}
    for event in events if isinstance(events, list) else []:
        if not isinstance(event, dict):
            continue
        event_type = event.get("type")
        if event_type not in _THINK_EVENTS:
            continue
        payload = _event_payload(event)
        index = _int(payload.get("index"))
        if index is None:
            continue
        t0 = _float(payload.get("t0"))
        if event_type == _THINK_STARTED:
            if t0 is None:
                continue
            started[index] = t0
            timings[index] = (t0, None, False)
            continue
        t1 = _float(payload.get("t1"))
        if t0 is None:
            t0 = started.get(index)
        if t0 is None:
            continue
        timings[index] = (t0, t1, bool(payload.get("interrupted")))
    return timings


def _compaction_cycles(
    events: list[Any] | None,
) -> list[tuple[dict[str, Any], str | None, dict[str, Any] | None]]:
    """把 ``step.compaction_*`` 按 seq 顺序配成 ``(started, terminal_type, terminal)``。

    没有 ``started`` 的收尾事件也单独成周期（``started`` 为空 dict），否则审计里
    就看不到这次失败。上一个周期缺少收尾事件时，它保留为 ``running``。
    """

    cycles: list[tuple[dict[str, Any], str | None, dict[str, Any] | None]] = []
    current: int | None = None
    for event in events if isinstance(events, list) else []:
        if not isinstance(event, dict):
            continue
        event_type = event.get("type")
        if event_type not in _COMPACTION_EVENTS:
            continue
        payload = _event_payload(event)
        if event_type == _COMPACTION_STARTED:
            cycles.append((payload, None, None))
            current = len(cycles) - 1
            continue
        if current is None:
            cycles.append(({}, event_type, payload))
            continue
        started_payload = cycles[current][0]
        cycles[current] = (started_payload, event_type, payload)
        current = None
    return cycles


def _compaction_text(payload: dict[str, Any], status: str) -> str | None:
    """摘要正文优先；事件没带正文时退化成可读统计，不编造内容。"""

    for key in ("summary", "text"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    if status == "error":
        return None
    parts: list[str] = []
    summary_chars = _int(payload.get("summary_chars"))
    if summary_chars is not None:
        parts.append(f"摘要 {summary_chars} 字符")
    kept_messages = _int(payload.get("kept_messages"))
    if kept_messages is not None:
        parts.append(f"保留 {kept_messages} 条消息")
    covered_turns = _int(payload.get("covered_turns"))
    if covered_turns is not None:
        parts.append(f"覆盖 {covered_turns} 轮")
    return "，".join(parts) or None


def _compaction_step(
    request_id: str,
    started: dict[str, Any],
    terminal_type: str | None,
    terminal: dict[str, Any] | None,
    key: str,
    fallback_t0: float,
) -> dict[str, Any]:
    """一个压缩周期 → 一条 ``compact`` 行；时间全部取事件，缺失才用轮次起点兜底。"""

    t0 = _float(started.get("t0"))
    if t0 is None and terminal is not None:
        t0 = _float(terminal.get("t0"))
    if t0 is None:
        t0 = fallback_t0
    if terminal_type is None or terminal is None:
        status = "running"
        t1: float | None = None
    else:
        status = "ok" if terminal_type == _COMPACTION_FINISHED else "error"
        t1 = _float(terminal.get("t1"))
        if t1 is None:
            # 终态缺 t1 时按零时长收尾，避免前端把它一直画成运行中。
            t1 = t0

    merged = dict(started)
    merged.update(terminal or {})
    usage = merged.get("usage")
    return _step(
        request_id=request_id,
        kind="compact",
        key=key,
        t0=t0,
        t1=t1,
        status=status,
        text=_compaction_text(merged, status),
        provider=_string(started.get("provider")),
        model=_string(started.get("model")),
        kept_turns=_int(merged.get("kept_turns")),
        from_turns=_int(started.get("from_turns")),
        summary_chars=_int(merged.get("summary_chars")),
        kept_messages=_int(merged.get("kept_messages")),
        covered_turns=_int(merged.get("covered_turns")),
        usage=usage if isinstance(usage, dict) else None,
        duration_ms=_float(merged.get("duration_ms")),
        code=_string(merged.get("code")),
        message=_string(merged.get("message")),
        fallback=_string(merged.get("fallback")),
    )


def limit_field(
    value: Any,
    *,
    string_limit: int = MODEL_FIELD_STRING_LIMIT,
    array_limit: int = MODEL_FIELD_ARRAY_LIMIT,
) -> Any:
    """按字段限长，保证结果仍然可解析（不切序列化后的 JSON）。

    - 字符串超过 ``string_limit`` → ``{"__truncated__", "size", "preview"}``
    - 数组超过 ``array_limit`` → 保留前 ``array_limit`` 项 + ``{"__truncated__", "omitted"}``
    - dict 递归处理值；其余类型原样返回。
    """

    if isinstance(value, str):
        if len(value) <= string_limit:
            return value
        return {
            "__truncated__": True,
            "size": len(value),
            "preview": value[:string_limit],
        }
    if isinstance(value, list):
        limited = [
            limit_field(item, string_limit=string_limit, array_limit=array_limit)
            for item in value[:array_limit]
        ]
        if len(value) > array_limit:
            limited.append({"__truncated__": True, "omitted": len(value) - array_limit})
        return limited
    if isinstance(value, dict):
        return {
            key: limit_field(
                item, string_limit=string_limit, array_limit=array_limit
            )
            for key, item in value.items()
        }
    return value


def model_payload(
    attributes: dict[str, Any], preview: Any = None, projection: Projection | None = None,
    *, ledger: bool = False,
) -> dict[str, Any]:
    """model 行的真实请求 / 响应属性；属性缺失的字段直接省略。"""

    payload: dict[str, Any] = {}
    for field, attribute in _MODEL_PAYLOAD_FIELDS:
        if attribute not in attributes:
            continue
        value = attributes[attribute]
        if ledger and field not in ("input_messages", "output_messages"):
            continue
        value = parse_json_value(value)
        if not ledger or field == "output_messages":
            payload[field] = limit_field(value)
        if field == "input_messages" and isinstance(value, list):
            # 旧中断标记按实录的截断边界定位，账本无需为此复制全部历史。
            markers = {
                str(i): marker for i, message in enumerate(value[:MODEL_FIELD_ARRAY_LIMIT])
                if (marker := _legacy_abort_index(message, preview)) is not None
                and marker + 1 < MODEL_FIELD_ARRAY_LIMIT and len(preview) <= MODEL_FIELD_STRING_LIMIT
            }
            if markers:
                payload["legacy_abort_parts"] = markers
    if ledger:
        return payload
    if projection and projection.injections:
        payload["injections"] = projection.injections
    if projection and projection.semantics:
        payload["semantics"] = projection.semantics
    if meta := instruction_meta(attributes):
        payload["instruction_meta"] = meta
    return payload


def chat_groups(
    spans: list[dict[str, Any]], events: list[dict[str, Any]] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """摘要调用与对话请求分组，避免把压缩输入当作相邻请求。"""
    windows = [
        (start["t0"], end["t1"])
        for start, _, end in _compaction_cycles(events)
        if start.get("t0") is not None and end and end.get("t1") is not None
    ]
    main: list[dict[str, Any]] = []
    auxiliary: list[dict[str, Any]] = []
    for span in sorted(spans, key=lambda s: _int(s.get("start_ns"), 0) or 0):
        if span.get("operation") != "chat":
            continue
        t0, _ = _span_time(span)
        group = auxiliary if any(a <= t0 < b for a, b in windows) else main
        group.append(span)
    return main, auxiliary


def build_trajectory(
    request: dict[str, Any],
    spans: list[dict[str, Any]],
    messages: Any,
    events: list[dict[str, Any]] | None = None,
    *, ledger: bool = False,
) -> list[dict[str, Any]]:
    """拼装一次请求的有序步骤；纯函数，不访问数据库。

    Args:
        request: ``requests`` 行（``store.get_request`` 的结果）。
        spans: 该 trace 的 span 行（``store.get_spans`` 的结果，已解析 attributes）。
        messages: ``input_messages_json``（list 或原始 JSON 文本）；非法 / 缺失时
            回落到 spans-only，仍会产出 model / tool / sub / error 行。
        events: ``store.get_events`` 的结果；读取 ``step.steered``、``step.think_*``（思考块时钟）与
            ``step.compaction_*``（压缩周期）。缺省 / 没有对应事件时回落到时间轴兜底
            与旧行为（不产生 ``compact`` 行）。
    """

    request = request if isinstance(request, dict) else {}
    span_rows = [span for span in (spans or []) if isinstance(span, dict)]
    request_id = str(request.get("id") or "")
    started_at = _float(request.get("started_at"), 0.0) or 0.0
    request_status = str(request.get("status") or "")

    parsed = parse_messages(messages)
    index = new_message_index(span_rows)
    turn_messages = _turn_messages(parsed, index)
    think_timings = _think_timings(events)

    chat_spans, auxiliary = chat_groups(span_rows, events)
    observed, ambiguous = observed_returns(chat_spans)
    bridge_ready = next((
        _event_payload(event) for event in events or []
        if event.get("type") == "step.bridge_ready"
    ), None)
    tool_spans = [s for s in span_rows if s.get("operation") == "execute_tool"]
    tool_spans.sort(key=lambda span: _int(span.get("start_ns"), 0) or 0)
    sub_spans = [s for s in span_rows if s.get("scope") == _HTTP_SCOPE]
    sub_spans.sort(key=lambda span: _int(span.get("start_ns"), 0) or 0)

    spans_by_id = {str(span.get("span_id") or ""): span for span in span_rows}

    # 展开本轮 part；assistant 消息与 chat span 按顺序一一对应（末次空响应失败需额外核对）。
    assistant_messages = [
        message
        for message in turn_messages
        if isinstance(message, dict) and message.get("role") == "assistant"
    ]
    aligned = len(assistant_messages) == len(chat_spans) or _matches_before_failed_chat(
        assistant_messages, chat_spans
    )
    round_spans: dict[int, dict[str, Any]] = {}
    if aligned:
        round_spans = dict(enumerate(chat_spans))

    steps: list[dict[str, Any]] = []
    answer_parts: dict[int, list[str]] = {}
    user_parts: list[str] = []
    think_index = 0
    proof = TurnEvidence(
        parsed or [], index, events or [], preview=request.get("input_preview"),
        failed=request_status == "error",
    )
    projections = [input_projection(span, proof) for span in chat_spans]
    # 失败时根记录可能就是适配后的输入。只在完整前缀一致时复用该次原始下标。
    excluded: set[tuple[int, int]] = set()
    for chat, projection in zip(chat_spans, projections, strict=True):
        if parsed and (projection.injections or projection.semantics):
            sent = parse_messages(_attributes(chat).get("gen_ai.input.messages"))
            if sent and parsed[:len(sent)] == sent:
                excluded.update(projection.excluded_positions())
    root_reminders: list[str] = []
    round_tool_names: dict[int, list[str]] = {}
    pending_tool_calls: dict[str, dict[str, Any]] = {}

    def _fallback_time() -> tuple[float, float | None, str]:
        """没有 span 的 part：轮次 ``started_at`` 兜底，运行中 ``t1`` 为 ``None``。"""

        if request_status == "running":
            return started_at, None, "running"
        return started_at, started_at, "ok"

    def _round_span(message_index: int | None) -> dict[str, Any] | None:
        if message_index is None or not aligned:
            return None
        return round_spans.get(message_index)

    preview = request.get("input_preview")
    turn_offset = len(parsed or []) - len(turn_messages)
    next_call = 0
    for position, message in enumerate(turn_messages):
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        round_index = next_call if role == "assistant" else None
        if round_index is not None:
            next_call += 1
        parts = message.get("parts")
        if not isinstance(parts, list):
            continue
        part_start = 0
        if position == 0 and (marker := _legacy_abort_index(message, preview)) is not None:
            # 仅改变本轮投影，原请求里的历史回执和标记留给详情查看。
            part_start = marker + 1
        round_span = _round_span(round_index)
        for j, part in enumerate(parts[part_start:], part_start):
            if not isinstance(part, dict) or (position + turn_offset, j) in excluded:
                continue
            part_type = part.get("type")
            if part_type == "text":
                text = _part_text(part)
                if not text:
                    continue
                if round_index is not None:
                    answer_parts.setdefault(round_index, []).append(text)
                elif role == "system":
                    if part.get("visible") is not False and user_parts and reminder_block(text):
                        root_reminders.append(text)
                elif role == "user" and part.get("visible") is not False and not part.get("kind"):
                    user_parts.append(text)
            elif part_type == "thinking":
                content = part.get("content")
                text = content if isinstance(content, str) else ""
                timing = think_timings.get(think_index)
                if timing is not None:
                    t0, t1, interrupted = timing
                    if t1 is None:
                        if request_status == "running":
                            status = "running"
                        else:
                            # 请求已结束却没收到完成事件（取消 / 异常打断，或事件丢失）：
                            # 不伪造耗时，退到模型调用终点，并标记为中断。
                            if round_span is not None:
                                _, t1 = _span_time(round_span)
                            if t1 is None:
                                t1 = t0
                            status = "error"
                    else:
                        status = "error" if interrupted else "ok"
                elif round_span is not None:
                    t0, _ = _span_time(round_span)
                    t1 = t0
                    status = _span_status(round_span)
                    if status == "running":
                        t1 = None
                else:
                    t0, t1, status = _fallback_time()
                steps.append(
                    _step(
                        request_id=request_id,
                        kind="think",
                        key=str(think_index),
                        t0=t0,
                        t1=t1,
                        status=status,
                        text=text,
                        span_id=round_span.get("span_id") if round_span else None,
                        parent_span_id=(
                            round_span.get("parent_id") if round_span else None
                        ),
                    )
                )
                think_index += 1
            elif part_type == "tool_call":
                call_id = part.get("id")
                key = str(call_id) if call_id else ""
                name = part.get("name")
                if round_index is not None:
                    round_tool_names.setdefault(round_index, []).append(
                        str(name) if name else ""
                    )
                if key in pending_tool_calls:
                    ambiguous.add(key)
                pending_tool_calls[key] = {
                    "name": name,
                    "args": parse_json_value(part.get("arguments")),
                    "result": None,
                }
            elif part_type == "tool_call_response":
                call_id = part.get("id")
                key = str(call_id) if call_id else ""
                entry = pending_tool_calls.setdefault(
                    key,
                    {"name": part.get("name"), "args": None, "result": None},
                )
                entry["result"] = part.get("result")

    # 根记录只保留老库无归属的系统消息，不替缺失的 chat 补输入。
    if not chat_spans and not proof.payloads("step.reminder") and request_status == "ok":
        for i, text in enumerate(root_reminders):
            steps.append(_step(
                request_id=request_id, kind="remind", key=str(i), t0=started_at,
                t1=started_at, status="ok", text=text,
            ))
    remind_index = 0
    previous: Counter[tuple[str, str, str]] = Counter()
    for span, projection in zip(chat_spans, projections, strict=True):
        t0, _ = _span_time(span)
        status = _span_status(span)
        # 同轮主请求通常重复携带相同指令。按来源、名称和正文核对，保留同文多份。
        fresh: list[tuple[str, dict[str, Any], str]] = []
        instructions = instruction_injections(_attributes(span))
        if instructions is not None and span.get("span_id"):
            current: Counter[tuple[str, str, str]] = Counter()
            for injection, text in instructions:
                identity = (injection["source"], injection["label"], text)
                current[identity] += 1
                if current[identity] > previous[identity]:
                    key = f"instruction:{span['span_id']}:{injection['instruction_index']}"
                    fresh.append((key, injection, text))
            previous = current
        for injection, text in projection.fresh:
            fresh.append((str(remind_index), injection, text))
            remind_index += 1
        for key, injection, text in fresh:
            steps.append(_step(
                request_id=request_id, kind="remind", key=key,
                t0=t0, t1=None if status == "running" else t0, status=status, text=text,
                span_id=span.get("span_id"), parent_span_id=span.get("parent_id"),
                injection=injection,
            ))

    # 每个 span 独立保留。一个 ID 不能唯一关联时，不拼接其他尝试的事件或消息。
    tool_spans_by_call: dict[str, list[dict[str, Any]]] = {}
    for span in tool_spans:
        call_id = _string(_attributes(span).get("gen_ai.tool.call.id")) or ""
        tool_spans_by_call.setdefault(call_id, []).append(span)
        if len(tool_spans_by_call[call_id]) > 1:
            ambiguous.add(call_id)

    # 事件先于 span 落库，取消时还可能是唯一记录。
    seen_events: set[tuple[str, str]] = set()
    for event in events or ():
        payload = _event_payload(event)
        call_id = _string(payload.get("call_id")) or ""
        if not call_id or event.get("type") not in ("step.tool_started", "step.tool_finished"):
            continue
        event_key = (call_id, event["type"])
        if event_key in seen_events:
            ambiguous.add(call_id)
        seen_events.add(event_key)
        entry = pending_tool_calls.setdefault(call_id, {})
        entry["name"] = entry.get("name") or payload.get("tool")
        for field in ("args", "result", "channel", "t0"):
            if entry.get(field) is None:
                entry[field] = payload.get(field)
        if event["type"] == "step.tool_finished":
            entry["finished"] = True
            for field in ("outcome", "call_outcome", "business_status", "timings_ms"):
                entry[field] = payload.get(field)
            entry["t1"] = _float(payload.get("t1"), event.get("created_at"))

    def _tool_step(
        key: str,
        entry: dict[str, Any],
        span: dict[str, Any] | None,
    ) -> dict[str, Any]:
        name = entry.get("name")
        args = entry.get("args")
        result = parse_json_value(entry.get("result"))
        span_id: str | None = None
        parent_span_id: str | None = None
        if span is not None:
            attributes = _attributes(span)
            span_id = span.get("span_id")
            parent_span_id = span.get("parent_id")
            name = attributes.get("gen_ai.tool.name") or name
            span_args = parse_json_value(attributes.get("gen_ai.tool.call.arguments"))
            if span_args is not None:
                args = span_args
            span_result = parse_json_value(attributes.get("gen_ai.tool.call.result"))
            if span_result is not None:
                result = span_result
            t0, t1 = _span_time(span)
            raw_status = span.get("status")
        else:
            t0 = _float(entry.get("t0")) or started_at
            t1 = _float(entry.get("t1"))
            raw_status = None
        if entry.get("timings_ms"):
            # 阶段覆盖整个工具调用，不能用更短的 execute_tool span 作为总耗时。
            t0 = _float(entry.get("t0")) or t0
            t1 = _float(entry.get("t1")) or t1
        if t1 is None and not entry.get("finished") and request_status == "running":
            status = "running"
        elif t1 is not None or entry.get("finished") or result is not None:
            t1 = t1 if t1 is not None else t0
            failed = entry.get("outcome") == "failed" or str(tool_status(raw_status, result)).upper() == "ERROR"
            status = "error" if failed else "ok"
        else:
            # 请求已终止却没有工具终态，不能推断执行成功。
            t1 = _float(request.get("ended_at")) or t0
            status = "error"
        evidence: dict[str, Any] = {}
        if bridge_ready:
            evidence["bridge_ready"] = {
                "version": bridge_ready.get("version"), "features": bridge_ready.get("features", []),
            }
        if not key or key in ambiguous:
            evidence["model_source"] = "ambiguous"
        elif observed.get(key):
            evidence["model_source"] = "chat"
            evidence["model_result"] = limit_field(observed[key][0]["result"])
            evidence["model_spans"] = [item["span_id"] for item in observed[key]]
        else:
            evidence["model_source"] = "pending" if request_status == "running" else "missing"
        return _step(
            request_id=request_id,
            kind="tool",
            **evidence,
            key=f"{key}:{span_id}" if key in ambiguous and span_id else key or str(span_id or "unknown"),
            t0=t0,
            t1=t1,
            status=status,
            tool=name if isinstance(name, str) else None,
            channel=tool_channel(name, args, result) or entry.get("channel"),
            call_id=key or None,
            call_outcome=entry.get("call_outcome"),
            business_status=entry.get("business_status") or (
                _string(result.get("status")) if isinstance(result, dict) else None
            ),
            timings_ms=entry.get("timings_ms"),
            args=args,
            result=result,
            span_id=span_id,
            parent_span_id=parent_span_id,
        )

    for key, entry in pending_tool_calls.items():
        if key not in tool_spans_by_call:
            steps.append(_tool_step(key, {} if key in ambiguous else entry, None))
    for key, attempts in tool_spans_by_call.items():
        for span in attempts:
            entry = pending_tool_calls.get(key, {}) if key and key not in ambiguous else {}
            steps.append(_tool_step(key, entry, span))

    # ── model 行：chat span ──────────────────────────────────────────────
    # 运行中根 span 尚未写入 all_messages，刷新时从已完成的模型调用恢复正文和工具名。
    live_outputs = not assistant_messages and request_status == "running"
    for position, span in enumerate(chat_spans + auxiliary):
        attributes = _attributes(span)
        t0, t1 = _span_time(span)
        if live_outputs and position < len(chat_spans):
            outputs = parse_messages(attributes.get("gen_ai.output.messages"))
            for message in outputs or []:
                if not isinstance(message, dict) or message.get("role") != "assistant":
                    continue
                parts = message.get("parts")
                if not isinstance(parts, list):
                    continue
                for part in parts:
                    if text := _part_text(part):
                        answer_parts.setdefault(position, []).append(text)
                    elif isinstance(part, dict) and part.get("type") == "tool_call":
                        round_tool_names.setdefault(position, []).append(str(part.get("name") or ""))
        names = round_tool_names.get(position, []) if aligned or live_outputs else []
        steps.append(
            _step(
                request_id=request_id,
                kind="model",
                key=str(span.get("span_id") or position),
                t0=t0,
                t1=t1,
                status=_span_status(span),
                model=attributes.get("gen_ai.request.model")
                or attributes.get("gen_ai.response.model"),
                provider=attributes.get("gen_ai.provider.name")
                or attributes.get("gen_ai.system"),
                ttft=_float(attributes.get("gen_ai.client.operation.time_to_first_chunk")),
                # 只报告输出时 tokens.in 仍按数值契约为 0，不能视为一次零输入回执。
                input_reported=_int(attributes.get("gen_ai.usage.input_tokens")) is not None,
                tokens=chat_usage(attributes),
                cost=_float(attributes.get(COST_KEY)),
                finish=_finish_reason(attributes),
                response_id=attributes.get("gen_ai.response.id"),
                tool_names=[name for name in names if name],
                span_id=span.get("span_id"),
                parent_span_id=span.get("parent_id"),
                **({"auxiliary": True} if position >= len(chat_spans) else {}),
                **model_payload(
                    attributes, preview, projections[position] if position < len(projections) else None,
                    ledger=ledger,
                ),
            )
        )

    # ── sub 行：httpx 子 span，挂在最近的 tool / model 祖先上 ────────────
    # 优先使用实际 tools/call 窗口（也支持没有 mcp_ 前缀的历史工具）。
    mcp_windows = []
    instrumented = set()
    for call in span_rows:
        if _attributes(call).get("mcp.method.name") != "tools/call":
            continue
        parent = _sub_parent(call, spans_by_id)
        if parent and spans_by_id[parent].get("operation") == "execute_tool":
            instrumented.add(parent)
            mcp_windows.append((call, parent))
    for tool in tool_spans:
        tool_id = tool.get("span_id")
        name = _attributes(tool).get("gen_ai.tool.name")
        if tool_id and tool_id not in instrumented and tool_channel(name, None, None) == "mcp":
            mcp_windows.append((tool, tool_id))

    setup_groups: dict[str, list[tuple[float, float | None, str]]] = {}
    for span in sub_spans:
        attributes = _attributes(span)
        t0, t1 = _span_time(span)
        status = _span_status(span)
        parent_span_id = _sub_parent(span, spans_by_id)
        host = _mcp_host(attributes)
        if parent_span_id is None and host:
            matches = _mcp_parents(span, mcp_windows)
            if len(matches) == 1:
                parent_span_id = matches.pop()
            elif not matches and (not chat_spans or t0 < _span_time(chat_spans[0])[0]):
                setup_groups.setdefault(host, []).append((t0, t1, status))
                continue
        steps.append(
            _step(
                request_id=request_id,
                kind="sub",
                key=str(span.get("span_id") or ""),
                t0=t0,
                t1=t1,
                status=status,
                tool=span.get("name"),
                channel="http",
                args={
                    key: attributes[key]
                    for key in ("http.method", "http.url", "http.target")
                    if key in attributes
                }
                or None,
                result=(
                    {"status_code": attributes["http.status_code"]}
                    if "http.status_code" in attributes
                    else None
                ),
                span_id=span.get("span_id"),
                parent_span_id=parent_span_id,
            )
        )

    for host, group in setup_groups.items():
        group_t0 = min(item[0] for item in group)
        ends = [item[1] for item in group]
        finished = [end for end in ends if end is not None]
        # 组内有未结束请求：汇总行也保持 ``t1=None``，不伪造结束时间。
        group_t1 = max(finished) if len(finished) == len(ends) else None
        statuses = {item[2] for item in group}
        if "error" in statuses:
            group_status = "error"
        elif "running" in statuses:
            group_status = "running"
        else:
            group_status = "ok"
        steps.append(
            _step(
                request_id=request_id,
                kind="sub",
                key=f"setup:{host}",
                t0=group_t0,
                t1=group_t1,
                status=group_status,
                tool=_SETUP_TOOL,
                channel="http",
                args={"host": host, "requests": len(group)},
                result=None,
            )
        )

    # 成功的根消息保留 typed 原件，按其 user 文本下标排除生成式提醒和重试等。
    root_span = _root_span(span_rows) or {}
    for event in root_span.get("events") or []:
        if isinstance(event, dict) and event.get("name") == "mcbe.player_parts":
            meta = event.get("attributes") or {}
            players = meta.get("players")
            if meta.get("count") == len(user_parts) and isinstance(players, list):
                user_parts = [user_parts[j] for j in players if type(j) is int and 0 <= j < len(user_parts)]

    # ── user / answer 行 ─────────────────────────────────────────────────
    # 每次 steer 入队一条玩家消息。终态 messages 也包含这些正文，按 FIFO
    # 从首条输入之后拆出，不能按内容去重（玩家可能连续发相同的话）。
    next_part = 1
    for event in events or []:
        if not isinstance(event, dict) or event.get("type") != "step.steered":
            continue
        payload = _event_payload(event)
        enqueue_id = _string(payload.get("enqueue_id"))
        text = _string(payload.get("text")) or ""
        size = _int(payload.get("text_chars"))
        if not enqueue_id or not (text or size):
            continue  # 系统提醒也会产生入队事件
        # 旧事件只有字符数，正文取自本轮消息；新事件在根 span 落库前即可展示。
        candidate = user_parts[next_part] if next_part < len(user_parts) else None
        if candidate and len(candidate) == size and (not text or candidate.startswith(text)):
            text = candidate
            next_part += 1
        if not text:
            continue
        t0 = _float(payload.get("t0")) or _float(event.get("created_at")) or started_at
        steps.append(
            _step(
                request_id=request_id,
                kind="user",
                key=enqueue_id,
                t0=t0,
                t1=t0,
                status="ok",
                text=text,
            )
        )
    user_parts = user_parts[:1] + user_parts[next_part:]
    user_text = "\n".join(part for part in user_parts if part)
    if not user_text:
        user_text = preview if isinstance(preview, str) else ""
    if user_text and not proof.payloads("step.script_followup"):
        t0, t1, status = _fallback_time()
        steps.append(
            _step(
                request_id=request_id,
                kind="user",
                key="0",
                t0=t0,
                t1=t1,
                status="ok",
                text=user_text,
            )
        )

    # 同一响应的多个 text part 合并；不同响应按正文出现顺序编号，与 SSE 一致。
    answers = [
        (
            "".join(chunks),
            chat_spans[i] if live_outputs else _round_span(i),
            i in round_tool_names,
        )
        for i, chunks in answer_parts.items()
    ]
    if not answers:
        output_text = request.get("output_text")
        if isinstance(output_text, str) and output_text:
            answers.append((output_text, chat_spans[-1] if chat_spans else None, False))
    for answer_index, (text, answer_span, has_tool) in enumerate(answers):
        if answer_span is not None:
            start, end = _span_time(answer_span)
            t0 = end if end is not None else start
            t1 = end
            status = _span_status(answer_span)
        else:
            t0, t1, status = _fallback_time()
        steps.append(
            _step(
                request_id=request_id,
                kind="answer",
                key=str(answer_index),
                t0=t0,
                t1=t1,
                status=status,
                text=text,
                parent_span_id=answer_span.get("span_id") if answer_span and has_tool else None,
            )
        )

    # ── error 行 ─────────────────────────────────────────────────────────
    if request_status == "error":
        ended_at = _float(request.get("ended_at"))
        t0 = ended_at if ended_at is not None else started_at
        code = request.get("error_code")
        message = request.get("error_message")
        steps.append(
            _step(
                request_id=request_id,
                kind="error",
                key="0",
                t0=t0,
                t1=t0,
                status="error",
                code=code if isinstance(code, str) else None,
                message=message if isinstance(message, str) else None,
                stack=_exception_stack(span_rows),
            )
        )

    # ── compact 行：step.compaction_* 事件 ──────────────────────────────
    for position, (started_payload, terminal_type, terminal_payload) in enumerate(
        _compaction_cycles(events)
    ):
        steps.append(
            _compaction_step(
                request_id,
                started_payload,
                terminal_type,
                terminal_payload,
                str(position),
                started_at,
            )
        )

    steps.extend(_script_steps(request_id, events))

    order = {id(step): position for position, step in enumerate(steps)}
    steps.sort(
        key=lambda step: (
            step["t0"] if isinstance(step["t0"], float) else 0.0,
            KIND_PRIORITY.get(step["kind"], 99),
            order[id(step)],
        )
    )
    for position, step in enumerate(steps, start=1):
        step["n"] = position
    return steps


def build_trajectory_response(
    request: dict[str, Any],
    spans: list[dict[str, Any]],
    messages: Any,
    events: list[dict[str, Any]] | None = None,
    *, ledger: bool = False,
) -> dict[str, Any]:
    """``GET /api/requests/{id}/trajectory`` 的响应体。"""

    span_rows = [span for span in (spans or []) if isinstance(span, dict)]
    return {
        "steps": build_trajectory(request, span_rows, messages, events, ledger=ledger),
        "turn_count": TURN,
        "has_new_message_index": new_message_index(span_rows) is not None,
    }


__all__ = [
    "KIND_PRIORITY",
    "MODEL_FIELD_ARRAY_LIMIT",
    "MODEL_FIELD_STRING_LIMIT",
    "TURN",
    "build_trajectory",
    "build_trajectory_response",
    "limit_field",
    "new_message_index",
    "parse_json_value",
    "parse_messages",
    "tool_channel",
    "tool_status",
]
