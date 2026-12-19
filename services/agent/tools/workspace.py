"""世界级工作区写锁工具。

三个工具只操作 ``AgentDeps.workspace_lock``；玩家身份来自 ``AgentDeps``。
写锁只在工作区功能开启时注册（``ToolManager`` 负责开关），这里仍做一次管理员与
可用性兜底，避免配置层被绕过时静默成功。
"""

from __future__ import annotations

from pydantic_ai import RunContext

from services.agent.script_preflight import checker_status
from services.agent.tools.deps import AgentDeps
from services.agent.workspace_lock import WorkspaceLock

_UNAVAILABLE = "工作区功能未启用。"
_NOT_ADMIN = "工作区工具仅管理员可用。"


def _lock_of(ctx: RunContext[AgentDeps]) -> tuple[WorkspaceLock | None, dict[str, object] | None]:
    """返回可用锁；不可用时给出结构化失败信封。"""

    if not ctx.deps.is_admin:
        return None, {
            "ok": False,
            "status": "rejected",
            "message": _NOT_ADMIN,
        }
    lock = ctx.deps.workspace_lock
    if lock is None:
        return None, {
            "ok": False,
            "status": "unavailable",
            "message": _UNAVAILABLE,
        }
    return lock, None


def _round_seconds(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


async def workspace_lock(ctx: RunContext[AgentDeps]) -> dict[str, object]:
    """获取或续期世界级工作区写锁（仅管理员）。

    同一时间只有一个玩家能写工作区。没有人持有时获取成功；自己已持有时续期；
    被其他玩家持有时立即返回持有人与剩余租约，不会阻塞等待。写完文件后调用
    ``workspace_unlock`` 释放。
    """

    lock, error = _lock_of(ctx)
    if error is not None:
        return error
    assert lock is not None
    player = ctx.deps.player_name
    result = await lock.acquire(
        player,
        ctx.deps.workspace_lease_token,
        request_id=ctx.deps.request_id,
    )
    if not result.acquired:
        holder = result.state.holder
        return {
            "ok": False,
            "status": "busy",
            "holder": holder,
            "generation": result.state.generation,
            "expires_in": _round_seconds(result.state.expires_in),
            "message": (
                f"工作区写锁由 {holder} 持有，剩余 "
                f"{_round_seconds(result.state.expires_in)} 秒。"
                "不要等待，先做只读工作或说明情况。"
                if holder else "本轮写锁已失效，请在下一轮重新申请。"
            ),
        }
    ctx.deps.workspace_lease_token = result.state.lease_token
    return {
        "ok": True,
        "status": "renewed" if result.renewed else "acquired",
        "holder": player,
        "generation": result.state.generation,
        "expires_in": _round_seconds(result.state.expires_in),
        "message": "已持有工作区写锁。" if result.renewed else "已获取工作区写锁。",
    }


async def workspace_unlock(ctx: RunContext[AgentDeps]) -> dict[str, object]:
    """释放世界级工作区写锁（仅管理员）。

    只能释放本轮持有的匹配租约；没有匹配租约时返回 ``not_held``。
    """

    lock, error = _lock_of(ctx)
    if error is not None:
        return error
    assert lock is not None
    released = await lock.release(
        ctx.deps.player_name,
        lease_token=ctx.deps.workspace_lease_token,
        request_id=ctx.deps.request_id,
    )
    if released:
        ctx.deps.workspace_lease_token = None
    state = await lock.status()
    return {
        "ok": True,
        "status": "released" if released else "not_held",
        "holder": state.holder,
        "message": (
            "工作区写锁已释放。" if released else
            f"工作区写锁由 {state.holder} 持有，本轮无权释放。" if state.held else
            "当前没有人持有工作区写锁。"
        ),
    }


async def workspace_status(ctx: RunContext[AgentDeps]) -> dict[str, object]:
    """开发前查看工作区入口、编译器准备情况和写锁状态（仅管理员）。

    返回是否被持有、持有人、剩余租约，以及本轮是否持有有效写锁。
    """

    lock, error = _lock_of(ctx)
    if error is not None:
        return error
    assert lock is not None
    state = await lock.status()
    runtime = ctx.deps.workspace_runtime
    return {
        "world_id": str(runtime.world_id) if runtime and runtime.world_id else None,
        "entry": runtime.entry if runtime else None,
        **checker_status(),
        "compiler_available": bool(runtime and runtime.compiler.path),
        "compiler_version": runtime.compiler.version if runtime else None,
        "compiler_error": runtime.compiler.error if runtime else None,
        "ok": True,
        "status": "held" if state.held else "free",
        "held": state.held,
        "holder": state.holder,
        "expires_in": _round_seconds(state.expires_in),
        "mine": state.matches(
            ctx.deps.player_name, ctx.deps.workspace_lease_token, ctx.deps.request_id
        ),
        "message": (
            f"工作区写锁由 {state.holder} 持有。"
            if state.held
            else "当前没有人持有工作区写锁。"
        ),
    }


__all__ = ["workspace_lock", "workspace_status", "workspace_unlock"]
