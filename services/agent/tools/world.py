"""只读世界工具。

四个工具都只查询 ``AgentDeps.player_name`` 绑定的玩家，模型参数里没有可自由选择的
玩家名；返回值是结构化结果，不是预格式化文本。``get_player_snapshot`` 走
``AgentDeps.snapshots``，其余三个走 ``AgentDeps.world``。世界能力不可用或请求异常时
返回结构化的失败 / 结果未知状态，不把异常抛给模型。
"""

from __future__ import annotations

from pydantic_ai import RunContext

from services.agent.contracts import (
    PlayerSnapshotOutcome,
    SnapshotStatus,
    WorldQueryOutcome,
)
from services.agent.tools.deps import AgentDeps


def _failed(player_name: str, message: str) -> WorldQueryOutcome:
    return WorldQueryOutcome(
        status=SnapshotStatus.FAILED,
        target=player_name,
        message=message,
    )


async def get_player_snapshot(ctx: RunContext[AgentDeps]) -> dict[str, object]:
    """获取当前玩家本人的 Minecraft 世界快照（位置、维度、生命值、游戏模式等）。

    只在回答依赖玩家当前世界状态时调用。工具结果会给出 status、target、可选的 message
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


async def get_look_block(
    ctx: RunContext[AgentDeps],
    max_distance: int = 8,
    include_liquid_blocks: bool = False,
    include_passable_blocks: bool = False,
) -> dict[str, object]:
    """获取当前玩家视线命中的方块。"""

    distance = max(1, min(max_distance, 32))
    try:
        outcome = await ctx.deps.world.fetch_look_block(
            ctx.deps.connection_id,
            ctx.deps.player_name,
            max_distance=distance,
            include_liquid_blocks=include_liquid_blocks,
            include_passable_blocks=include_passable_blocks,
        )
    except Exception as exc:  # noqa: BLE001 - 世界能力异常转为结构化结果
        outcome = _failed(
            ctx.deps.player_name,
            f"视线方块查询异常（{type(exc).__name__}）。",
        )
    return outcome.as_tool_result()


async def get_inventory_snapshot(ctx: RunContext[AgentDeps]) -> dict[str, object]:
    """获取当前玩家的背包快照。"""

    try:
        outcome = await ctx.deps.world.fetch_inventory(
            ctx.deps.connection_id, ctx.deps.player_name
        )
    except Exception as exc:  # noqa: BLE001
        outcome = _failed(
            ctx.deps.player_name,
            f"背包快照请求异常（{type(exc).__name__}）。",
        )
    return outcome.as_tool_result()


async def find_entities(
    ctx: RunContext[AgentDeps],
    entity_type: str,
    radius: int = 32,
) -> dict[str, object]:
    """以当前玩家为中心查询指定类型的实体。"""

    entity = entity_type.strip()
    if not entity:
        return WorldQueryOutcome(
            status=SnapshotStatus.NOT_EXECUTED,
            target=ctx.deps.player_name,
            message="entity_type 不能为空。",
        ).as_tool_result()

    distance = max(1, min(radius, 128))
    try:
        outcome = await ctx.deps.world.find_entities(
            ctx.deps.connection_id,
            ctx.deps.player_name,
            entity_type=entity,
            radius=distance,
        )
    except Exception as exc:  # noqa: BLE001
        outcome = _failed(
            ctx.deps.player_name,
            f"实体查询异常（{type(exc).__name__}）。",
        )
    return outcome.as_tool_result()


__all__ = [
    "find_entities",
    "get_inventory_snapshot",
    "get_look_block",
    "get_player_snapshot",
]
