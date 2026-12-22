"""脚本工具的模型视图与跨会话列表历史。"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from services.agent.script_feedback import Publication

LIST_TOOLS = ("list_js_deployments", "list_js_subscriptions")
ENTRY_FIELDS = ("key", "signal", "owner", "owner_only", "hits", "filtered", "successes", "failures",
                "async_tasks", "version", "last_trigger_tick")
SCHEDULE_FIELDS = ("deployment_id", "owner", "key", "kind", "status", "last_success_tick",
                   "completed", "total", "generation")


def public(row: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {k: row[k] for k in fields if k in row and not isinstance(row[k], (dict, list))}


def model_result(tool: str, receipt: dict[str, Any]) -> dict[str, Any]:
    """仅精简模型请求副本。不同层的同名字段可能代表不同状态。"""
    if tool == "run_workspace" and receipt.get("status") == "checked":
        checked = public(receipt, ("status", "code_bytes", "message"))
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
            "type_profile", "typecheck_status", "typecheck_ms", "typecheck_cold",
            "compile_status", "preflight_status", "compile_hash", "run_status",
        ):
            result.pop(key, None)
        if not result.get("diagnostics") and not result.get("truncated"):
            result.pop("diagnostics", None)
            result.pop("truncated", None)

    data = result.get("data")
    if isinstance(data, dict):
        if tool in LIST_TOOLS and result.get("ok") is True and result.get("status") == "executed":
            # 公开列表按历史白名单排序；私有实例、故障等只保留在当前轮。
            # hits 的含义已在工具说明中给出，无需重复附带网关的成功提示。
            if tool == "list_js_subscriptions" and data.get("instances") == []:
                data = {k: v for k, v in data.items() if k != "instances"}
            history = list_history(tool, result)
            if history.get("data") == data:
                return history
        # execute_js 回放用 data.execution_id 关联取消请求，只去掉同值的顶层副本。
        if tool == "execute_js" and "execution_id" in data and result.get("execution_id") == data["execution_id"]:
            result.pop("execution_id", None)
        # 列表的截断标记与总数一起保留，和跨轮历史使用相同路径。
        if tool == "list_js_subscriptions" and "truncated" in data:
            result.pop("truncated", None)
        details = {k: v for k, v in data.items() if k not in result or result[k] != v}
        # 工作区顶层标记属于预检诊断，data 中的同名标记属于游戏回执。
        if tool == "run_workspace" and data.get("truncated") is True and receipt.get("preflight_status") == "succeeded":
            details["truncated"] = True
        if details:
            result["data"] = details
        else:
            result.pop("data")
    return result


def public_deployments(result: dict[str, Any], owned: tuple[Publication, ...] = ()) -> dict[str, Any]:
    summary = public(result, ("schema", "storage_bytes", "size"))
    fields = ("deployment_id", "schema", "kind", "version", "signal", "enabled", "status",
              "updated_at", "runtime_status", "hits", "successes", "failures", "async_tasks",
              "last_trigger_tick", "listeners", "active_tasks", "completed", "last_success_tick",
              "task_failures", "event_failures")
    rows = []
    for raw in result.get("deployments", []):
        if not isinstance(raw, dict):
            continue
        row = public(raw, fields)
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
    summary["deployments"] = rows
    return summary


def list_history(tool: str, content: object) -> dict[str, Any]:
    if not isinstance(content, dict):
        return {}
    result = public(content, ("ok", "status", "value_type"))
    data = content.get("data")
    if not isinstance(data, dict):
        return result
    if tool == "list_js_deployments":
        if isinstance(data.get("deployments"), list):
            result["data"] = public_deployments(data)
    else:
        rows = public(data, ("size", "schedule_size", "truncated"))
        for key, fields in (("entries", ENTRY_FIELDS), ("schedules", SCHEDULE_FIELDS)):
            if isinstance(items := data.get(key), list):
                rows[key] = [public(item, fields) for item in items if isinstance(item, dict)]
        result["data"] = rows
    return result
