"""管理员动态 JS 工具。

工具只通过 ``AgentDeps.dynamic_js`` 调用宿主能力；玩家身份来自
``AgentDeps``，模型参数里没有可自由选择的玩家名。执行与订阅的准入、开关、
管理员校验、guards 和审计都在 ``services/gateway/dynamic_code.py`` 完成。
"""

from __future__ import annotations

from typing import Literal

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
    """执行一段短小的 @minecraft/server JavaScript（仅管理员，一次性调用）。

    回复后让玩家触发的事件用 put_js_deployment；多文件 TypeScript 工程用工作区工具，
    需要离线/重开世界仍运行时用 run_workspace(lifecycle="persistent")。
    已有与当前版本匹配的可靠示例可直接复用；只对不确定且会改变实现的 API 成员
    用 sapi-docs MCP 核对名称与签名。

    Args:
        code: 函数体代码。可用 ``world`` / ``system`` / ``ItemStack`` 等
            ``@minecraft/server`` 导出、``player``、``dimension`` 与 ``ctx``。
            用 ``return`` 返回结果，可 ``await``；不支持 ``import`` / ``export``、
            ``eval`` / ``Function``、``while`` / ``do``。计数循环如 ``for(let i=0;i<8;i++){}``，
            循环体必须加花括号，不嵌入 ``for...of`` 或调用参数中的回调。
            限十进制安全整数边界、同一 let 计数器逐次加减 1，体内不改计数器，
            各层循环体累计最多进入 256 次。也可用
            ``for...of`` / ``ctx.repeat(n, fn)``；延时、周期和分批分别用
            ``ctx.after`` / ``ctx.every`` / ``ctx.batch``。
        mode: ``function``（默认，支持 return / await）或 ``expr``（表达式求值）。
        deployment_id: 需要让本次创建的受管调度跨轮运行时使用稳定 ID；省略时调度只在本轮有效。
            诊断不传 ID。用 list_js_subscriptions 查看调度的最近成功 tick。

    简单执行完成返回 ``status=completed``；完整对象或数组见 ``value``，其他见
    ``value_preview``。``executed`` 要结合 ``execution_phase`` 判断，登记不等于完成。
    失败看 ``reason``、``message`` 和可选 ``logs`` / ``frames``。
    """

    if not code.strip():
        return _not_executed("code 不能为空。")
    normalized_mode = mode.strip().lower()
    if normalized_mode not in _MODES:
        return _not_executed("mode 只接受 function 或 expr。")

    if deployment_id is not None:
        deployment_id = deployment_id.strip()
        if not deployment_id or len(deployment_id) > 128:
            return _not_executed("deployment_id 必须是 1 到 128 个字符。", "INVALID_DEPLOYMENT_ID")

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
    """仅本轮有效的临时事件监听，本轮结束自动清理（仅管理员）。

    只用于本轮内能触发并核对的事件。玩家要绑定动作、稍后测试或反复使用时，
    直接用 put_js_deployment。active=true 仅表示此刻已注册。

    Args:
        key: 幂等键；同一个 key 再次订阅会替换旧订阅。
        signal: ``world.beforeEvents.*``、``world.afterEvents.*`` 或
            ``system.afterEvents.*``；不支持 ``system.beforeEvents.*``。
        code: 事件处理函数体。可用 ``world`` / ``system`` 等
            ``@minecraft/server`` 导出、``ctx`` 与事件对象 ``__ev``；不注入
            ``player`` / ``dimension``，玩家信息从 ``__ev`` 里取。
            临时监听只向回调传递能识别为当前玩家的事件；回调仍应自行过滤目标触发玩家和物品。
            ``beforeEvents`` 回调在受限执行阶段运行：取消必须在返回前同步设置
            ``__ev.cancel = true``；改世界先复制必要数据，再放进 ``system.run`` 延后。
            周期性工作用受管 ``ctx.every``，分批工作用 ``ctx.batch``，不要重复创建裸循环。
            回调异常只会被记录，不会中断事件派发。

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
    """列出当前玩家自己的订阅和调度（仅管理员）。持久事件部署请查 list_js_deployments。

    返回 ``size`` 与 ``entries``（``key`` / ``signal`` / ``owner`` / ``hits``）；
    ``hits`` 表示事件派发次数，不代表回调成功或业务效果已发生。不会返回订阅代码，
    也不包含其他玩家的订阅。schedules 给出游戏调度的进度和最近成功 tick。
    仅登记监听器时查 ``instances`` 中的 ``waiting_event`` 和 ``listeners``，再触发目标事件验证。
    size、schedule_size 分别是本人订阅和调度总数。truncated=true 时只返回部分记录，
    缺项不能证明已停止，不要据此重复发布。
    """

    outcome = await ctx.deps.dynamic_js.list_subscriptions(
        ctx.deps.connection_id, ctx.deps.player_name, conversation_id=ctx.deps.conversation_id
    )
    return _result(outcome)


async def put_js_deployment(
    ctx: RunContext[AgentDeps], deployment_id: str, signal: str, code: str,
    purpose: Literal["gameplay", "diagnostic"],
) -> dict[str, object]:
    """绑定玩家在回复后触发的动作，或更新已有的世界级持久事件部署（仅管理员）。

    不用于诊断探针。ready 仅表示已注册；玩家反馈无效时先用 list_js_deployments
    核对原部署的触发和失败记录。物品使用用 itemUse，不能把任意右键当成成功交互。

    Args:
        deployment_id: 世界部署 ID，须匹配 ``[A-Za-z0-9_-]{1,128}``，例如 ``fireworks-1``。同 ID 更新原部署。
        signal: ``world.beforeEvents.*``、``world.afterEvents.*`` 或
            ``system.afterEvents.*``；不支持 ``system.beforeEvents.*``。
        code: 世界就绪时恢复监听，事件到来才执行函数体。持久部署不会自动过滤玩家；
            itemUse 取 __ev.source 和 __ev.itemStack，方块交互取 __ev.player。
            ``beforeEvents`` 回调可同步设置 ``__ev.cancel = true``，改世界需经
            ``system.run`` 延后到可写阶段。
        purpose: 玩家要求长期保留的功能用 gameplay。诊断用 diagnostic，会拒绝持久化；
            不要把诊断改标为 gameplay 重试。
    """

    normalized_id = deployment_id.strip()
    normalized_signal = signal.strip()
    if not normalized_id or not normalized_signal or not code.strip():
        return _not_executed("deployment_id、signal 和 code 均不能为空。")
    if purpose != "gameplay":
        return _not_executed(
            "事件探针不能持久化。先用 list_js_deployments 查询原部署；本轮诊断用 subscribe_js。"
            "仅玩家要求保留的正式功能使用 purpose=gameplay。",
            "TEMPORARY_ONLY",
        )
    return _result(
        await ctx.deps.dynamic_js.put_deployment(
            ctx.deps.connection_id,
            ctx.deps.player_name,
            deployment_id=normalized_id,
            signal=normalized_signal,
            code=code,
            **({"request_id": ctx.deps.request_id} if ctx.deps.request_id else {}),
        )
    )


async def list_js_deployments(ctx: RunContext[AgentDeps]) -> dict[str, object]:
    """核对世界持久部署的版本、恢复状态和当前监听的运行记录（仅管理员）。

    记录用 kind 区分事件部署（event）和工作区持久工程（workspace）。对比同一版本操作前后的
    hits、successes、failures、last_error，以及工作区的运行实例、listeners、active_tasks 和
    last_success_tick。缺失的计数表示未知。
    hits 统计事件派发，回调提前返回也可能计入 successes；目标效果需单独验证。
    """

    return _result(
        await ctx.deps.dynamic_js.list_deployments(
            ctx.deps.connection_id, ctx.deps.player_name, conversation_id=ctx.deps.conversation_id
        )
    )


async def disable_js_deployment(
    ctx: RunContext[AgentDeps], deployment_id: str, target: DeploymentTarget = "world"
) -> dict[str, object]:
    """停用世界持久部署（world，含事件与工作区工程）；停止本人游戏调度必须指定 target=schedule。"""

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
    """删除世界持久部署（world，含事件与工作区工程）；移除本人游戏调度必须指定 target=schedule。"""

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
