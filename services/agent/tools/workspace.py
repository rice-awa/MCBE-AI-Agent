"""工作区工具的入口参数与编译环境状态。"""

from typing import Annotated

from pydantic import BeforeValidator, Field
from pydantic_ai import RunContext

from services.agent.script_preflight import checker_status
from services.agent.tools.deps import AgentDeps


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


async def workspace_status(ctx: RunContext[AgentDeps]) -> dict[str, object]:
    """查看当前世界的工作区入口、类型检查和编译器可用性（仅管理员）。"""
    if not ctx.deps.is_admin:
        return {"ok": False, "status": "rejected", "message": "工作区工具仅管理员可用。"}
    runtime = ctx.deps.workspace_runtime
    if runtime is None:
        return {"ok": False, "status": "unavailable", "message": "本轮没有可用的工作区。"}
    return {
        "ok": True,
        "world_id": str(runtime.world_id) if runtime.world_id else None,
        "entry": runtime.entry,
        **checker_status(),
        "compiler_available": bool(runtime.compiler.path),
        "compiler_version": runtime.compiler.version,
        "compiler_error": runtime.compiler.error,
    }
