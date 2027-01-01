"""Agent Skills 解析：启动期读取仓库内 ``skills/``，供系统提示与 ``read_skill`` 使用。

只做启动期解析，不把 Skill 挂成延迟加载能力：``Skills`` 在这里仅用于解析 ``SKILL.md``
（frontmatter、重复名、缺失目录），解析结果由宿主渲染成系统提示里的技能目录，正文
在模型调用 ``read_skill`` 时按需返回，不常驻上下文。

Skill 目录随仓库发布，路径锚定在仓库根目录而不是进程 cwd，避免从其他目录启动
``serve`` 时静默丢失技能。
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from pydantic_ai.workspaces import LocalWorkspaceBackend
from pydantic_ai_harness.skills import SkillCatalog, SkillDefinition, Skills

from services.agent.tools.manager import DYNAMIC_JS_TOOL_NAMES, tool_permitted
from services.agent.tools.skills import SKILL_NODES

#: ``services/agent/skills.py`` → 仓库根目录。
REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS_DIRECTORY = "skills"


class SkillConfigurationError(ValueError):
    """内置 Skill 目录缺失、为空或无法解析。"""


def build_skills(root: Path | None = None) -> Skills:
    """构造解析器；不做 I/O，解析失败在 :func:`load_skill_catalog` 暴露。"""

    repo_root = (root or REPO_ROOT).resolve()
    directory = repo_root / SKILLS_DIRECTORY
    if not directory.is_dir():
        raise SkillConfigurationError(
            f"skills directory not found: {directory}; "
            "the dynamic-js Skill ships with the repository"
        )
    return Skills(
        directories=[SKILLS_DIRECTORY],
        workspace=LocalWorkspaceBackend(repo_root),
        missing_directories="skip",
        duplicate_names="keep_first",
    )


async def load_skill_catalog(skills: Skills) -> SkillCatalog:
    """启动时解析一次 Skill 目录；解析失败属于部署错误，直接向上抛。"""

    try:
        catalog = await skills.load()
    except Exception as exc:  # noqa: BLE001 - 统一转成可读的部署错误
        raise SkillConfigurationError(f"cannot load Agent Skills: {exc}") from exc
    if catalog.skipped:
        # An invalid SKILL.md is skipped, not raised; deployment must not start
        # with a silently missing built-in skill.
        details = "; ".join(str(skipped) for skipped in catalog.skipped)
        raise SkillConfigurationError(f"invalid Agent Skill: {details}")
    if not catalog.skills:
        raise SkillConfigurationError(
            "no Agent Skill was found under skills/; expected skills/dynamic-js/SKILL.md"
        )
    return catalog


def model_skills(catalog: SkillCatalog) -> dict[str, str]:
    """模型可读的 Skill 正文：名称 → 已渲染文本。"""

    return {
        skill.name: skill.render()
        for skill in catalog.skills
        if skill.model_invocable
    }


_SKILL_ENTRY_POINTS = {
    "dynamic-js": DYNAMIC_JS_TOOL_NAMES,
    "script-workspace": {"workspace_status", "run_workspace"},
    "addon-export": {"export_workspace"},
}


def available_model_skills(
    catalog: SkillCatalog,
    *,
    available_tools: set[str] | frozenset[str],
    capabilities: frozenset[str],
) -> dict[str, str]:
    """返回本轮可见且可读取的 Skill 正文。"""

    if "read_skill" not in available_tools:
        return {}
    return {
        skill.name: skill.render()
        for skill in catalog.skills
        if skill.model_invocable and skill.name in SKILL_NODES
        and capabilities.issuperset(SKILL_NODES[skill.name])
        and any(tool_permitted(name, capabilities)
                for name in available_tools & _SKILL_ENTRY_POINTS[skill.name])
    }


def skill_catalog_text(
    catalog: SkillCatalog,
    *,
    available_tools: set[str] | frozenset[str] | None = None,
    capabilities: frozenset[str] = frozenset(),
) -> str:
    """为具备权限且启用相应工具的本轮渲染 Skill 目录。"""

    if available_tools is None:
        return ""
    skills = available_model_skills(catalog, available_tools=available_tools, capabilities=capabilities)
    return render_skill_catalog(catalog, skills)


def tool_guidance(tools: frozenset[str], nodes: frozenset[str], *, workspace: bool) -> str:
    """只说明实际可用的操作，尤其区分预检、试玩和世界部署。"""
    visible = {name for name in tools if tool_permitted(name, nodes)}
    lines = []
    if "run_command" in visible:
        lines.append("- run_command：执行一条基岩版命令。默认 executor=server，在服务端执行，没有玩家上下文，@s 和 ~ 不会指向提问的玩家；需要玩家上下文时用 executor=addon，它会自动绑定当前玩家。命令被宿主策略拒绝时不要换个写法绕过，直接说明。")
    if "execute_js" in visible:
        lines.append("一次性搭场或特效用不带 deployment_id 的 execute_js。诊断不持久化，临时订阅在本轮结束时清理。")
    if "mcai.script" in nodes and visible & DYNAMIC_JS_TOOL_NAMES:
        lines.append('玩家说“没用”时，先查原部署的触发和报错记录，不另建常驻探针。'
                     '#stop 和 Host 断线都不会自动停止已登记的个人调度，世界重载后不恢复。')
        if {"list_js_deployments", "list_js_subscriptions"} <= visible:
            lines.append('list_js_runtime 默认查全部，可用 target="world" 查世界部署或 target="schedule" 查本人调度。')
        if "disable_js_deployment" in visible:
            lines.append('停用本人调度用原 ID 并指定 target="schedule"。')
            if "mcai.script.deploy" not in nodes:
                lines.append('停用和删除只允许 target="schedule"，不能管理世界部署。')
    if workspace and "mcai.workspace" in nodes:
        lines.append('小游戏、反复触发的道具能力或以后要改的功能，优先在工作区写 TypeScript，单文件也一样。'
                     '工作区由同世界玩家共享，个人文件放在 players/<玩家名>/。修改前先读；遇到 FILE_CHANGED 重读并合并。不要写入密钥、令牌或 .env。')
        if "workspace_status" in visible and "list_js_deployments" in visible:
            lines.append('核对本地编译版本用 workspace_status(entry=...)。')
        if "run_workspace" in visible:
            lines.append('只检查代码用 run_workspace(check_only=true)。独立入口传 entry，整包省略 entry。')
            if "mcai.script" not in nodes:
                lines.append('本轮只允许预检，必须传 check_only=true，不能运行。')
            else:
                if "put_js_deployment" in visible:
                    lines.append('新玩法默认用 run_workspace 显式传 lifecycle="persistent" 和稳定的 deployment_id。')
                else:
                    lines.append('本轮不能持久部署，不要擅自改为临时运行。')
                lines.append('只有明确要临时试玩才新建 lifecycle="schedule" 的个人调度。'
                             '更新沿用原作用域和 ID。切换作用域先查旧实例，按授权停旧并核对已停止，再发布，避免重复触发。')
        else:
            lines.append('仅交付源码，说明未运行。')
        if "export_workspace" in visible:
            lines.append('导出默认交付主入口接入的全部玩法为一份 .mcaddon，明确要源码才交付开发工程。不要为导出改入口或运行脚本。')
    return "\n".join(lines)


def render_skill_catalog(catalog: SkillCatalog, skills: Mapping[str, str]) -> str:
    """目录只列出本轮传给 read_skill 的指南。"""
    entries = [
        f"- {skill.name}：{_catalog_summary(skill)}"
        for skill in catalog.skills
        if skill.model_invocable and skill.name in skills
    ]
    if not entries:
        return ""
    header = "可用 Skill（需要时用 read_skill 读取正文，按其中约束执行）："
    return "\n".join([header, *entries])


def _catalog_summary(skill: SkillDefinition) -> str:
    if skill.when_to_use is None:
        return skill.description
    return f"{skill.description} {skill.when_to_use}"


__all__ = [
    "REPO_ROOT",
    "SKILLS_DIRECTORY",
    "SkillConfigurationError",
    "build_skills",
    "available_model_skills",
    "load_skill_catalog",
    "model_skills",
    "render_skill_catalog",
    "skill_catalog_text",
]
