"""Skill 正文的按需加载工具。

系统提示里只有技能目录（名称与描述），正文由模型在需要时用 ``read_skill`` 读取。
正文来自启动期解析结果，工具本身不做 I/O。
"""

from __future__ import annotations

from pydantic_ai import RunContext

from services.agent.tools.deps import AgentDeps


async def read_skill(
    ctx: RunContext[AgentDeps],
    name: str,
) -> dict[str, object]:
    """读取一个 Skill 的完整正文，并按其中的约束与示例执行。

    Args:
        name: Skill 名称，取系统提示里「可用 Skill」列表中的名字，例如 ``dynamic-js``。

    只读取宿主启动时加载、本轮目录列出的 Skill；未知名称返回 ``ok=false`` 与 ``available`` 列表。
    正文可能包含代码示例与准入规则，读到后按它执行，不要凭记忆补全。
    """

    skill_name = name.strip()
    available = _available_skills(ctx)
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


def _available_skills(ctx: RunContext[AgentDeps]) -> dict[str, str]:
    """Filter Skill bodies using this run's identity and constructed capabilities."""

    available = dict(ctx.deps.skills)
    if not ctx.deps.is_admin:
        available.pop("dynamic-js", None)
        available.pop("script-workspace", None)
        available.pop("addon-export", None)
    if ctx.deps.workspace_runtime is None:
        available.pop("script-workspace", None)
        available.pop("addon-export", None)
    if ctx.deps.export_service is None:
        available.pop("addon-export", None)
    return available


__all__ = ["read_skill"]
