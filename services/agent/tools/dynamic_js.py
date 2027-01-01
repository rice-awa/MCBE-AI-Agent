"""动态 JS 工具。

工具只通过 ``AgentDeps.dynamic_js`` 调用宿主能力；玩家身份来自
``AgentDeps``，模型参数里没有可自由选择的玩家名。工具检查轮次权限与配置，
下发前的复核、guards 和审计在 ``services/gateway/dynamic_code.py`` 完成。
"""

from __future__ import annotations

from typing import Literal

from pydantic_ai import RunContext

from services.agent.contracts import DeploymentTarget, DynamicCodeOutcome, DynamicCodeStatus
from services.agent.dynamic_js.access import script_rejection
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
    """执行一段简短的 @minecraft/server JavaScript。

    一次性特效、搭场或本轮诊断不传 deployment_id。反复使用的玩法（如道具能力）
    即使只需一个文件，也优先写入工作区，独立试玩可指定 entry。内联代码不会写入工作区。
    已有与当前版本匹配的可靠示例可直接复用；只对不确定且会改变实现的 API 成员
    用 sapi-docs MCP 核对名称与签名。

    Args:
        code: 函数体代码。可用 ``world`` / ``system`` / ``ItemStack`` 等
            ``@minecraft/server`` 导出、``player``、``dimension`` 与 ``ctx``。
            用 ``return`` 返回结果，可 ``await``；不支持 ``import`` / ``export``、
            ``eval`` / ``Function``、``while`` / ``do``。计数循环如 ``for(let i=0;i<8;i++){}``，
            循环体必须加花括号，不嵌入 ``for...of`` 或普通回调。
            限十进制安全整数边界、同一 let 计数器逐次加减 1，体内不改计数器，
            各层循环体累计最多进入 256 次。顶层直接注册的 ``ctx.every("key", 2, () => { ... })``
            和 ``ctx.after(2, () => { ... })`` 按单次回调另计预算。也可用
            ``for...of`` / ``ctx.repeat(n, fn)``；延时、周期和分批分别用
            ``ctx.after`` / ``ctx.every`` / ``ctx.batch``。
        mode: ``function``（默认，支持 return / await）或 ``expr``（表达式求值）。
        deployment_id: 仅本人跨轮调度传稳定 ID；省略时调度只在本轮有效。
            维护已有调度时，同一玩家同 ID 成功登记后才替换旧调度。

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

    if rejection := script_rejection(
        "execute_js", ctx.deps.allows, ctx.deps.tool_enabled,
    ):
        return _result(rejection)
    outcome = await ctx.deps.dynamic_js.execute(
        ctx.deps.connection_id,
        ctx.deps.player_name,
        code=code,
        mode=normalized_mode,
        deployment_id=deployment_id,
        turn_id=ctx.deps.request_id,
        command_allowed=ctx.deps.allows("mcai.command"),
        execution_id=ctx.deps.progress.execution_id if ctx.deps.progress else "",
    )
    return _result(outcome)


async def subscribe_js(
    ctx: RunContext[AgentDeps],
    key: str,
    signal: str,
    code: str,
) -> dict[str, object]:
    """临时监听本轮内能触发并核对的事件，本轮结束自动清理。

    active=true 仅表示此刻已注册，不能等回复后再让玩家测试。

    Args:
        key: 当前玩家的幂等键；同一个 key 再次订阅会替换旧订阅。
        signal: ``world.beforeEvents.*``、``world.afterEvents.*`` 或
            ``system.afterEvents.*``；不支持 ``system.beforeEvents.*``。
        code: 事件处理函数体。可用 ``world`` / ``system`` 等
            ``@minecraft/server`` 导出、``ctx`` 与事件对象 ``__ev``；不注入
            ``player`` / ``dimension``，玩家信息从 ``__ev`` 里取。
            临时监听只向回调传递能识别为当前玩家的事件；回调仍应自行过滤目标触发玩家和物品。
            ``beforeEvents`` 回调在受限执行阶段运行：取消必须在返回前同步设置
            ``__ev.cancel = true``；改世界先复制必要数据，再放进 ``system.run`` 延后。
            回调异常只会被记录，不会中断事件派发。
    """

    subscription_key = key.strip()
    subscription_signal = signal.strip()
    if not subscription_key:
        return _not_executed("key 不能为空。")
    if not subscription_signal:
        return _not_executed("signal 不能为空。")
    if not code.strip():
        return _not_executed("code 不能为空。")

    if rejection := script_rejection(
        "subscribe_js", ctx.deps.allows, ctx.deps.tool_enabled,
    ):
        return _result(rejection)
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
    """按 key 解除当前玩家的一个事件订阅。

    Args:
        key: 订阅时使用的幂等键；只能解除当前玩家自己的订阅。
    """

    subscription_key = key.strip()
    if not subscription_key:
        return _not_executed("key 不能为空。")

    if rejection := script_rejection(
        "unsubscribe_js", ctx.deps.allows, ctx.deps.tool_enabled,
    ):
        return _result(rejection)
    outcome = await ctx.deps.dynamic_js.unsubscribe(
        ctx.deps.connection_id,
        ctx.deps.player_name,
        key=subscription_key,
    )
    return _result(outcome)


async def list_js_subscriptions(
    ctx: RunContext[AgentDeps],
) -> dict[str, object]:
    """列出本人订阅和调度。世界持久部署请查 list_js_deployments。

    ``entries`` 中的 ``hits`` 表示事件派发次数，不代表回调成功或业务效果已发生。
    ``schedules`` 给出调度进度和最近成功 tick。列表不含源码。
    仅登记监听器时查 ``instances`` 中的 ``waiting_event`` 和 ``listeners``，再触发目标事件验证。
    size、schedule_size 分别是本人订阅和调度总数。truncated=true 时只返回部分记录，
    缺项不能证明已停止，不要据此重复发布。
    """

    if rejection := script_rejection(
        "list_js_subscriptions", ctx.deps.allows, ctx.deps.tool_enabled,
    ):
        return _result(rejection)
    outcome = await ctx.deps.dynamic_js.list_subscriptions(
        ctx.deps.connection_id, ctx.deps.player_name, conversation_id=ctx.deps.conversation_id
    )
    return _result(outcome)


async def put_js_deployment(
    ctx: RunContext[AgentDeps], deployment_id: str, signal: str, code: str,
    purpose: Literal["gameplay", "diagnostic"],
) -> dict[str, object]:
    """创建或更新世界级持久事件监听，不写入工作区。

    用于维护已有内联事件或未挂载工作区时发布世界事件。已有事件沿用原 ID。
    新玩法优先写入工作区，独立试玩可指定 entry。ready 仅表示已注册，还需核对触发和失败记录。

    Args:
        deployment_id: 世界部署 ID，须匹配 ``[A-Za-z0-9_-]{1,128}``，例如 ``fireworks-1``。
        signal: ``world.beforeEvents.*``、``world.afterEvents.*`` 或
            ``system.afterEvents.*``；不支持 ``system.beforeEvents.*``。
        code: 世界就绪时恢复监听，事件到来才执行函数体。持久部署不会自动过滤玩家；
            itemUse 取 __ev.source 和 __ev.itemStack，方块交互取 __ev.player。
            不能把任意右键当成成功使用物品。
            ``beforeEvents`` 回调可同步设置 ``__ev.cancel = true``，改世界需经
            ``system.run`` 延后到可写阶段。
        purpose: 正式玩法用 gameplay。诊断（diagnostic）禁止持久化，不要改标重试。
    """

    normalized_id = deployment_id.strip()
    normalized_signal = signal.strip()
    if not normalized_id or not normalized_signal or not code.strip():
        return _not_executed("deployment_id、signal 和 code 均不能为空。")
    if purpose != "gameplay":
        return _not_executed(
            "诊断探针不能持久化，本次未下发。",
            "TEMPORARY_ONLY",
        )
    if rejection := script_rejection(
        "put_js_deployment", ctx.deps.allows, ctx.deps.tool_enabled, deploy=True,
    ):
        return _result(rejection)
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
    """核对世界持久部署的版本、恢复状态和当前监听的运行记录。

    记录用 kind 区分事件部署（event）和工作区持久工程（workspace）。对比同一版本操作前后的
    hits、successes、failures、last_error，以及工作区的运行实例、listeners、active_tasks 和
    last_success_tick。缺失的计数表示未知。
    部署余量看 storage_remaining_bytes，缺失时不能用 storage_bytes 推算。
    hits 统计事件派发，回调提前返回也可能计入 successes；目标效果需单独验证。
    """

    if rejection := script_rejection(
        "list_js_deployments", ctx.deps.allows, ctx.deps.tool_enabled,
    ):
        return _result(rejection)
    return _result(
        await ctx.deps.dynamic_js.list_deployments(
            ctx.deps.connection_id, ctx.deps.player_name, conversation_id=ctx.deps.conversation_id
        )
    )


async def list_js_runtime(
    ctx: RunContext[AgentDeps], target: Literal["all", "world", "schedule"] = "all",
) -> dict[str, object]:
    """查询世界持久部署和本人调度、订阅。默认同时查两类，已知作用域时只查对应目标。

    world 返回事件和工作区的入口、版本、容量及运行状态。部署余量看 storage_remaining_bytes，
    缺失时不能用 storage_bytes 推算。schedule 返回本人的订阅、
    调度和可见实例。仅监听时看 waiting_event 和 listeners，周期任务看 last_success_tick。
    hits 计派发次数，不能证明目标效果。列表截断或查询失败时不能据此推断已停止。
    """
    if target not in ("all", "schedule", "world"):
        return _not_executed("target 必须指定 all、world 或 schedule。", "INVALID_TARGET")
    reports = {}
    if target in ("all", "world"):
        reports["world"] = await list_js_deployments(ctx)
    if target in ("all", "schedule"):
        reports["schedule"] = await list_js_subscriptions(ctx)
    ok = all(report["ok"] for report in reports.values())
    return {"ok": ok, "data": reports}


async def disable_js_deployment(
    ctx: RunContext[AgentDeps], deployment_id: str, target: DeploymentTarget = "world"
) -> dict[str, object]:
    """停用世界持久部署（world，含事件与工作区工程）；停止本人游戏调度必须指定 target=schedule。"""

    normalized_id = deployment_id.strip()
    if not normalized_id:
        return _not_executed("deployment_id 不能为空。")
    if target not in ("world", "schedule"):
        return _not_executed("target 必须指定 world 或 schedule。", "INVALID_TARGET")
    if rejection := script_rejection(
        "disable_js_deployment", ctx.deps.allows, ctx.deps.tool_enabled, deploy=target == "world",
    ):
        return _result(rejection)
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
    if target not in ("world", "schedule"):
        return _not_executed("target 必须指定 world 或 schedule。", "INVALID_TARGET")
    if rejection := script_rejection(
        "delete_js_deployment", ctx.deps.allows, ctx.deps.tool_enabled, deploy=target == "world",
    ):
        return _result(rejection)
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
    "list_js_runtime",
    "list_js_subscriptions",
    "put_js_deployment",
    "subscribe_js",
    "unsubscribe_js",
]
