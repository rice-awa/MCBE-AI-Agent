"""从选定的工作区入口编译并运行或部署一次 TypeScript。"""

from __future__ import annotations

from typing import Literal
from uuid import uuid4

from pydantic_ai import RunContext

from services.agent.contracts import DynamicCodeOutcome, DynamicCodeStatus
from services.agent.dynamic_js.access import script_rejection
from services.agent.dynamic_js.guards import WORLD_DEPLOYMENT_ID
from services.agent.export.compiler import workspace_entry
from services.agent.tools.deps import AgentDeps
from services.agent.tools.workspace import WorkspaceEntry
from services.agent.workspace_files import WorkspacePermissionDenied, require_workspace
from services.agent.workspace_maps import WorkspaceCode, artifact_version

_LIFECYCLES = frozenset({"temporary", "schedule", "persistent"})


def _require_run(deps: AgentDeps, lifecycle: str, publish: bool) -> None:
    if not publish:
        require_workspace(deps.allows)
        return
    if rejection := script_rejection(
        "run_workspace", deps.allows, deps.tool_enabled, deploy=lifecycle == "persistent",
    ):
        raise WorkspacePermissionDenied(rejection.message)


def _blocked(deps: AgentDeps, reason: str, message: str, lifecycle: object) -> dict[str, object]:
    if deps.workspace_draft:
        deps.workspace_draft.block_auto_publish(message)
    return _rejected(reason, message, lifecycle)


async def prepare_workspace(
    ctx: RunContext[AgentDeps], entry: str | None, *, lifecycle: str, publish: bool,
) -> str | dict[str, object]:
    """进度预编译与直接执行共用同一发布门禁。"""
    deps = ctx.deps
    workspace = deps.workspace_runtime
    if workspace is None:
        result = _blocked(deps, "WORKSPACE_DISABLED", "工作区运行未启用。", lifecycle)
        result["status"] = "unavailable"
        return result

    def check() -> None:
        _require_run(deps, lifecycle, publish)

    try:
        check()
        compiled = await workspace.compile_execution_target(
            entry, draft=deps.workspace_draft, publish=publish, check=check,
        )
    except WorkspacePermissionDenied as exc:
        return _blocked(deps, exc.reason, str(exc), lifecycle)
    if compiled.code is None:
        if compiled.reason == "FILE_CHANGED":
            return {k: compiled.preflight[k] for k in ("ok", "reason", "path")}
        rejected = compiled.reason in {"GUARD_REJECTED", "SIZE_EXCEEDED"}
        return {
            "ok": False,
            "status": "rejected" if rejected else "failed",
            "reason": compiled.reason,
            "compile_status": "succeeded" if rejected else "failed",
            "preflight_status": "failed",
            "execution_phase": "not_started",
            "side_effects": "none",
            "run_status": "not_started",
            **compiled.preflight,
            "diagnostics": list(compiled.diagnostics),
        }

    return compiled.code


def _rejected(reason: str, message: str, lifecycle: object = None) -> dict[str, object]:
    result: dict[str, object] = {
        "ok": False,
        "status": "rejected",
        "reason": reason,
        "source_published": False,
        "compile_ms": None,
        "compile_status": "not_started",
        "run_status": "not_started",
        "execution_phase": "not_started",
        "side_effects": "none",
        "persistent": False,
        "restore_on_reload": False,
        "effect_verified": False,
        "message": message,
    }
    if isinstance(lifecycle, str) and lifecycle in _LIFECYCLES:
        result["lifecycle"] = lifecycle
    return result


def _normalize_lifecycle(
    lifecycle: str | None, deployment_id: str | None,
) -> tuple[str | None, str | None, str | None]:
    """返回 ``(effective, normalized_id, error_reason)``。"""

    if lifecycle is not None:
        if not isinstance(lifecycle, str) or lifecycle.strip().lower() not in _LIFECYCLES:
            return None, None, "INVALID_PARAMS"
        lifecycle = lifecycle.strip().lower()
    normalized_id = deployment_id.strip() if isinstance(deployment_id, str) else None
    if deployment_id is not None and not normalized_id:
        return None, None, "INVALID_DEPLOYMENT_ID"
    if normalized_id is not None and (len(normalized_id) > 128 or (
        lifecycle == "persistent" and not WORLD_DEPLOYMENT_ID.fullmatch(normalized_id)
    )):
        return None, None, "INVALID_DEPLOYMENT_ID"
    if lifecycle is None:
        effective = "schedule" if normalized_id is not None else "temporary"
    else:
        effective = lifecycle
    if effective == "temporary" and normalized_id is not None:
        return None, None, "INVALID_PARAMS"
    if effective in {"schedule", "persistent"} and normalized_id is None:
        return None, None, "DEPLOYMENT_ID_REQUIRED" if effective == "persistent" else "INVALID_PARAMS"
    return effective, normalized_id, None


def validate_workspace_run(
    ctx: RunContext[AgentDeps], lifecycle: str | None, deployment_id: str | None,
    *, check_only: bool, entry: str | None,
) -> tuple[str, str | None] | dict[str, object]:
    """编译前校验生命周期与持久化权限，返回规范化参数或拒绝回执。"""

    deps = ctx.deps
    if not isinstance(check_only, bool):
        return _blocked(deps, "INVALID_PARAMS", "check_only 必须为布尔值。", lifecycle)
    if entry is not None and (not isinstance(entry, str) or workspace_entry(entry) is None):
        return _blocked(deps, "INVALID_ENTRY", "入口必须是工作区内的脚本相对路径。", lifecycle)
    effective, normalized_id, error = _normalize_lifecycle(lifecycle, deployment_id)
    if error is not None:
        return _blocked(
            deps, error,
            "生命周期参数不合法：temporary 不能带 deployment_id；"
            "schedule/persistent 必须带 1–128 字符的 deployment_id；仅 persistent 限 ASCII 字母、数字、下划线和连字符，例如 fireworks-1。",
            lifecycle,
        )
    if not deps.tool_enabled("run_workspace"):
        return _blocked(deps, "DISABLED", "run_workspace 工具被禁用。", effective)
    if not check_only and effective == "persistent" and (
        deps.workspace_persist_allowed is False or not deps.tool_enabled("put_js_deployment")
    ):
        return _blocked(
            deps, "PERSISTENCE_DISABLED",
            "持久部署能力未启用（put_js_deployment 工具被禁用），不能保存工作区工程到世界。",
            effective,
        )

    assert effective is not None
    return effective, normalized_id


def _deployment_counts(data: dict[str, object], runtime: object) -> dict[str, object]:
    source = runtime if isinstance(runtime, dict) else {}

    def pick(key: str) -> object:
        value = data.get(key)
        if value is None:
            value = source.get(key)
        return value

    return {
        "version": pick("version"),
        "instance_id": pick("instance_id"),
        "listeners": pick("listeners"),
        "active_tasks": pick("active_tasks"),
        "last_success_tick": pick("last_success_tick"),
    }


def _persistent_result(
    outcome: DynamicCodeOutcome, deployment_id: str, checked: dict[str, object],
) -> dict[str, object]:
    result = outcome.as_tool_result()
    result.update(checked)
    result["run_status"] = outcome.status.value
    data = outcome.data if isinstance(outcome.data, dict) else {}
    runtime = data.get("runtime")
    counts = _deployment_counts(data, runtime)
    result["lifecycle"] = "persistent"
    result["target"] = "world"
    result["kind"] = "workspace"
    result["deployment_id"] = deployment_id
    if isinstance(runtime, dict):
        result["runtime"] = runtime
    result.update(counts)
    if outcome.status is DynamicCodeStatus.EXECUTED and result.get("ok") is True:
        result["persistent"] = True
        result["restore_on_reload"] = True
        result["execution_phase"] = "persisted"
        result["side_effects"] = "deployment_state"
        result["trigger_verified"] = False
    else:
        saved = data.get("persisted", "unknown" if outcome.status is DynamicCodeStatus.UNKNOWN else False)
        result["persistent"] = saved
        result["restore_on_reload"] = saved
        message = outcome.message or outcome.reason
        if checked.get("source_published") is True:
            message = "源码已保存。" + message
        if saved is True:
            message += " 新版本已保存。"
        elif saved is False:
            if outcome.execution_phase == "completed":
                message += "入口已执行，可能已修改世界，新版本未保存。请先核查现场。"
            elif outcome.reason == "STORAGE_BUDGET_EXCEEDED":
                message += "新版本未启动、未保存。请先查看世界部署列表。"
            else:
                message += " 本次发布未保存新版本。"
            if data.get("previous_verified") is True:
                message += " 旧存储值已回读确认。"
        result["message"] = message.strip()
    return result


async def run_workspace(
    ctx: RunContext[AgentDeps],
    check_only: bool = False,
    deployment_id: str | None = None,
    lifecycle: Literal["temporary", "schedule", "persistent"] | None = None,
    entry: WorkspaceEntry = None,
) -> dict[str, object]:
    """预检或运行工作区入口（需启用工作区和动态 JS）。

    有世界部署权限时可显式传 lifecycle="persistent" 和稳定的 deployment_id（[A-Za-z0-9_-]{1,128}），
    重开世界后恢复。独立玩法或独立试玩用 entry 指定相对路径，如 players/A/snake.ts。
    省略 entry 运行主入口。更新同一作用域的整包时沿用整包的稳定 deployment_id。
    临时试玩用 schedule，本人跨轮调度在世界重载后不恢复。省略 lifecycle 时，带 ID 为
    schedule，不带 ID 仅本轮有效（temporary）。切换作用域时用运行列表核对旧实例，避免重复触发。
    check_only=true 仅预检草稿；运行会先发布源码，运行失败不回滚源码。运行回执不代表游戏效果已验证。
    """

    validated = validate_workspace_run(
        ctx, lifecycle, deployment_id, check_only=check_only, entry=entry,
    )
    if isinstance(validated, dict):
        return validated
    effective, normalized_id = validated
    run = ctx.deps.progress
    code = run.workspace_code if run and not check_only else None
    if not isinstance(code, WorkspaceCode):
        prepared = await prepare_workspace(ctx, entry, lifecycle=effective, publish=not check_only)
        if isinstance(prepared, dict):
            return prepared
        code = prepared

    checked: dict[str, object] = {
        **(code.preflight if isinstance(code, WorkspaceCode) else {}),
        "compile_status": "succeeded",
        "preflight_status": "succeeded",
        "code_bytes": len(code.encode("utf-8")),
        "compile_hash": artifact_version(code),
        "effect_verified": False,
    }
    # 进度写入、编译都可能跨过策略更新，缓存产物也不是授权凭据。
    try:
        _require_run(ctx.deps, effective, not check_only)
    except WorkspacePermissionDenied as exc:
        return {**_blocked(ctx.deps, exc.reason, str(exc), effective), **checked}
    if check_only:
        return {
            **checked,
            "ok": True,
            "status": "checked",
            "lifecycle": effective,
            "run_status": "not_started",
            "execution_phase": "not_started",
            "side_effects": "none",
            "persistent": False,
            "restore_on_reload": False,
        }

    if effective == "persistent":
        assert normalized_id is not None
        outcome = await ctx.deps.dynamic_js.put_workspace_deployment(
            ctx.deps.connection_id, ctx.deps.player_name, deployment_id=normalized_id,
            code=code, request_id=ctx.deps.request_id, execution_id=run.execution_id if run else "",
        )
        return _persistent_result(outcome, normalized_id, checked)

    outcome = await ctx.deps.dynamic_js.execute(
        ctx.deps.connection_id,
        ctx.deps.player_name,
        code=code,
        mode="function",
        turn_id=ctx.deps.request_id,
        command_allowed=ctx.deps.allows("mcai.command"),
        execution_id=(run.execution_id if run else "") or uuid4().hex,
        deployment_id=normalized_id,
    )
    result = outcome.as_tool_result()
    result.update(checked)
    result["run_status"] = outcome.status.value
    result["lifecycle"] = effective
    result["persistent"] = False
    result["restore_on_reload"] = False
    if effective == "schedule":
        result["target"] = "schedule"
        result["deployment_id"] = normalized_id
    else:
        result["target"] = "temporary"
    return result


__all__ = ["run_workspace"]
