"""从固定工作区入口编译并运行一次 TypeScript。"""

from __future__ import annotations

import hashlib
from uuid import uuid4

from pydantic_ai import RunContext

from services.agent.tools.deps import AgentDeps
from services.agent.workspace_maps import WorkspaceCode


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


async def run_workspace(
    ctx: RunContext[AgentDeps],
    check_only: bool = False,
    deployment_id: str | None = None,
) -> dict[str, object]:
    """编译并执行工作区配置入口（仅管理员，工作区与动态 JS 均需启用）。

    check_only 只做编译与准入预检，不发送脚本。执行时重新快照并预检实际发送的
    同一份产物。正式调度传入稳定的 deployment_id。执行回执不代表已验证游戏效果。
    """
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
            "run_status": "not_started",
            "execution_phase": "not_started",
            "side_effects": "none",
            "message": "编译与准入预检通过，未下发执行。",
        }

    outcome = await ctx.deps.dynamic_js.execute(
        ctx.deps.connection_id,
        ctx.deps.player_name,
        code=code,
        mode="function",
        turn_id=ctx.deps.request_id,
        execution_id=(run.execution_id if run else "") or uuid4().hex,
        **({"deployment_id": deployment_id} if deployment_id is not None else {}),
    )
    result = outcome.as_tool_result()
    result.update(checked)
    result["run_status"] = outcome.status.value
    return result


__all__ = ["run_workspace"]
