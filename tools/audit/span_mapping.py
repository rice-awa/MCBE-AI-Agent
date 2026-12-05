"""把 OpenTelemetry ``ReadableSpan`` 映射成审计记录。

Pydantic AI instrumentation 的 span 约定（2026 年，pydantic-ai 2.77）：

- ``invoke_agent <agent>``：每次 run 的根 span。属性含
  ``gen_ai.agent.call.id``（= 宿主 response_id）、``gen_ai.conversation.id``、
  ``metadata``（JSON，含 player_name）、``pydantic_ai.all_messages``、
  ``gen_ai.aggregated_usage.*``、``final_result``。
- ``chat <model>``：每次模型调用。属性含 ``gen_ai.provider.name``、
  ``gen_ai.request.model``、``gen_ai.input.messages``、``gen_ai.output.messages``、
  ``gen_ai.usage.*``。
- ``execute_tool <tool>``：工具调用。属性含 ``gen_ai.tool.*``。

映射层只依赖这些公开属性；缺失内容时降级为元数据，不抛异常。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.trace import StatusCode

from tools.audit.store import MAX_ATTRIBUTES_CHARS, MAX_TEXT_CHARS, safe_json, truncate

_IGNORED_SCOPE_PREFIXES = ("logfire",)


@dataclass(slots=True)
class MappedSpan:
    """一条 span 的存储记录，以及它带给请求行的字段。"""

    span: dict[str, Any]
    request_id: str | None
    request_fields: dict[str, Any]
    is_root: bool


def hex_id(value: int | None, width: int) -> str | None:
    if not value:
        return None
    return format(value, f"0{width}x")


def parse_json_value(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text or text[0] not in "[{":
        return value
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return value


def _attributes(span: ReadableSpan) -> dict[str, Any]:
    return dict(span.attributes or {})


def _status_name(span: ReadableSpan) -> str:
    try:
        return span.status.status_code.name
    except AttributeError:
        return "UNSET"


def _attribute_text(attrs: dict[str, Any], key: str) -> str | None:
    value = attrs.get(key)
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return safe_json(value, limit=MAX_TEXT_CHARS)


def _messages_from(attrs: dict[str, Any], *keys: str) -> list[Any] | None:
    for key in keys:
        parsed = parse_json_value(attrs.get(key))
        if isinstance(parsed, list):
            return parsed
    return None


def _parts(message: Any) -> list[Any]:
    if isinstance(message, dict):
        parts = message.get("parts")
        if isinstance(parts, list):
            return parts
    return []


def _text_of(part: Any) -> str | None:
    if not isinstance(part, dict):
        return None
    if part.get("type") == "text" and isinstance(part.get("content"), str):
        return part["content"]
    return None


def last_user_text(messages: list[Any] | None) -> str | None:
    if not messages:
        return None
    for message in reversed(messages):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        for part in reversed(_parts(message)):
            text = _text_of(part)
            if text:
                return text
    return None


def _system_prompt(attrs: dict[str, Any]) -> str | None:
    instructions = parse_json_value(attrs.get("gen_ai.system_instructions"))
    texts: list[str] = []
    if isinstance(instructions, list):
        for item in instructions:
            text = _text_of(item)
            if text:
                texts.append(text)
    elif isinstance(instructions, str):
        texts.append(instructions)
    if texts:
        return truncate("\n".join(texts), MAX_TEXT_CHARS)
    return None


def _usage(attrs: dict[str, Any], prefix: str) -> tuple[int | None, int | None]:
    def number(key: str) -> int | None:
        value = attrs.get(key)
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    return (
        number(f"{prefix}.input_tokens"),
        number(f"{prefix}.output_tokens"),
    )


def _exception(span: ReadableSpan) -> tuple[str | None, str | None]:
    for event in span.events or []:
        if getattr(event, "name", "") != "exception":
            continue
        event_attrs = dict(event.attributes or {})
        code = event_attrs.get("exception.type")
        message = event_attrs.get("exception.message")
        return (
            str(code) if code else None,
            truncate(str(message), 2_000) if message else None,
        )
    return None, None


def _metadata(attrs: dict[str, Any]) -> dict[str, Any]:
    metadata = parse_json_value(attrs.get("metadata"))
    return metadata if isinstance(metadata, dict) else {}


def _player(attrs: dict[str, Any]) -> str | None:
    metadata = _metadata(attrs)
    players = metadata.get("player_name") or metadata.get("player")
    return str(players) if players else None


def map_span(span: ReadableSpan) -> MappedSpan | None:
    """转换一条 span；Logfire 自身的配置 span 返回 ``None``。"""

    scope = span.instrumentation_scope
    scope_name = scope.name if scope else ""
    if any(scope_name.startswith(prefix) for prefix in _IGNORED_SCOPE_PREFIXES):
        return None

    attrs = _attributes(span)
    operation = attrs.get("gen_ai.operation.name")
    operation = str(operation) if operation else None
    call_id = attrs.get("gen_ai.agent.call.id")
    request_id = str(call_id) if call_id else None
    is_root = operation == "invoke_agent" or span.name.startswith("invoke_agent")

    start_ns = int(span.start_time or 0)
    end_ns = int(span.end_time or span.start_time or 0)
    trace_id = hex_id(span.context.trace_id, 32) or ""
    span_id = hex_id(span.context.span_id, 16) or ""
    parent_id = hex_id(span.parent.span_id, 16) if span.parent else None

    span_record: dict[str, Any] = {
        "trace_id": trace_id,
        "span_id": span_id,
        "request_id": request_id,
        "parent_id": parent_id,
        "name": span.name,
        "kind": span.kind.name if span.kind else "INTERNAL",
        "scope": scope_name,
        "operation": operation,
        "status": _status_name(span),
        "start_ns": start_ns,
        "end_ns": end_ns,
        "attributes_json": safe_json(attrs, limit=MAX_ATTRIBUTES_CHARS),
        "events_json": safe_json(
            [
                {
                    "name": event.name,
                    "attributes": dict(event.attributes or {}),
                    "timestamp": getattr(event, "timestamp", None),
                }
                for event in (span.events or [])
            ],
            limit=MAX_ATTRIBUTES_CHARS,
        ),
    }

    if request_id is None:
        return MappedSpan(
            span=span_record,
            request_id=None,
            request_fields={},
            is_root=False,
        )

    messages = _messages_from(
        attrs, "pydantic_ai.all_messages", "gen_ai.input.messages"
    )
    preview = last_user_text(messages)
    input_tokens, output_tokens = _usage(attrs, "gen_ai.aggregated_usage")
    if input_tokens is None:
        input_tokens, output_tokens = _usage(attrs, "gen_ai.usage")

    provider_instance = _metadata(attrs).get("provider_instance")
    fields: dict[str, Any] = {
        "trace_id": trace_id,
        "agent_call_id": request_id,
        "player": _player(attrs),
        "conversation": _attribute_text(attrs, "gen_ai.conversation.id"),
        "provider": (
            str(provider_instance)
            if provider_instance
            else _attribute_text(attrs, "gen_ai.provider.name")
            or _attribute_text(attrs, "gen_ai.system")
        ),
        "model": _attribute_text(attrs, "gen_ai.request.model")
        or _attribute_text(attrs, "gen_ai.response.model")
        or _attribute_text(attrs, "model_name"),
        "started_at": start_ns / 1_000_000_000,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "input_preview": truncate(preview, 1_000),
        "input_messages_json": safe_json(messages),
        "system_prompt": _system_prompt(attrs),
    }

    final_result = attrs.get("final_result")
    if final_result is not None:
        fields["output_text"] = truncate(str(final_result), MAX_TEXT_CHARS)

    if is_root:
        duration_ms = max(0.0, (end_ns - start_ns) / 1_000_000)
        status_name = _status_name(span)
        error_code, error_message = _exception(span)
        if status_name == StatusCode.ERROR.name:
            fields["status"] = "error"
            fields["error_code"] = error_code or "ERROR"
            fields["error_message"] = (
                error_message or span.status.description or "运行失败"
            )
        elif "final_result" in attrs:
            fields["status"] = "ok"
        else:
            fields["status"] = "incomplete"
            fields["error_code"] = "NO_RESULT"
            fields["error_message"] = error_message or "运行结束但没有最终结果"
        fields["ended_at"] = end_ns / 1_000_000_000
        fields["duration_ms"] = duration_ms
        fields["attributes_json"] = safe_json(attrs, limit=MAX_ATTRIBUTES_CHARS)

    # 空值不进入更新，避免子 span 把根 span 写入的字段清空。
    fields = {key: value for key, value in fields.items() if value is not None}
    return MappedSpan(
        span=span_record,
        request_id=request_id,
        request_fields=fields,
        is_root=is_root,
    )


__all__ = ["MappedSpan", "hex_id", "last_user_text", "map_span", "parse_json_value"]
