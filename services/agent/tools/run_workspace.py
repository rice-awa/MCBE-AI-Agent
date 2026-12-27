"""从固定工作区入口编译并运行或部署一次 TypeScript。"""

from __future__ import annotations

import hashlib
from typing import Literal
from uuid import uuid4

from pydantic_ai import RunContext

from services.agent.contracts import DynamicCodeOutcome, DynamicCodeStatus
from services.agent.dynamic_js.guards import WORLD_DEPLOYMENT_ID
from services.agent.tools.deps import AgentDeps
from services.agent.workspace_maps import WorkspaceCode

_LIFECYCLES = frozenset({"temporary", "schedule", "persistent"})


async def prepare_workspace(ctx: RunContext[AgentDeps]) -> str | dict[str, object]:
    """返回通过预检的固定产物或结构化失败；不触发世界写入。"""

    if not ctx.deps.is_admin:
        return {
            "ok": False,
            "status": "rejected",
            "reason": "NOT_ADMIN",
            "compile_status": "not_started",
            "run_status": "not_started",
            "message": "工作区运行仅管理员可用。",
        }
    workspace = ctx.deps.workspace_runtime
    if workspace is None or ctx.deps.workspace_lock is None:
        return {
            "ok": False,
            "status": "unavailable",
            "reason": "WORKSPACE_DISABLED",
            "compile_status": "not_started",
            "run_status": "not_started",
            "message": "工作区运行未启用。",
        }

    compiled = await workspace.compile_execution_target()
    if compiled.code is None:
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
            "diagnostics": list(compiled.diagnostics),
            "message": "工作区预检未通过，代码没有下发执行。",
            **compiled.preflight,
        }

    return compiled.code


def artifact_version(code: str) -> str:
    return hashlib.blake2s(code.encode("utf-8")).hexdigest()


def _rejected(reason: str, message: str, lifecycle: object = None) -> dict[str, object]:
    result: dict[str, object] = {
        "ok": False,
        "status": "rejected",
        "reason": reason,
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
) -> tuple[str, str | None] | dict[str, object]:
    """编译前校验生命周期与持久化权限，返回规范化参数或拒绝回执。"""

    effective, normalized_id, error = _normalize_lifecycle(lifecycle, deployment_id)
    if error is not None:
        return _rejected(
            error,
            "生命周期参数不合法：temporary 不能带 deployment_id；"
            "schedule/persistent 必须带 1–128 字符的 deployment_id；仅 persistent 限 ASCII 字母、数字、下划线和连字符，例如 fireworks-1。",
            lifecycle,
        )
    if effective == "persistent" and getattr(ctx.deps, "workspace_persist_allowed", None) is False:
        return _rejected(
            "PERSISTENCE_DISABLED",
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
        result["message"] = outcome.message or (
            "工作区工程已保存到世界并注册为持久部署；世界重载后会恢复，"
            "但尚未验证首拍、触发或实际效果。请用 list_js_deployments 核对版本、"
            "运行实例和最近成功刻。"
        )
    else:
        saved = data.get("persisted", "unknown" if outcome.status is DynamicCodeStatus.UNKNOWN else False)
        result["persistent"] = saved
        result["restore_on_reload"] = saved
        message = outcome.message or outcome.reason
        if outcome.status is DynamicCodeStatus.UNKNOWN or saved == "unknown":
            message += f" 结果未知；请先用 list_js_deployments 核对 {deployment_id} 的版本与执行 ID，不要直接重放。"
        elif saved is True:
            message += " 新版本已保存，但未确认运行；请用 list_js_deployments 核对。"
        else:
            message += " 本次发布未保存新版本。"
            if data.get("previous_verified") is True:
                message += " 旧存储值已回读确认。"
        if outcome.side_effects == "possible":
            message += " 入口可能已改动世界，勿盲目重试。"
        result["message"] = message.strip()
    return result


async def run_workspace(
    ctx: RunContext[AgentDeps],
    check_only: bool = False,
    deployment_id: str | None = None,
    lifecycle: Literal["temporary", "schedule", "persistent"] | None = None,
) -> dict[str, object]:
    """从工作区配置的主入口预检并运行整包（仅管理员，需启用工作区和动态 JS）。

    更新时在同一作用域沿用整包的稳定 deployment_id，不按玩法另起实例。整包会重新初始化。
    省略 lifecycle 时，不带 ID 仅本轮有效（temporary），带 ID 则为本人跨轮调度（schedule）。
    个人调度支持事件监听，同一玩家同 ID 成功登记后才替换旧版，世界重载后不恢复。
    用 list_js_subscriptions 核对。
    仅在明确要求离线或重开世界仍运行时才新建世界持久部署：传 lifecycle="persistent"
    和匹配 [A-Za-z0-9_-]{1,128} 的 ID。用 list_js_deployments 核对。
    check_only=true 仅预检，不下发、不写世界、不分配版本。运行回执不代表游戏效果已验证。
    """

    validated = validate_workspace_run(ctx, lifecycle, deployment_id)
    if isinstance(validated, dict):
        return validated
    effective, normalized_id = validated
    run = ctx.deps.progress
    code = run.workspace_code if run and not check_only else None
    if not isinstance(code, WorkspaceCode):
        prepared = await prepare_workspace(ctx)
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
            "message": (
                "编译与准入预检通过，未下发执行、未写入世界、未分配版本。"
            ),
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
        execution_id=(run.execution_id if run else "") or uuid4().hex,
        **({"deployment_id": normalized_id} if normalized_id is not None else {}),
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
        if outcome.execution_phase == "registered" and result["ok"]:
            note = "已登记为本人跨轮 schedule；请用 list_js_subscriptions 核对，周期任务还需确认首拍。"
        elif result["ok"]:
            note = ""  # 网关已说明入口完成、未替换旧版。
        else:
            note = "跨轮调度未确认；请用 list_js_subscriptions 核对，不要直接重放。"
        result["message"] = f"{outcome.message} {note}它不是世界持久部署。".strip()
    else:
        result["target"] = "temporary"
        note = "本轮临时资源在轮次结束会清理；这不撤销已经发生的世界改动。"
        result["message"] = f"{outcome.message} {note}".strip()
    return result


__all__ = ["run_workspace"]
