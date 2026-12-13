"""管理员动态 JS 工具。

四个工具只通过 ``AgentDeps.dynamic_js`` 调用宿主能力；玩家身份来自
``AgentDeps``，模型参数里没有可自由选择的玩家名。执行与订阅的准入、开关、
管理员校验、guards 和审计都在 ``services/gateway/dynamic_code.py`` 完成。
"""

from __future__ import annotations

from pydantic_ai import RunContext

from services.agent.contracts import DeploymentTarget, DynamicCodeOutcome, DynamicCodeStatus
from services.agent.tools.deps import AgentDeps

_MODES = frozenset({"function", "expr"})


def _result(outcome: DynamicCodeOutcome) -> dict[str, object]:
    return outcome.as_tool_result()


def _not_executed(message: str, reason: str = "INVALID_PARAMS") -> dict[str, object]:
    return DynamicCodeOutcome(
        status=DynamicCodeStatus.REJECTED,
        reason=reason,
        message=message,
    ).as_tool_result()


async def execute_js(
    ctx: RunContext[AgentDeps],
    code: str,
    mode: str = "function",
    deployment_id: str | None = None,
) -> dict[str, object]:
    """执行一段 @minecraft/server JavaScript（仅管理员，一次性执行）。

    写代码前先用 ``read_skill`` 读取 dynamic-js Skill。已有与当前版本匹配的可靠示例
    可直接复用；只对不确定且会改变实现的 API 成员用 sapi-docs MCP 核对名称与签名。

    Args:
        code: 函数体代码。可用 ``world`` / ``system`` / ``ItemStack`` 等
            ``@minecraft/server`` 导出、``player``、``dimension`` 与 ``ctx``。
            用 ``return`` 返回结果，可 ``await``；不支持 ``import`` / ``export``、
            ``eval`` / ``Function``、``while`` / ``do`` 与 C 风格 ``for``，循环请用
            ``ctx.repeat(n, fn)``，延时请用 ``ctx.after(ticks, fn)``。
        mode: ``function``（默认，支持 return / await）或 ``expr``（表达式求值）。
        deployment_id: 需要跨轮运行时使用稳定的部署名。省略时调度只在本轮有效。
            注册后用 list_js_subscriptions 核实最近成功 tick，再验证实际效果。

    结果包含 ``status``、``value_preview``、可选 ``logs`` / ``frames`` 与失败
    ``message``；``status`` 不是 ``executed`` 时不要声称执行成功。
    """

    if not code.strip():
        return _not_executed("code 不能为空。")
    normalized_mode = mode.strip().lower()
    if normalized_mode not in _MODES:
        return _not_executed("mode 只接受 function 或 expr。")

    outcome = await ctx.deps.dynamic_js.execute(
        ctx.deps.connection_id,
        ctx.deps.player_name,
        code=code,
        mode=normalized_mode,
        deployment_id=deployment_id,
        turn_id=ctx.deps.request_id,
        execution_id=ctx.deps.progress.execution_id if ctx.deps.progress else "",
    )
    return _result(outcome)


async def subscribe_js(
    ctx: RunContext[AgentDeps],
    key: str,
    signal: str,
    code: str,
) -> dict[str, object]:
    """注册（或替换）一个世界事件订阅（仅管理员）。

    Args:
        key: 幂等键；同一个 key 再次订阅会替换旧订阅。
        signal: ``world.afterEvents.*`` 或 ``system.afterEvents.*``；不支持
            ``beforeEvents``。
        code: 事件处理函数体。可用 ``world`` / ``system`` 等
            ``@minecraft/server`` 导出、``ctx`` 与事件对象 ``__ev``；不注入
            ``player`` / ``dimension``，玩家信息从 ``__ev`` 里取。
            回调应自行过滤目标触发玩家；owner 只决定谁能管理该订阅。回调异常只会被记录，
            不会中断事件派发。

    订阅归当前玩家所有，模型不能指定其他 owner。
    """

    subscription_key = key.strip()
    subscription_signal = signal.strip()
    if not subscription_key:
        return _not_executed("key 不能为空。")
    if not subscription_signal:
        return _not_executed("signal 不能为空。")
    if not code.strip():
        return _not_executed("code 不能为空。")

    outcome = await ctx.deps.dynamic_js.subscribe(
        ctx.deps.connection_id,
        ctx.deps.player_name,
        key=subscription_key,
        signal=subscription_signal,
        code=code,
        temporary=True,
        request_id=ctx.deps.request_id,
    )
    return _result(outcome)


async def unsubscribe_js(
    ctx: RunContext[AgentDeps],
    key: str,
) -> dict[str, object]:
    """按 key 解除当前玩家的一个事件订阅（仅管理员）。

    Args:
        key: 订阅时使用的幂等键；只能解除当前玩家自己的订阅。
    """

    subscription_key = key.strip()
    if not subscription_key:
        return _not_executed("key 不能为空。")

    outcome = await ctx.deps.dynamic_js.unsubscribe(
        ctx.deps.connection_id,
        ctx.deps.player_name,
        key=subscription_key,
    )
    return _result(outcome)


async def list_js_subscriptions(
    ctx: RunContext[AgentDeps],
) -> dict[str, object]:
    """列出当前玩家自己的事件订阅（仅管理员）。

    返回 ``size`` 与 ``entries``（``key`` / ``signal`` / ``owner`` / ``hits``）；
    ``hits`` 表示事件派发次数，不代表回调成功或业务效果已发生。不会返回订阅代码，
    也不包含其他玩家的订阅。schedules 给出游戏调度的进度和最近成功 tick。
    """

    outcome = await ctx.deps.dynamic_js.list_subscriptions(
        ctx.deps.connection_id, ctx.deps.player_name
    )
    return _result(outcome)


async def put_js_deployment(
    ctx: RunContext[AgentDeps], deployment_id: str, signal: str, code: str
) -> dict[str, object]:
    """创建或更新管理员的世界级持久 JS 部署。

    Args:
        deployment_id: 调用方提供的稳定部署 ID，同 ID 更新原部署。
        signal: ``world.afterEvents.*`` 或 ``system.afterEvents.*``。
        code: 持久事件处理函数体。该代码会在世界就绪时恢复并长期运行。
    """

    normalized_id = deployment_id.strip()
    normalized_signal = signal.strip()
    if not normalized_id or not normalized_signal or not code.strip():
        return _not_executed("deployment_id、signal 和 code 均不能为空。")
    return _result(
        await ctx.deps.dynamic_js.put_deployment(
            ctx.deps.connection_id,
            ctx.deps.player_name,
            deployment_id=normalized_id,
            signal=normalized_signal,
            code=code,
        )
    )


async def list_js_deployments(ctx: RunContext[AgentDeps]) -> dict[str, object]:
    """列出当前世界的持久 JS 部署及恢复状态（仅管理员）。"""

    return _result(
        await ctx.deps.dynamic_js.list_deployments(
            ctx.deps.connection_id, ctx.deps.player_name
        )
    )


async def disable_js_deployment(
    ctx: RunContext[AgentDeps], deployment_id: str, target: DeploymentTarget = "world"
) -> dict[str, object]:
    """停用世界持久部署（world）；停止本人游戏调度必须指定 target=schedule。"""

    normalized_id = deployment_id.strip()
    if not normalized_id:
        return _not_executed("deployment_id 不能为空。")
    return _result(
        await ctx.deps.dynamic_js.disable_deployment(
            ctx.deps.connection_id, ctx.deps.player_name, deployment_id=normalized_id,
            target=target,
        )
    )


async def delete_js_deployment(
    ctx: RunContext[AgentDeps], deployment_id: str, target: DeploymentTarget = "world"
) -> dict[str, object]:
    """删除世界持久部署（world）；移除本人游戏调度必须指定 target=schedule。"""

    normalized_id = deployment_id.strip()
    if not normalized_id:
        return _not_executed("deployment_id 不能为空。")
    return _result(
        await ctx.deps.dynamic_js.delete_deployment(
            ctx.deps.connection_id, ctx.deps.player_name, deployment_id=normalized_id,
            target=target,
        )
    )


__all__ = [
    "delete_js_deployment",
    "disable_js_deployment",
    "execute_js",
    "list_js_deployments",
    "list_js_subscriptions",
    "put_js_deployment",
    "subscribe_js",
    "unsubscribe_js",
]
