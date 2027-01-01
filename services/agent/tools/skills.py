"""Skill 正文的按需加载工具。

系统提示里只有技能目录（名称与描述），正文由模型在需要时用 ``read_skill`` 读取。
正文来自启动期解析结果，工具本身不做 I/O。
"""

from __future__ import annotations

from pydantic_ai import RunContext

from services.agent.tools.deps import AgentDeps

SKILL_NODES = {
    "dynamic-js": {"mcai.script"},
    "script-workspace": {"mcai.workspace"},
    "addon-export": {"mcai.workspace", "mcai.workspace.export"},
}


async def read_skill(
    ctx: RunContext[AgentDeps],
    name: str,
) -> dict[str, object]:
    """读取一个 Skill 的完整正文，并按其中的约束与示例执行。

    Args:
        name: Skill 名称，取系统提示里「可用 Skill」列表中的名字，例如 ``dynamic-js``。

    只有随宿主发布的 Skill 可读；未知名称返回 ``ok=false`` 与 ``available`` 列表。
    正文可能包含代码示例与准入规则，读到后按它执行，不要凭记忆补全。
    """

    skill_name = name.strip()
    available = readable_skills(ctx.deps)
    instructions = available.get(skill_name)
    if instructions is None:
        return {
            "ok": False,
            "status": "rejected",
            "reason": "UNKNOWN_SKILL",
            "message": f"没有名为 {skill_name or name} 的 Skill。",
            "available": sorted(available),
        }
    if skill_name == "dynamic-js":
        ctx.deps.dynamic_js_guide_read = True
    return {
        "ok": True,
        "status": "loaded",
        "name": skill_name,
        "instructions": instructions,
    }


def readable_skills(deps: AgentDeps) -> dict[str, str]:
    """读取时复核；轮中撤权同时影响目录、正文和历史。"""
    if not deps.tool_enabled("read_skill"):
        return {}
    nodes = deps.capabilities()
    available = {name: body for name, body in deps.skills.items()
                 if nodes.issuperset(SKILL_NODES.get(name, ()))}
    if deps.workspace_runtime is None:
        available.pop("script-workspace", None)
        available.pop("addon-export", None)
    if deps.export_service is None:
        available.pop("addon-export", None)
    return available
