"""所有写操作先落意图，再调用已有工具；无回执的意图本身就是未知状态。"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import ToolFailed
from pydantic_ai.toolsets import AbstractToolset, ToolsetTool, WrapperToolset

from services.agent.progress.store import ProgressRun, error, summary
from services.agent.tools.deps import AgentDeps

_FILES = {"write_file", "edit_file", "create_directory"}
_WORLD_READ = {
    "list_js_subscriptions", "list_js_deployments", "get_player_snapshot",
    "get_inventory_snapshot", "get_look_block", "find_entities",
}
_READS = _WORLD_READ | {
    "read_file", "file_info", "search_files", "list_directory", "find_files",
    "todo", "wiki_search", "wiki_get_page", "read_skill", "workspace_status",
    "workspace_lock", "workspace_unlock",
}
_WORLD = {
    "run_command", "execute_js", "subscribe_js", "unsubscribe_js", "put_js_deployment",
    "delete_js_deployment", "disable_js_deployment", "run_workspace",
}
_FILE_VERSION = re.compile(r"\[hash:([a-fA-F0-9]+)\]$")


def _intent(name: str, args: dict[str, Any]) -> dict[str, str]:
    # 区分相同工具的不同操作以防重放，不保存源码、命令文本或工具返回正文。
    key = json.dumps([name, args], ensure_ascii=False, sort_keys=True, default=str)
    target = args.get("path") or args.get("deployment_id") or args.get("subscription_id")
    return {
        "id": uuid4().hex, "tool": name, "state": "unknown",
        "target": summary(str(target or "")),
        "signature": hashlib.blake2s(key.encode()).hexdigest(),
    }


def _state(result: dict[str, Any]) -> str:
    status = result.get("status")
    if status == "unknown":
        return "unknown"
    if result.get("side_effects") == "partial" or status == "partial":
        return "partial"
    if result.get("ok") is True:
        return "acknowledged"
    if status in ("rejected", "denied", "not_executed", "disabled") or (
        result.get("run_status") == "not_started"
        or (result.get("execution_phase") == "not_started" and result.get("side_effects") == "none")
    ):
        return "not_sent"
    return "partial" if result.get("execution_phase") in ("started", "completed") else "unknown"


def _receipt(intent: dict[str, str], result: Any) -> dict[str, str]:
    op = intent.copy()
    if isinstance(result, dict):
        op["state"] = _state(result)
        for field in ("compile_status", "run_status", "execution_phase", "side_effects",
                      "status", "reason", "compile_hash"):
            if field in result and re.fullmatch(r"[\w.-]{1,128}", str(result[field])):
                op[field] = str(result[field])
    elif op["tool"] in _FILES and isinstance(result, str):
        op["state"] = "acknowledged"
        if match := _FILE_VERSION.search(result):
            op["version"] = match[1]
    return op


def _restriction(run: ProgressRun, op: dict[str, str]) -> str:
    if run.blocked:
        return run.blocked
    if run.query or (run.restored and not run.resume):
        return "未确认续做，本轮只读。"
    name = op["tool"]
    if name in _FILES and run.restored and any(
        old["target"] == op["target"] and old["tool"] in _FILES
        for old in run.task.operations
    ) and op["target"] not in run.reads:
        return "请重读同一路径，核实最新文件后再合并。"
    for old in run.task.operations:
        if old["state"] == "not_sent":
            continue
        unresolved = old["state"] in ("unknown", "partial")
        if unresolved and name in _WORLD and old["tool"] in _WORLD:
            return "仍有世界写入结果未知或部分生效。先只读核实，不得更换通道重放。"
        if (run.restored or unresolved) and old["signature"] == op["signature"]:
            return "已有相同操作的意图或回执，先核实效果，不重复执行。"
        if run.restored and name in _WORLD and old["tool"] in _WORLD and not (
            run.reads & _WORLD_READ
        ):
            return "请先只读核实当前世界和同键部署，仅补缺口。"
    return ""


async def _observe(run: ProgressRun, result: dict[str, Any]) -> None:
    data = result.get("data")
    schedules = data.get("schedules") if isinstance(data, dict) else None
    if not isinstance(schedules, list):
        return
    for op in run.task.pending():
        if not op["target"] or not op.get("turn_id") or op["tool"] not in (
            "execute_js", "run_workspace",
        ):
            continue
        for entry in schedules:
            if (
                isinstance(entry, dict)
                and entry.get("deployment_id") == op["target"]
                and entry.get("turn_id") == op["turn_id"]
                and entry.get("owner") == "player:" + run.scope[1]
                and type(entry.get("last_success_tick")) is int
                and not entry.get("error")
                and op["state"] == "unknown"
            ):
                await run.record({
                    **op, "state": "observed_running",
                    "last_success_tick": str(entry["last_success_tick"]),
                })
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
        metadata = getattr(getattr(tool, "tool_def", None), "metadata", None) or {}
        annotations = metadata.get("annotations") or {}
        if (
            name in _READS
            or (name == "run_workspace" and tool_args.get("check_only") is True)
            or (isinstance(annotations, dict) and annotations.get("readOnlyHint") is True)
        ):
            result = await super().call_tool(name, tool_args, ctx, tool)
            if name == "read_file":
                run.reads.add(summary(str(tool_args.get("path", ""))))
            if name in _WORLD_READ and isinstance(result, dict) and result.get("ok") is True:
                run.reads.add(name)
                if name == "list_js_subscriptions" and run.resume and not run.query:
                    await _observe(run, result)
            return result
        async with run.dispatch_lock:
            return await self._dispatch(run, name, tool_args, ctx, tool)

    async def _dispatch(
        self, run: ProgressRun, name: str, tool_args: dict[str, Any], ctx: RunContext[AgentDeps],
        tool: ToolsetTool[AgentDeps],
    ) -> Any:
        intent = _intent(name, tool_args)
        intent["turn_id"] = ctx.deps.request_id
        if message := _restriction(run, intent):
            return error(message)
        saved = await run.record(intent)
        if not saved["ok"]:
            return saved
        notify = ctx.deps.before_world_write if name in _WORLD else None
        if notify:
            await notify(name)
        try:
            result = await super().call_tool(name, tool_args, ctx, tool)
        except (ToolFailed, ModelRetry):
            if name in _FILES:
                await run.record({**intent, "state": "not_sent"})
            raise
        receipt = _receipt(intent, result)
        saved = await run.record(receipt)
        if not saved["ok"]:
            return error("操作可能已生效，回执未能保存；请先只读核实，不要重试。")
        state = receipt["state"]
        if notify:
            if state in ("partial", "unknown"):
                await notify(state)
            elif state == "not_sent":
                await notify("failed")
            elif receipt.get("execution_phase") == "registered":
                await notify("scheduled")
        return result


@dataclass
class ProgressCapability(AbstractCapability[AgentDeps]):
    def get_wrapper_toolset(
        self, toolset: AbstractToolset[AgentDeps],
    ) -> AbstractToolset[AgentDeps]:
        return ProgressGuard(wrapped=toolset)
