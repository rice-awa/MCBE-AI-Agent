"""脚本工具的模型视图与跨会话列表历史。"""
from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from services.agent.script_feedback import Publication

RUNTIME_LISTS = {"world": "list_js_deployments", "schedule": "list_js_subscriptions"}
LIST_TOOLS = (*RUNTIME_LISTS.values(), "list_js_runtime")
ENTRY_FIELDS = ("key", "signal", "owner", "owner_only", "hits", "filtered", "successes", "failures",
                "async_tasks", "version", "last_trigger_tick")
SCHEDULE_FIELDS = ("deployment_id", "owner", "key", "kind", "status", "last_success_tick",
                   "completed", "total", "generation")


def public(row: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {k: row[k] for k in fields if k in row and not isinstance(row[k], (dict, list))}


_TIMINGS = ("round_trip_ms", "queue_ms", "execution_ms", "transport_estimate_ms", "compile_ms", "typecheck_ms")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def _exact_float(text: str) -> float:
    number = float(text)
    if Decimal(text) != Decimal(str(number)):
        raise ValueError("precision loss")
    return number


def _fits_model_depth(value: Any, remaining: int = 128) -> bool:
    # 留出请求、消息和工具回执外壳的序列化深度；超深预览保留为原字符串。
    if not isinstance(value, (dict, list)):
        return True
    items = value.values() if isinstance(value, dict) else value
    return remaining > 0 and all(_fits_model_depth(item, remaining - 1) for item in items)


def _decode_preview(result: dict[str, Any]) -> None:
    preview = result.get("value_preview")
    kind = result.get("value_type")
    if not isinstance(preview, str) or kind not in ("array", "object") or "value" in result:
        return
    try:
        value = json.loads(preview, object_pairs_hook=_unique_object, parse_float=_exact_float)
        # 排除非有限数、孤立代理项等无法原样交给模型的值。
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, RecursionError, OverflowError, InvalidOperation):
        return
    if isinstance(value, list if kind == "array" else dict) and _fits_model_depth(value):
        result["value"] = value
        del result["value_type"], result["value_preview"]


def _execution_view(tool: str, result: dict[str, Any], data: dict[str, Any]) -> None:
    # 工作区顶层 truncated 只描述预检诊断，不描述脚本返回值。
    if not data.get("truncated") and (tool == "run_workspace" or not result.get("truncated")):
        _decode_preview(result)
    if result.get("status") != "executed" or result.get("ok") is not True:
        return
    if result.get("execution_phase") != "completed" or result.get("side_effects") not in ("possible", "none"):
        return
    signals = (
        "reason", "runtime", "schedules", "scheduled_count", "deployment_id", "instance_id",
        "active_tasks", "listeners", "persistent", "truncated", "diagnostics", "error",
        "partial", "active", "task_id", "progress",
    )
    for row in (result, data):
        if row.get("business_ok") is False or any(row.get(key) for key in signals):
            return
    if data.get("status") or data.get("ok") is False:
        return
    if "execution_id" in data and result.get("execution_id", data["execution_id"]) != data["execution_id"]:
        return
    result["status"] = "completed"
    for key in ("execution_phase", "side_effects", "ok", "execution_id"):
        result.pop(key, None)
    data.pop("execution_id", None)


def model_result(tool: str, receipt: dict[str, Any]) -> dict[str, Any]:
    """仅精简模型请求副本。不同层的同名字段可能代表不同状态。"""
    if tool == "list_js_runtime" and isinstance(reports := receipt.get("data"), dict):
        return {**receipt, "data": {
            scope: model_result(name, reports[scope])
            for scope, name in RUNTIME_LISTS.items() if scope in reports
        }}
    if tool == "run_workspace" and receipt.get("status") == "checked":
        checked = public(receipt, (
            "status", "code_bytes", "execution_phase", "side_effects", "entry", "source_published",
        ))
        if receipt.get("typecheck_status") == "unavailable":
            checked["typecheck_status"] = "unavailable"
        if receipt.get("diagnostics"):
            checked["diagnostics"] = receipt["diagnostics"]
        if receipt.get("truncated") is True:
            checked["truncated"] = True
        return checked

    result = receipt.copy()
    if not result.get("message"):
        result.pop("message", None)
    if tool == "run_workspace" and result.get("preflight_status") == "succeeded":
        for key in (
            "type_profile", "typecheck_cold",
            "compile_status", "preflight_status", "compile_hash", "run_status",
        ):
            result.pop(key, None)
        if result.get("typecheck_status") == "passed":
            result.pop("typecheck_status")
        if not result.get("diagnostics") and not result.get("truncated"):
            result.pop("diagnostics", None)
            result.pop("truncated", None)

    data = result.get("data")
    if isinstance(data, dict):
        data = data.copy()
    for key in _TIMINGS:
        result.pop(key, None)
        if isinstance(data, dict):
            data.pop(key, None)
    if tool in ("execute_js", "run_workspace", "put_js_deployment", "subscribe_js"):
        for row in (result, data):
            if isinstance(row, dict):
                row.pop("typecheck_reason", None)
                if result.get("status") == "executed" and result.get("ok") is True:
                    row.pop("effect_verified", None)
                    row.pop("trigger_verified", None)
    if tool in ("execute_js", "run_workspace") and (data is None or isinstance(data, dict)):
        data = data if isinstance(data, dict) else {}
        if tool == "execute_js" and data.get("deployment_id"):
            result["deployment_id"] = data["deployment_id"]
            result["lifecycle"] = "schedule"
        _execution_view(tool, result, data)
    if isinstance(data, dict):
        if tool in LIST_TOOLS and result.get("ok") is True and result.get("status") == "executed":
            result.pop("message", None)
            # 公开列表按历史白名单排序；私有实例、故障等只保留在当前轮。
            # hits 的含义已在工具说明中给出，无需重复附带网关的成功提示。
            if tool == "list_js_subscriptions" and data.get("instances") == []:
                data = {k: v for k, v in data.items() if k != "instances"}
            history = list_history(tool, result)
            if history.get("data") == data:
                return history
        # execute_js 回放用 data.execution_id 关联取消请求，只去掉同值的顶层副本。
        if tool in ("execute_js", "run_workspace") and "execution_id" in data and result.get("execution_id") == data["execution_id"]:
            result.pop("execution_id", None)
        # 列表的截断标记与总数一起保留，和跨轮历史使用相同路径。
        if tool == "list_js_subscriptions" and "truncated" in data:
            result.pop("truncated", None)
        details = {k: v for k, v in data.items() if k not in result or result[k] != v}
        # 工作区顶层标记属于预检诊断，data 中的同名标记属于游戏回执。
        if tool == "run_workspace" and data.get("truncated") is True:
            details["truncated"] = True
        if details:
            result["data"] = details
        else:
            result.pop("data", None)
    return result


WORLD_RUNTIME_FIELDS = (
    "target", "state", "listeners", "active_tasks", "completed", "last_success_tick",
    "task_failures", "event_failures", "errors_truncated",
)


def deployment_capacity(result: dict[str, Any]) -> dict[str, int]:
    """只传递 Addon 实测的逻辑字节数；动态属性总量和单项大小不参与推算。"""
    return {
        key: value for key in (
            "deployment_storage_bytes", "storage_limit_bytes", "storage_remaining_bytes",
            "storage_required_bytes", "storage_shortfall_bytes",
        ) if type(value := result.get(key)) is int and value >= 0
    }


def public_deployments(result: dict[str, Any], owned: tuple[Publication, ...] = ()) -> dict[str, Any]:
    summary = public(result, ("schema", "size"))
    summary.update(deployment_capacity(result))
    if type(total := result.get("storage_bytes")) is int and total >= 0:
        summary["storage_bytes"] = total
    fields = ("deployment_id", "schema", "kind", "version", "signal", "enabled", "status",
              "updated_at", "runtime_status", "hits", "successes", "failures", "async_tasks",
              "last_trigger_tick", "listeners", "active_tasks", "completed", "last_success_tick",
              "task_failures", "event_failures", "entry", "compile_hash", "storage_bytes")
    rows = []
    for raw in result.get("deployments", []):
        if not isinstance(raw, dict):
            continue
        row = public(raw, fields)
        # 重载失败的后缀可能来自其他玩家的异常正文。
        if str(row.get("runtime_status", "")).startswith("failed:"):
            row["runtime_status"] = "failed"
        for key in ("error", "last_error"):
            # A raw error message does not become public merely by being uppercase.
            if isinstance(value := raw.get(key), str) and value in {
                "ENTRY_FAILED", "ENTRY_TIMEOUT", "REQUEST_CLOSED", "STORAGE_INVALID",
                "STORAGE_WRITE_FAILED", "STORAGE_STATE_UNKNOWN", "GUARD_REJECTED", "INVALID_PARAMS",
                "REGISTRATION_FAILED", "HANDLER_RETURNED_FALSE", "HANDLER_THROW", "HANDLER_REJECTED",
            }:
                row[key] = value
        if isinstance(runtime := raw.get("runtime"), dict):
            row["runtime"] = public(runtime, WORLD_RUNTIME_FIELDS)
            for pub in owned:
                # Shared Addon summaries omit private IDs. Join only a verified
                # publication, never another revision that happens to share its name.
                if (pub.target == runtime.get("target") == "world" and pub.key == raw.get("deployment_id")
                        and type(raw.get("version")) is int and pub.version == raw["version"]
                        and pub.instance and pub.instance == runtime.get("instance_id")):
                    row["runtime"].update(execution_id=pub.execution, instance_id=pub.instance, version=pub.version)
                    break
        rows.append(row)
    summary["deployments"] = rows
    return summary


def list_history(tool: str, content: object) -> dict[str, Any]:
    if not isinstance(content, dict):
        return {}
    result = public(content, ("ok", "status", "value_type"))
    data = content.get("data")
    if not isinstance(data, dict):
        return result
    if tool == "list_js_runtime":
        result["data"] = {
            scope: list_history(name, data[scope])
            for scope, name in RUNTIME_LISTS.items() if scope in data
        }
    elif tool == "list_js_deployments":
        if isinstance(data.get("deployments"), list):
            result["data"] = public_deployments(data)
    else:
        rows = public(data, ("size", "schedule_size", "truncated"))
        for key, fields in (("entries", ENTRY_FIELDS), ("schedules", SCHEDULE_FIELDS)):
            if isinstance(items := data.get(key), list):
                rows[key] = [public(item, fields) for item in items if isinstance(item, dict)]
        result["data"] = rows
    return result
