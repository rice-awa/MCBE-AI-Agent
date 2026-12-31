"""模型入口必须显式选目标；dynamic_js 的 Python 直调仍默认 world。"""

from pydantic_ai import RunContext

from services.agent.contracts import DeploymentTarget
from services.agent.tools import dynamic_js
from services.agent.tools.deps import AgentDeps


async def disable_js_deployment(
    ctx: RunContext[AgentDeps], deployment_id: str, target: DeploymentTarget
) -> dict[str, object]:
    """停用本人调度（target=schedule）或世界持久部署（target=world，含事件与工作区工程）。

    来源明确时直接指定目标；无法区分时先问玩家。失败后不要换目标重试。
    """
    return await dynamic_js.disable_js_deployment(ctx, deployment_id, target)


async def delete_js_deployment(
    ctx: RunContext[AgentDeps], deployment_id: str, target: DeploymentTarget
) -> dict[str, object]:
    """删除世界持久部署（target=world，含事件与工作区工程）。

    本人调度只需停止，优先用 disable_js_deployment，target=schedule 也只会停止。

    来源明确时直接指定目标；无法区分时先问玩家。失败后不要换目标重试。
    """
    return await dynamic_js.delete_js_deployment(ctx, deployment_id, target)
