"""只读世界工具。

三个工具都只查询 ``AgentDeps.player_name`` 绑定的玩家，模型参数里没有可自由
选择的玩家名。世界能力不可用时返回结构化 ``unavailable``，不抛给模型。
"""

from __future__ import annotations

from pydantic_ai import RunContext

from services.agent.contracts import SnapshotStatus, WorldQueryOutcome
from services.agent.tools import AgentDeps


def _failed(player_name: str, message: str) -> WorldQueryOutcome:
    return WorldQueryOutcome(
        status=SnapshotStatus.FAILED,
        target=player_name,
        message=message,
    )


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


__all__ = ["find_entities", "get_inventory_snapshot", "get_look_block"]
