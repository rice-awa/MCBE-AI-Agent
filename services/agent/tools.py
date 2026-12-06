"""Agent 的世界工具。

内置 ``get_player_snapshot``：只读，玩家由宿主通过 ``AgentDeps`` 绑定，模型参数里没有
可自由选择的玩家名；返回值是结构化结果，不是预格式化文本。新增工具沿用同一契约：
宿主绑定身份、结构化结果、区分失败与结果未知。
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from pydantic_ai import RunContext

from config.settings import DEFAULT_COMMAND_DENYLIST
from services.agent.contracts import (
    PlayerSnapshotOutcome,
    SnapshotGateway,
    SnapshotStatus,
    WikiGateway,
    WorldGateway,
)


@dataclass(slots=True)
class AgentDeps:
    """一次 Agent 运行绑定的身份与世界能力。"""

    connection_id: UUID
    player_name: str
    snapshots: SnapshotGateway
    world: WorldGateway
    wiki: WikiGateway
    # Fail closed: a run path that forgets to inject settings still gets the
    # default denylist instead of an unrestricted command channel.
    command_denylist: tuple[str, ...] = DEFAULT_COMMAND_DENYLIST


async def get_player_snapshot(ctx: RunContext[AgentDeps]) -> dict[str, object]:
    """获取当前玩家本人的 Minecraft 世界快照（位置、维度、生命值、游戏模式等）。

    只在回答依赖玩家当前世界状态时调用。工具结果会给出 status、target、message
    与可选的 data；status 不是 ok 时必须如实说明，不要猜测缺失的数据。
    """

    try:
        outcome = await ctx.deps.snapshots.fetch_player_snapshot(
            ctx.deps.connection_id, ctx.deps.player_name
        )
    except Exception as exc:  # noqa: BLE001 - 世界能力不可用时转为结构化结果
        outcome = PlayerSnapshotOutcome(
            status=SnapshotStatus.UNKNOWN,
            target=ctx.deps.player_name,
            message=f"快照请求异常（{type(exc).__name__}），无法确认是否已执行。",
        )
    return outcome.as_tool_result()


__all__ = ["AgentDeps", "get_player_snapshot"]
