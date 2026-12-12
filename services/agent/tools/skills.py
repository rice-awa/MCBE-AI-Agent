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

    只有随宿主发布的 Skill 可读；未知名称返回 ``ok=false`` 与 ``available`` 列表。
    正文可能包含代码示例与准入规则，读到后按它执行，不要凭记忆补全。
    """

    skill_name = name.strip()
    instructions = ctx.deps.skills.get(skill_name)
    if instructions is None:
        return {
            "ok": False,
            "status": "rejected",
            "reason": "UNKNOWN_SKILL",
            "message": f"没有名为 {skill_name or name} 的 Skill。",
            "available": sorted(ctx.deps.skills),
        }
    return {
        "ok": True,
        "status": "loaded",
        "name": skill_name,
        "instructions": instructions,
    }


__all__ = ["read_skill"]
