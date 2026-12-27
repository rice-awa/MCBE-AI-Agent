"""管理员工作区导出工具。

工具只通过 ``AgentDeps.export_service`` 调用宿主侧导出业务；玩家身份来自
``AgentDeps``，模型不能指定其他玩家或其他目录。开关、管理员校验、发布快照、编译、
产物落盘与审计都在 ``services/agent/export/service.py`` 完成。
"""

from __future__ import annotations

from pydantic_ai import RunContext

from services.agent.export.models import (
    ExportErrorCode,
    ExportOutcome,
    ExportStatus,
)
from services.agent.tools.deps import AgentDeps
from services.agent.tools.workspace import WorkspaceEntry

_MODES = frozenset({"runtime", "dev"})


def _rejected(reason: ExportErrorCode, message: str) -> dict[str, object]:
    return ExportOutcome.rejected(reason, message).as_tool_result()


async def export_workspace(
    ctx: RunContext[AgentDeps],
    mode: str = "runtime",
    name: str = "",
    description: str = "",
    entry: WorkspaceEntry = None,
) -> dict[str, object]:
    """一次导出工作区选定入口接入的全部玩法（仅管理员）。

    先读选定入口和相关源码，按实际功能命名。仅导出时不改入口、不运行玩法。
    以当前源码为准，未接入的内联脚本不会自动入包。

    Args:
        entry: 省略时按配置主入口导出整包。独立导出传相对路径，如 players/A/snake.ts。
        mode: ``runtime``（默认）生成一个可导入的 ``.mcaddon``，并保留互相依赖的
            行为包和资源包。明确要源码时用 ``dev`` 导出一套 ts-starter 工程；
            缺少 esbuild 时仍可导出源码，``warnings`` 会说明未做编译校验。
        name: 简洁具体的显示名，最多 48 字符，留空用默认包名。
        description: 一句话描述，最多 200 字符，留空用默认描述。

    仅 ``status=exported`` 表示成功。优先交付 ``mcaddon_path``，源码工程交付
    ``export_dir``。编译失败时查看 ``diagnostics``。
    """

    service = ctx.deps.export_service
    if service is None:
        return ExportOutcome(
            status=ExportStatus.DISABLED,
            reason=ExportErrorCode.DISABLED,
            message="工作区导出未启用。",
        ).as_tool_result()

    if not ctx.deps.is_admin:
        return _rejected(
            ExportErrorCode.NOT_ADMIN, "工作区导出仅管理员可用。"
        )

    normalized = mode.strip().lower() if isinstance(mode, str) else ""
    if normalized not in _MODES:
        return _rejected(
            ExportErrorCode.INVALID_PARAMS, "mode 只接受 runtime 或 dev。"
        )

    outcome = await service.export(
        connection_id=ctx.deps.connection_id,
        player_name=ctx.deps.player_name,
        is_admin=ctx.deps.is_admin,
        mode=normalized,
        name=name,
        description=description,
        entry=entry,
        draft=ctx.deps.workspace_draft,
    )
    return outcome.as_tool_result()


__all__ = ["export_workspace"]
