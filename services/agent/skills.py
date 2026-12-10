"""Agent Skills 接入：把仓库内 ``skills/`` 作为延迟加载能力。

只使用 ``pydantic_ai_harness.skills.Skills``：每个含 ``SKILL.md`` 的目录成为一条
deferred capability，系统提示里只出现名称与描述，正文由模型按需加载，不常驻上下文。

Skill 目录随仓库发布，路径锚定在仓库根目录而不是进程 cwd，避免从其他目录启动
``serve`` 时静默丢失技能。
"""

from __future__ import annotations

from pathlib import Path

from pydantic_ai.workspaces import LocalWorkspaceBackend
from pydantic_ai_harness.skills import SkillCatalog, Skills

#: ``services/agent/skills.py`` → 仓库根目录。
REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS_DIRECTORY = "skills"


class SkillConfigurationError(ValueError):
    """内置 Skill 目录缺失、为空或无法解析。"""


def build_skills(root: Path | None = None) -> Skills:
    """构造 ``Skills`` 能力；不做 I/O，解析失败在 :func:`load_skill_catalog` 暴露。"""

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


__all__ = [
    "REPO_ROOT",
    "SKILLS_DIRECTORY",
    "SkillConfigurationError",
    "build_skills",
    "load_skill_catalog",
]
