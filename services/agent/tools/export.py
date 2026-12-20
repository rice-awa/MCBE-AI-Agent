"""管理员工作区导出工具。

工具只通过 ``AgentDeps.export_service`` 调用宿主侧导出业务；玩家身份来自
``AgentDeps``，模型不能指定其他玩家或其他目录。开关、管理员校验、写锁、编译、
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

_MODES = frozenset({"runtime", "dev"})


def _rejected(reason: ExportErrorCode, message: str) -> dict[str, object]:
    return ExportOutcome.rejected(reason, message).as_tool_result()


async def export_workspace(
    ctx: RunContext[AgentDeps],
    mode: str = "runtime",
    name: str = "",
    description: str = "",
) -> dict[str, object]:
    """把当前世界工作区导出为独立 addon（仅管理员）。

    输入固定是当前工作区根目录，不能指定其他路径。调用前先阅读工作区的实际代码
    （入口与相关 ``.ts``），再根据代码的真实功能生成 ``name`` 与 ``description``。

    Args:
        mode: ``runtime``（默认）生成可直接导入的 ``.mcaddon``，同时保留解包后的
            ``behavior_packs`` 与 ``resource_packs``（互相依赖，一起生效）；工作区可用
            ``@minecraft/server`` 与 ``@minecraft/server-ui`` 写 UI。``dev`` 产出
            可继续本地开发的 ts-starter 工程（含 package.json / tsconfig.json /
            双包骨架与源码）。``dev`` 在 host 未安装 esbuild 时仍会成功，但
            ``warnings`` 会说明未做编译校验。
        name: 导出包的显示名。应基于工作区代码的真实功能，简洁具体；不要用
            “My Addon”“导出包”这类泛化名称。建议不超过 48 字符，留空则使用
            默认包名。
        description: 一句话描述，同样应基于代码的真实功能。建议不超过 200
            字符，留空则使用默认描述。

    结果包含 ``ok``、``status``、``reason``、``export_dir``、``file_count``、
    ``bytes``、``compile_hash`` 与 ``warnings``；编译失败时附带 ``diagnostics``。
    ``runtime`` 成功时另返回 ``mcaddon_path``，优先将此文件路径提供给玩家。
    ``status`` 不是 ``exported`` 时不要声称导出成功。
    """

    service = getattr(ctx.deps, "export_service", None)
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
        lease_token=ctx.deps.workspace_lease_token,
        request_id=ctx.deps.request_id,
    )
    return outcome.as_tool_result()


__all__ = ["export_workspace"]
