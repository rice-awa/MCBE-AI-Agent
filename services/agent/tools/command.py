"""命令执行工具。

``run_command`` 执行一条基岩版命令：``server`` 走原生 ``commandRequest``，``addon``
走附加包能力并自动绑定当前玩家。命令策略在宿主侧执行，被拒绝的命令不会发送到游戏。
"""

from __future__ import annotations

from typing import Literal

from pydantic_ai import RunContext

from services.agent.command_policy import find_denied_command
from services.agent.contracts import CommandExecutor, CommandOutcome, CommandStatus
from services.agent.tools.deps import AgentDeps


async def run_command(
    ctx: RunContext[AgentDeps],
    command: str,
    executor: Literal["server", "addon"] = "server",
) -> dict[str, object]:
    """执行一条 Minecraft 基岩版命令。

    Args:
        command: 命令文本，不含前导斜杠。
        executor: ``server``（默认）通过原生 commandRequest 在服务端执行；
            ``addon`` 通过附加包以当前玩家为上下文执行。

    回执保留 executor、command；看 ok 或具体 status，失败原因见 error。
    ``server`` 没有玩家上下文，``@s``、``~`` 这类选择器不会指向提问的玩家；
    需要玩家上下文时使用 ``addon``。命令被宿主策略拒绝时不会发送到游戏。
    """

    text = command.strip()
    if text.startswith("/"):
        text = text[1:].lstrip()
    if not text:
        return CommandOutcome(
            status=CommandStatus.NOT_EXECUTED,
            executor=CommandExecutor.ADDON if executor == "addon" else CommandExecutor.SERVER,
            command="",
            message="命令不能为空。",
        ).as_tool_result()

    try:
        channel = CommandExecutor(executor)
    except ValueError:
        return CommandOutcome(
            status=CommandStatus.NOT_EXECUTED,
            executor=CommandExecutor.SERVER,
            command=text,
            message="executor 只接受 server 或 addon。",
        ).as_tool_result()

    error = ""
    if not ctx.deps.allows("mcai.command"):
        error = "缺少 mcai.command 权限，未执行。"
    elif not ctx.deps.tool_enabled("run_command"):
        error = "工具 run_command 已禁用，未执行。"
    elif denied := find_denied_command(text, ctx.deps.command_denylist):
        error = f"命令 {denied} 被宿主策略拒绝，未执行。"
    if error:
        return CommandOutcome(
            status=CommandStatus.DENIED,
            executor=channel,
            command=text,
            message=error,
        ).as_tool_result()

    timing = ctx.deps.tool_timings.get(ctx.tool_call_id or "")
    if timing:
        timing.mark("command_setup")
    try:
        outcome = await ctx.deps.world.run_command(
            ctx.deps.connection_id,
            ctx.deps.player_name,
            command=text,
            executor=channel,
        )
    except TimeoutError:
        outcome = CommandOutcome(
            status=CommandStatus.UNKNOWN,
            executor=channel,
            command=text,
            message="命令回执超时。",
        )
    except Exception as exc:  # noqa: BLE001 - 世界能力异常转为结构化结果
        outcome = CommandOutcome(
            status=CommandStatus.FAILED,
            executor=channel,
            command=text,
            message=f"命令执行异常（{type(exc).__name__}）。",
        )
    finally:
        if timing:
            timing.mark("gateway")
    return outcome.as_tool_result()


__all__ = ["run_command"]
