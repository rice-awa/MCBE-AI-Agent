"""工具入口与桥下发共用的脚本动作授权。"""
from collections.abc import Callable

from services.agent.contracts import DynamicCodeOutcome, DynamicCodeStatus


def script_rejection(
    tool: str, allows: Callable[..., bool], enabled: Callable[[str], bool], *, deploy: bool = False,
) -> DynamicCodeOutcome | None:
    nodes = ["mcai.script"]
    if tool == "run_workspace":
        nodes.append("mcai.workspace")
    if deploy:
        nodes.append("mcai.script.deploy")
    if not allows(*nodes):
        missing = [node for node in nodes if not allows(node)]
        return DynamicCodeOutcome(
            status=DynamicCodeStatus.REJECTED, reason="FORBIDDEN",
            message=f"缺少权限：{'、'.join(missing)}。",
        )
    tools = (tool, "put_js_deployment") if deploy and tool == "run_workspace" else (tool,)
    for name in tools:
        if not enabled(name):
            return DynamicCodeOutcome(
                status=DynamicCodeStatus.DISABLED, reason="DISABLED", message=f"工具 {name} 已禁用。",
            )
    return None
