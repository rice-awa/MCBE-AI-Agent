"""从固定工作区入口编译并运行或部署一次 TypeScript。"""

from __future__ import annotations

import hashlib
import re
from typing import Literal
from uuid import uuid4

from pydantic_ai import RunContext

from services.agent.contracts import DynamicCodeOutcome, DynamicCodeStatus
from services.agent.tools.deps import AgentDeps
from services.agent.workspace_maps import WorkspaceCode

_DEPLOYMENT_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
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
    if normalized_id is not None and not _DEPLOYMENT_ID.fullmatch(normalized_id):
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
        result["message"] = (
            "工作区工程已保存到世界并注册为持久部署；世界重载后会恢复，"
            "但尚未验证首拍、触发或实际效果。请用 list_js_deployments 核对版本、"
            "运行实例和最近成功刻。"
        )
    elif outcome.status is DynamicCodeStatus.UNKNOWN:
        result["persistent"] = "unknown"
        result["restore_on_reload"] = "unknown"
        result["ok"] = False
        result["execution_phase"] = "unknown"
        result["side_effects"] = "possible"
        result["message"] = (
            "持久化结果未知，可能已保存到世界，也可能只留下部分状态。"
            f"请先用 list_js_deployments 核对 deployment_id={deployment_id} 的版本与状态，"
            "不要直接重放。"
        )
    else:
        result["persistent"] = False
        result["restore_on_reload"] = False
        if not result.get("message"):
            result["message"] = "持久化未完成，旧版本保持不变。"
    return result


async def run_workspace(
    ctx: RunContext[AgentDeps],
    check_only: bool = False,
    deployment_id: str | None = None,
    lifecycle: Literal["temporary", "schedule", "persistent"] | None = None,
) -> dict[str, object]:
    """编译并执行工作区配置入口（仅管理员，工作区与动态 JS 均需启用）。

    默认（省略 lifecycle）保持原行为：不带 deployment_id 是仅本轮有效的临时执行，
    带 deployment_id 是本人跨轮 schedule（用 list_js_subscriptions 核查）。
    只有显式 lifecycle="persistent" 且提供合法 deployment_id 才保存为世界部署，
    世界重载后无需 Host 或玩家即可恢复（用 list_js_deployments 核查）。
    check_only 只做编译与准入预检，不发送脚本、不写世界、不分配版本。
    执行或部署回执不代表已验证游戏效果。
    """

    effective, normalized_id, error = _normalize_lifecycle(lifecycle, deployment_id)
    if error is not None:
        return _rejected(
            error,
            "生命周期参数不合法：temporary 不能带 deployment_id；"
            "schedule/persistent 必须带 1-128 位字母、数字、下划线或连字符的 deployment_id。",
            lifecycle,
        )
    if effective == "persistent" and getattr(ctx.deps, "workspace_persist_allowed", None) is False:
        return _rejected(
            "PERSISTENCE_DISABLED",
            "持久部署能力未启用（put_js_deployment 工具被禁用），不能保存工作区工程到世界。",
            effective,
        )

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
        put = getattr(ctx.deps.dynamic_js, "put_workspace_deployment", None)
        if callable(put):
            outcome = await put(
                ctx.deps.connection_id,
                ctx.deps.player_name,
                deployment_id=normalized_id,
                code=code,
                request_id=ctx.deps.request_id,
            )
        else:
            outcome = await ctx.deps.dynamic_js.put_deployment(
                ctx.deps.connection_id,
                ctx.deps.player_name,
                deployment_id=normalized_id,
                signal="",
                code=code,
                request_id=ctx.deps.request_id,
                kind="workspace",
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
        if outcome.status is DynamicCodeStatus.EXECUTED and result.get("ok") is True:
            result["message"] = (
                "已登记为本人跨轮 schedule；它不是世界持久部署，Host 不在线或世界重载后不会自动恢复。"
                "请用 list_js_subscriptions 核对运行实例和最近成功刻。"
            )
        else:
            result["message"] = (
                "跨轮 schedule 未确认登记成功；它不是世界持久部署。"
                "请用 list_js_subscriptions 核对，不要声称会随世界重载恢复。"
            )
    else:
        result["target"] = "temporary"
        if outcome.status is DynamicCodeStatus.EXECUTED and result.get("ok") is True:
            result["message"] = "本轮临时执行已开始；不是世界持久部署，轮次结束会清理。"
        else:
            result["message"] = "本轮临时执行未确认成功；它不是世界持久部署，也不会写入世界。"
    return result


__all__ = ["run_workspace"]
