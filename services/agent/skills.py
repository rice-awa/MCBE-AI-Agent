"""Agent Skills 解析：启动期读取仓库内 ``skills/``，供系统提示与 ``read_skill`` 使用。

只做启动期解析，不把 Skill 挂成延迟加载能力：``Skills`` 在这里仅用于解析 ``SKILL.md``
（frontmatter、重复名、缺失目录），解析结果由宿主渲染成系统提示里的技能目录，正文
在模型调用 ``read_skill`` 时按需返回，不常驻上下文。

Skill 目录随仓库发布，路径锚定在仓库根目录而不是进程 cwd，避免从其他目录启动
``serve`` 时静默丢失技能。
"""

from __future__ import annotations

from pathlib import Path

from pydantic_ai.workspaces import LocalWorkspaceBackend
from pydantic_ai_harness.skills import SkillCatalog, SkillDefinition, Skills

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


_DYNAMIC_JS_TOOLS = frozenset(
    {"execute_js", "subscribe_js", "unsubscribe_js", "list_js_subscriptions"}
)
_WORKSPACE_TOOLS = frozenset(
    {"workspace_lock", "workspace_unlock", "workspace_status"}
)


def available_model_skills(
    catalog: SkillCatalog,
    *,
    available_tools: set[str] | frozenset[str],
    is_admin: bool,
) -> dict[str, str]:
    """返回本轮可见且可读取的 Skill 正文。"""

    bodies = model_skills(catalog)
    available: dict[str, str] = {}
    if is_admin and _DYNAMIC_JS_TOOLS.issubset(available_tools) and "dynamic-js" in bodies:
        available["dynamic-js"] = bodies["dynamic-js"]
    if is_admin and _WORKSPACE_TOOLS.intersection(available_tools):
        if "script-workspace" in bodies:
            available["script-workspace"] = bodies["script-workspace"]
        if "export_workspace" in available_tools and "addon-export" in bodies:
            available["addon-export"] = bodies["addon-export"]
    return available


def skill_catalog_text(
    catalog: SkillCatalog,
    *,
    available_tools: set[str] | frozenset[str] | None = None,
    is_admin: bool = False,
) -> str:
    """为具备权限且启用相应工具的本轮渲染 Skill 目录。"""

    if available_tools is None:
        return ""
    allowed_names = set(
        available_model_skills(
            catalog, available_tools=available_tools, is_admin=is_admin
        )
    )
    entries = [
        f"- {skill.name}：{_catalog_summary(skill)}"
        for skill in catalog.skills
        if skill.model_invocable and skill.name in allowed_names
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
    "skill_catalog_text",
]
