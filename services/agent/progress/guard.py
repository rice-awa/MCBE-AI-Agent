"""记录工具意图和实际回执；没有回执的操作保持未知。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import ToolFailed
from pydantic_ai.toolsets import AbstractToolset, ToolsetTool, WrapperToolset

from services.agent.dynamic_js.public import LIST_TOOLS
from services.agent.progress.store import ProgressRun, ScriptDispatch, summary
from services.agent.tool_feedback import ToolTiming
from services.agent.tools.deps import AgentDeps
from services.agent.tools.run_workspace import (
    prepare_workspace,
    validate_workspace_run,
)
from services.agent.workspace_maps import artifact_version

_FILES = {"write_file", "edit_file", "create_directory"}
_READS = {
    *LIST_TOOLS, "get_player_snapshot",
    "get_inventory_snapshot", "get_look_block", "find_entities",
    "read_file", "file_info", "search_files", "list_directory", "find_files",
    "todo", "wiki_search", "wiki_get_page", "read_skill", "workspace_status",
}
_WORLD = {
    "run_command", "execute_js", "subscribe_js", "unsubscribe_js", "put_js_deployment",
    "delete_js_deployment", "disable_js_deployment", "run_workspace",
}
_FILE_VERSION = re.compile(r"\[hash:([a-fA-F0-9]+)\]$")


def is_read_only(
    name: str, tool_args: dict[str, Any], tool: ToolsetTool[AgentDeps],
) -> bool:
    """不需要记录外部写入意图的查询与本地工具。"""
    metadata = getattr(getattr(tool, "tool_def", None), "metadata", None) or {}
    annotations = metadata.get("annotations") or {}
    return (
        name in _READS
        or (name == "run_workspace" and tool_args.get("check_only") is True)
        or (isinstance(annotations, dict) and annotations.get("readOnlyHint") is True)
    )


def _intent(name: str, args: dict[str, Any]) -> dict[str, str]:
    deployment_id = str(args.get("deployment_id") or "").strip()
    if name in ("subscribe_js", "unsubscribe_js"):
        target = summary(str(args.get("key") or ""), preserve_spacing=True)
    elif name in ("disable_js_deployment", "delete_js_deployment"):
        target = summary(f"{args.get('target', 'world')}/{deployment_id}", preserve_spacing=True)
    elif deployment_id:
        target = summary(deployment_id, preserve_spacing=True)
    else:
        target = summary(str(args.get("path") or args.get("entry") or ""))
    return {
        "id": uuid4().hex, "tool": name, "state": "unknown", "target": target,
        "signature": "",  # progress_v1 的旧读者按键取值，操作关联仅用 id。
    }


def _state(result: dict[str, Any], name: str) -> str:
    status = result.get("status")
    if status == "unknown":
        return "unknown"
    if result.get("side_effects") == "partial" or status == "partial":
        return "partial"
    if result.get("ok") is True:
        return "acknowledged"
    if name in _WORLD and name != "run_command" and result.get("remote_receipt") is True:
        return "partial" if result.get("side_effects") == "possible" else "failed"
    if name == "run_command":
        if status == "unavailable":
            return "not_sent"
        if status == "failed":
            return "partial" if result.get("success_count") else "failed"
    if result.get("reason") == "FILE_CHANGED":
        return "not_sent"
    if status in ("rejected", "denied", "not_executed", "disabled") or (
        result.get("run_status") == "not_started"
        or (result.get("execution_phase") == "not_started" and result.get("side_effects") == "none")
    ):
        return "not_sent"
    return "partial" if result.get("execution_phase") in (
        "running", "started", "completed"
    ) else "unknown"


def _receipt(intent: dict[str, str], result: Any) -> dict[str, str]:
    op = intent.copy()
    if isinstance(result, dict):
        op["state"] = _state(result, op["tool"])
        for field in ("compile_status", "run_status", "execution_phase", "side_effects",
                      "status", "reason", "compile_hash"):
            if field in result and re.fullmatch(r"[\w.-]{1,128}", str(result[field])):
                op[field] = str(result[field])
        if op["tool"] in _FILES and result.get("status") == "draft_saved":
            result = result["result"]
    if op["tool"] in _FILES and isinstance(result, str):
        op["state"] = "acknowledged"
        if match := _FILE_VERSION.search(result):
            op["version"] = match[1]
    return op


async def _notify_execution(
    deps: AgentDeps, receipt: dict[str, str], timing: ToolTiming | None,
) -> None:
    notify = deps.notify_execution
    if notify is None or receipt["tool"] not in _WORLD:
        return
    # 业务失败的进度可为 partial；只有明确的业务失败回执才通知玩家。
    if receipt.get("reason") == "BUSINESS_FAILED":
        await notify("failed")
    elif receipt.get("execution_phase") == "registered" and receipt["state"] == "acknowledged":
        await notify("scheduled")
    else:
        return
    if timing:
        timing.mark("notify")


async def _observe(run: ProgressRun, result: dict[str, Any]) -> None:
    if not run.can_access():
        return
    data = result.get("data")
    schedules = data.get("schedules") if isinstance(data, dict) else None
    if not isinstance(schedules, list):
        return
    for op in run.task.pending():
        if (
            op.get("exact_schedule") != "1" or not op.get("target") or not op.get("turn_id")
            or op["tool"] not in ("execute_js", "run_workspace")
        ):
            continue
        for entry in schedules:
            if (
                isinstance(entry, dict)
                and entry.get("deployment_id") == op["target"]
                and entry.get("turn_id") == op["turn_id"]
                and op.get("execution_id")
                and entry.get("request_id") == op["execution_id"]
                and entry.get("status") == "running"
                and entry.get("kind") == "every"
                and entry.get("owner") == "player:" + run.scope[1]
                and type(entry.get("last_success_tick")) is int
                and not entry.get("error")
                and op["state"] == "unknown"
            ):
                await run.try_record({
                    **op, "state": "observed_running",
                    "last_success_tick": str(entry["last_success_tick"]),
                }, "observation")
                break


@dataclass
class ProgressGuard(WrapperToolset[AgentDeps]):
    async def call_tool(
        self, name: str, tool_args: dict[str, Any], ctx: RunContext[AgentDeps],
        tool: ToolsetTool[AgentDeps],
    ) -> Any:
        run = ctx.deps.progress
        if run is None:
            return await super().call_tool(name, tool_args, ctx, tool)
        if is_read_only(name, tool_args, tool):
            result = await super().call_tool(name, tool_args, ctx, tool)
            if name in ("list_js_subscriptions", "list_js_runtime") and isinstance(result, dict):
                report = result
                if name == "list_js_runtime":
                    report = result.get("data", {}).get("schedule")
                if report and report.get("ok") is True:
                    async with run.dispatch_lock:
                        await _observe(run, report)
            return result
        timing = ctx.deps.tool_timings.get(ctx.tool_call_id or "")
        if timing:
            timing.mark("dispatch")
        async with run.dispatch_lock:
            if timing:
                timing.mark("lock_wait")
            try:
                return await self._dispatch(run, name, tool_args, ctx, tool, timing)
            finally:
                run.dispatch = None

    async def _dispatch(
        self, run: ProgressRun, name: str, tool_args: dict[str, Any], ctx: RunContext[AgentDeps],
        tool: ToolsetTool[AgentDeps],
        timing: ToolTiming | None,
    ) -> Any:
        intent = _intent(name, tool_args)
        intent["turn_id"] = ctx.deps.request_id
        code = None
        schedule_id = None
        if name == "execute_js":
            schedule_id = str(tool_args.get("deployment_id") or "").strip()
        elif name == "run_workspace":
            validated = validate_workspace_run(
                ctx, tool_args.get("lifecycle"), tool_args.get("deployment_id"),
                check_only=tool_args.get("check_only", False), entry=tool_args.get("entry"),
            )
            if isinstance(validated, dict):
                receipt = _receipt(intent, validated)
                await run.try_record(receipt, "preflight")
                return validated
            lifecycle, deployment_id = validated
            if lifecycle == "schedule":
                schedule_id = deployment_id
            prepared = await prepare_workspace(
                ctx, tool_args.get("entry"), lifecycle=lifecycle, publish=True,
            )
            if timing:
                timing.mark("preflight")
            if isinstance(prepared, dict):
                await run.try_record(_receipt(intent, prepared), "preflight")
                return prepared
            code = prepared
            intent["compile_hash"] = artifact_version(code)
        if name in ("execute_js", "run_workspace"):
            # 旧摘要可能折叠空格或经过脱敏；仅标记无损的个人调度目标。
            if schedule_id and intent["target"] == schedule_id:
                intent["exact_schedule"] = "1"
            intent["execution_id"] = intent["id"]
            run.dispatch = ScriptDispatch(intent["id"], code)
        await run.try_record(intent, "intent")
        if timing:
            timing.mark("intent")
        try:
            result = await super().call_tool(name, tool_args, ctx, tool)
        except (ToolFailed, ModelRetry):
            if name in _FILES:
                await run.try_record({**intent, "state": "not_sent"}, "receipt")
            raise
        if timing:
            timing.mark("tool_return")
        receipt = _receipt(intent, result)
        await run.try_record(receipt, "receipt")
        if timing:
            timing.mark("receipt")
        await _notify_execution(ctx.deps, receipt, timing)
        return result


@dataclass
class ProgressCapability(AbstractCapability[AgentDeps]):
    def get_wrapper_toolset(
        self, toolset: AbstractToolset[AgentDeps],
    ) -> AbstractToolset[AgentDeps]:
        return ProgressGuard(wrapped=toolset)
