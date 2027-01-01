"""工作区工具的入口参数与编译环境状态。"""

from typing import Annotated

from pydantic import BeforeValidator, Field
from pydantic_ai import RunContext

from services.agent.contracts import DynamicCodeStatus
from services.agent.dynamic_js.public import public
from services.agent.script_preflight import checker_status
from services.agent.tools.deps import AgentDeps
from services.agent.workspace_files import WorkspacePermissionDenied, require_workspace
from services.agent.workspace_maps import artifact_version


def _validate_entry(value: object) -> object:
    if value is None:
        raise ValueError("entry 不接受 null；使用主入口时请省略 entry。")
    return value


# 省略时由宿主用 None 选择配置入口；显式参数在进度预编译前校验。
WorkspaceEntry = Annotated[
    str | None,
    BeforeValidator(_validate_entry, json_schema_input_type=str),
    Field(json_schema_extra=lambda schema: schema.pop("default", None)),
]


async def workspace_status(
    ctx: RunContext[AgentDeps], entry: WorkspaceEntry = None,
) -> dict[str, object]:
    """查看工作区主入口和编译环境。

    指定相对路径 entry 时预检当前草稿，不发布源码。有世界列表权限时核对同入口部署。
    source_changed 比较编译产物，源码文本变化可能不影响产物。null 表示无法判断。
    """
    def check() -> None:
        require_workspace(ctx.deps.allows)

    if not ctx.deps.tool_enabled("workspace_status"):
        return {"ok": False, "status": "disabled", "message": "workspace_status 工具被禁用。"}
    if not ctx.deps.allows("mcai.workspace"):
        return {"ok": False, "status": "rejected", "reason": "FORBIDDEN",
                "message": "需要 mcai.workspace。"}
    runtime = ctx.deps.workspace_runtime
    if runtime is None:
        return {"ok": False, "status": "unavailable", "message": "本轮没有可用的工作区。"}
    result: dict[str, object] = {
        "ok": True,
        "world_id": str(runtime.world_id) if runtime.world_id else None,
        "entry": runtime.entry,
        **checker_status(),
        "compiler_available": bool(runtime.compiler.path),
        "compiler_version": runtime.compiler.version,
        "compiler_error": runtime.compiler.error,
    }
    if entry is None:
        return result

    try:
        compiled = await runtime.compile_execution_target(
            entry, draft=ctx.deps.workspace_draft, publish=False, check=check,
        )
        check()
    except WorkspacePermissionDenied as exc:
        return {"ok": False, "status": "rejected", "reason": exc.reason, "message": str(exc)}
    result.update(source_changed=None, comparison="compile_hash")
    if compiled.code is None:
        result.update(ok=False, preflight_status="failed", reason=compiled.reason)
        result["entry"] = None if compiled.reason == "INVALID_ENTRY" else compiled.preflight["entry"]
        return result

    selected = compiled.preflight["entry"]
    local_hash = artifact_version(compiled.code)
    result.update(entry=selected, preflight_status="succeeded", compile_hash=local_hash)
    if not (
        ctx.deps.workspace_list_allowed and ctx.deps.tool_enabled("list_js_deployments")
        and ctx.deps.allows("mcai.workspace", "mcai.script")
    ):
        result["list_status"] = "disabled"
        return result

    listed = await ctx.deps.dynamic_js.list_deployments(
        ctx.deps.connection_id, ctx.deps.player_name, conversation_id=ctx.deps.conversation_id,
    )
    if not ctx.deps.allows("mcai.workspace", "mcai.script"):
        return {"ok": False, "status": "rejected", "reason": "FORBIDDEN",
                "message": "部署比对需要 mcai.workspace 和 mcai.script。"}
    result["list_status"] = listed.status.value
    if listed.status is not DynamicCodeStatus.EXECUTED:
        result.update(ok=False, reason=listed.reason)
        return result

    matches = []
    rows = (listed.data or {}).get("deployments")
    if isinstance(rows, list):
        for row in rows:
            if row.get("kind") != "workspace" or row.get("entry") != selected:
                continue
            deployment = public(row, (
                "deployment_id", "entry", "version", "compile_hash", "enabled", "status", "runtime_status",
            ))
            deployed_hash = deployment.get("compile_hash")
            deployment["source_changed"] = deployed_hash != local_hash if deployed_hash else None
            matches.append(deployment)
    result["deployments"] = matches
    if len(matches) == 1:
        result["source_changed"] = matches[0]["source_changed"]
    return result
