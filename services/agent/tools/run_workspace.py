"""从固定工作区入口编译并运行一次 TypeScript。"""

from __future__ import annotations

from pydantic_ai import RunContext

from services.agent.contracts import DynamicCodeStatus
from services.agent.tools.deps import AgentDeps


async def run_workspace(ctx: RunContext[AgentDeps]) -> dict[str, object]:
    """编译并执行工作区配置入口（仅管理员，工作区与动态 JS 均需启用）。

    使用本次请求开始时确认稳定的源码快照。模型不能指定入口路径。编译失败时
    不会调用动态执行网关。
    """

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
        return {
            "ok": False,
            "status": "failed",
            "reason": compiled.reason,
            "compile_status": "failed",
            "run_status": "not_started",
            "diagnostics": list(compiled.diagnostics),
            "message": "工作区编译未成功，代码没有下发执行。",
        }

    outcome = await ctx.deps.dynamic_js.execute(
        ctx.deps.connection_id,
        ctx.deps.player_name,
        code=compiled.code,
        mode="function",
    )
    result = outcome.as_tool_result()
    result["compile_status"] = "succeeded"
    result["run_status"] = (
        "executed"
        if outcome.status is DynamicCodeStatus.EXECUTED
        else outcome.status.value
    )
    return result


__all__ = ["run_workspace"]
