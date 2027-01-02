"""动态 JS Skill：解析、frontmatter、正文与共享 guards 示例校验。"""

from __future__ import annotations

import re
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic_ai.messages import ModelResponse
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.tools import RunContext
from pydantic_ai.usage import RunUsage

from config.settings import Settings
from services.agent.contracts import SnapshotBinding, WorldBinding
from services.agent.dynamic_js.guards import check_code, load_guard_rules
from services.agent.skills import (
    REPO_ROOT,
    SkillConfigurationError,
    available_model_skills,
    build_skills,
    load_skill_catalog,
    model_skills,
    skill_catalog_text,
)
from services.agent.tools import AgentDeps, read_skill
from services.agent.tools.dynamic_js import (
    execute_js,
    list_js_deployments,
    list_js_subscriptions,
    put_js_deployment,
    subscribe_js,
)
from services.agent.wiki import UnavailableWikiGateway
from services.agent.workspace import WorkspaceRuntime, build_workspace

SKILL_FILE = REPO_ROOT / "skills/dynamic-js/SKILL.md"
RULES_FILE = (
    REPO_ROOT
    / "MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json"
)


def _examples() -> list[str]:
    text = SKILL_FILE.read_text(encoding="utf-8")
    return re.findall(r"```js\n(.*?)```", text, re.S)


def test_skill_file_has_frontmatter_and_name() -> None:
    text = SKILL_FILE.read_text(encoding="utf-8")

    assert text.startswith("---\n")
    assert "name: dynamic-js" in text.split("---", 2)[1]
    assert "description:" in text.split("---", 2)[1]


@pytest.mark.asyncio
async def test_skills_catalog_lists_dynamic_js() -> None:
    catalog = await load_skill_catalog(build_skills())

    names = [skill.name for skill in catalog.skills]
    assert names == ["addon-export", "dynamic-js", "script-workspace"]
    for skill in catalog.skills:
        assert skill.description
        assert skill.when_to_use
        assert skill.model_invocable is True
        assert skill.path.endswith(f"skills/{skill.name}/SKILL.md")
        assert skill.body.startswith(f"# {skill.name}")


@pytest.mark.asyncio
async def test_skill_body_covers_constraints() -> None:
    catalog = await load_skill_catalog(build_skills())
    body = next(skill.body for skill in catalog.skills if skill.name == "dynamic-js")

    assert "这些句柄不受部署所有者管理" not in body
    for required in (
        "`instances`",
        "`waiting_event`",
        "execute_js",
        "subscribe_js",
        "ctx.repeat",
        "ctx.after",
        "GUARD_REJECTED",
        "execution_phase=not_started",
        "明确计数范围后再提交",
        "UNKNOWN",
        "playerLeave",
        "sapi-docs",
        "只查会改变实现的 API 疑点",
        "结合最新指令和重复执行的风险选择下一步",
        "没有 `player`、`dimension` 快捷变量或 `ctx.cmd`",
        "持久部署不会自动过滤玩家",
        "延时后执行不能证明",
        "先征求玩家同意",
    ):
        assert required in body


def test_dynamic_js_tool_descriptions_match_skill_contract() -> None:
    execute_doc = execute_js.__doc__ or ""
    subscribe_doc = subscribe_js.__doc__ or ""
    list_doc = list_js_subscriptions.__doc__ or ""

    assert "与当前版本匹配的可靠示例" in execute_doc
    assert "可直接复用" in execute_doc
    assert "循环体必须加花括号" in execute_doc
    assert "不确定且会改变实现" in execute_doc
    assert "能识别为当前玩家的事件" in subscribe_doc
    assert "持久部署不会自动过滤玩家" in (put_js_deployment.__doc__ or "")
    assert "自行过滤目标触发玩家" in subscribe_doc
    assert "本轮结束自动清理" in subscribe_doc
    assert "ready 仅表示已注册" in (put_js_deployment.__doc__ or "")
    assert "instances" in list_doc
    assert "缺失的计数表示未知" in (list_js_deployments.__doc__ or "")
    assert "hits`` 表示事件派发次数" in list_doc
    assert "回调成功次数看 ``successes``" in list_doc


def test_loop_diagnostic_can_be_fixed_without_relaxing_guards() -> None:
    rules = load_guard_rules(RULES_FILE)
    invalid = "for (const x of [0,1,2]) for (let z=-5;z<=0;z++) ctx.log(x+z);"
    violation = check_code(invalid, rules)
    assert violation is not None and "for 边界不明" in violation.detail
    corrected = "for(let x=0;x<3;x++){for(let z=-5;z<=0;z++){ctx.log(x+z);}}"
    assert check_code(corrected, rules) is None


def test_skill_has_at_least_four_examples() -> None:
    assert len(_examples()) >= 4


def test_reusable_game_examples_scope_loops_by_player_or_match() -> None:
    workspace = (REPO_ROOT / "skills/script-workspace/SKILL.md").read_text(encoding="utf-8")
    assert "默认对所有玩家开放" in workspace
    assert 'ctx.every(`pong-ball-${matchId}`' in workspace
    assert 'ctx.stop(`pong-ball-${matchId}`)' in workspace

    court = next(code for code in _examples() if "court:start" in code)
    assert "source.id" in court and "ctx.every(key," in court and "ctx.stop(key)" in court
    for code in _examples():
        if "court:start" in code or "__ev.block" in code:
            assert "OWNER_NAME" not in code


def test_item_use_example_does_not_claim_to_detect_holding() -> None:
    text = SKILL_FILE.read_text(encoding="utf-8")
    example = next(section for section in text.split("### ") if "world.afterEvents.itemUse" in section)

    assert 'source.name !== "OWNER_NAME"' in example
    assert "subscribe_js" in example
    assert "put_js_deployment" not in text.split("## 示例", 1)[1]
    assert "world.afterEvents.itemUse" in example
    assert "__ev.beforeItemStack" in example
    assert "不能把右键任意方块当作等价替代" in example
    assert "延时后执行不能证明" in example
    assert "ctx.after(20" not in example


@pytest.mark.parametrize("code", _examples())
def test_every_skill_example_passes_shared_guards(code: str) -> None:
    rules = load_guard_rules(RULES_FILE)

    violation = check_code(code, rules)

    assert violation is None, violation.detail if violation else ""


def test_build_skills_rejects_missing_directory(tmp_path: Path) -> None:
    with pytest.raises(SkillConfigurationError, match="skills directory not found"):
        build_skills(root=tmp_path)


@pytest.mark.asyncio
async def test_invalid_skill_frontmatter_is_a_deployment_error(
    tmp_path: Path,
) -> None:
    skill_dir = tmp_path / "skills" / "broken"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: broken\n---\nbody without description\n", encoding="utf-8"
    )

    skills = build_skills(root=tmp_path)
    with pytest.raises(SkillConfigurationError, match="invalid Agent Skill.*broken"):
        await load_skill_catalog(skills)


@pytest.mark.asyncio
async def test_empty_skill_directory_is_a_deployment_error(tmp_path: Path) -> None:
    (tmp_path / "skills").mkdir()

    skills = build_skills(root=tmp_path)
    with pytest.raises(SkillConfigurationError, match="no Agent Skill"):
        await load_skill_catalog(skills)


# ---------------------------------------------------------------------------
# 目录文本与 read_skill
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_catalog_text_lists_names_and_descriptions_only() -> None:
    catalog = await load_skill_catalog(build_skills())

    tools = {
        "read_skill",
        "execute_js", "subscribe_js", "unsubscribe_js", "list_js_subscriptions"
    }
    text = skill_catalog_text(catalog, available_tools=tools, is_admin=True)

    assert "read_skill" in text
    assert "- dynamic-js：" in text
    assert next(skill.description for skill in catalog.skills if skill.name == "dynamic-js") in text
    # 目录只给摘要，正文不进入系统提示。
    assert "ctx.repeat(n, fn)" not in text
    assert "script-workspace" not in text
    assert "addon-export" not in text


@pytest.mark.asyncio
async def test_catalog_text_hides_all_skills_without_runtime_capabilities() -> None:
    catalog = await load_skill_catalog(build_skills())

    assert skill_catalog_text(catalog) == ""
    assert skill_catalog_text(catalog, available_tools=set(), is_admin=True) == ""
    assert skill_catalog_text(
        catalog,
        available_tools={"execute_js", "subscribe_js", "unsubscribe_js"},
        is_admin=True,
    ) == ""


@pytest.mark.asyncio
async def test_model_skills_returns_rendered_body() -> None:
    catalog = await load_skill_catalog(build_skills())

    bodies = model_skills(catalog)

    assert set(bodies) == {"addon-export", "dynamic-js", "script-workspace"}
    assert "ctx.repeat(n, fn)" in bodies["dynamic-js"]
    assert "ctx.cmd(command)" in bodies["dynamic-js"]
    assert "script-workspace" in bodies["dynamic-js"]
    assert "本轮结束自动清理" in bodies["dynamic-js"]
    workspace = bodies["script-workspace"]
    for term in (
        "workspace_status", "src/main.ts", "FILE_CHANGED", "pong", "paint", "原作用域",
        "deployment_id", 'lifecycle="persistent"', 'target="schedule"', 'target="world"',
        "check_only=true", "SIZE_EXCEEDED", "预检失败", 'entry="players/Alex/pong.ts"',
        "storage_remaining_bytes", "source_changed", "compile_hash", "核对已停止再发布",
    ):
        assert term in workspace
    for term in ("主入口", "内联脚本", "不改入口", "mcaddon_path", 'mode="dev"', "warnings"):
        assert term in bodies["addon-export"]
    assert "ctx.cmd" not in bodies["script-workspace"]
    for body in bodies.values():
        assert "workspace_lock" not in body and "workspace_unlock" not in body
    for name in ("dynamic-js", "script-workspace"):
        body = bodies[name]
        assert "eval_registry" not in body
        assert 'list_js_runtime(target="world")' in body
        assert 'list_js_runtime(target="schedule")' in body
        assert "只启用一个列表" in body
        assert "list_js_subscriptions" in body and "list_js_deployments" in body
        assert "查询工具不可用或列表截断" in body and "无法核实" in body


@pytest.mark.asyncio
async def test_workspace_examples_use_explicit_lifecycles_and_stable_ids() -> None:
    catalog = await load_skill_catalog(build_skills())
    workspace = model_skills(catalog)["script-workspace"]
    examples = re.findall(r"`run_workspace\((.*?)\)`", workspace)
    entry = 'entry="players/Alex/pong.ts"'
    assert any(entry in call and "check_only=true" in call for call in examples)
    runs = [call for call in examples if "check_only=true" not in call]
    assert all("deployment_id=" in call and "lifecycle=" in call for call in runs)
    assert entry in runs[0] and 'lifecycle="persistent"' in runs[0]
    assert any("entry=" not in call and 'lifecycle="persistent"' in call for call in runs)
    assert any(
        "临时试玩" in line and 'lifecycle="schedule"' in line for line in workspace.splitlines()
    )


@pytest.mark.asyncio
async def test_skill_selection_follows_admin_and_current_tool_set() -> None:
    catalog = await load_skill_catalog(build_skills())
    dynamic_tools = {
        "read_skill",
        "execute_js", "subscribe_js", "unsubscribe_js", "list_js_subscriptions"
    }
    workspace_tools = {
        "read_skill",
        "read_file", "read_many_files", "list_directory", "search", "write_file",
        "edit_file", "create_directory",
        "workspace_status",
    }

    assert available_model_skills(
        catalog, available_tools=dynamic_tools, is_admin=False
    ) == {}
    assert set(available_model_skills(
        catalog, available_tools=dynamic_tools, is_admin=True
    )) == {"dynamic-js"}
    assert set(available_model_skills(
        catalog, available_tools=workspace_tools, is_admin=True
    )) == {"script-workspace"}
    assert set(available_model_skills(
        catalog,
        available_tools=workspace_tools | {"export_workspace"},
        is_admin=True,
    )) == {"script-workspace", "addon-export"}


@pytest.mark.asyncio
async def test_custom_skills_are_public_without_admin_tools(tmp_path: Path) -> None:
    for name, extra in (
        ("general", ""),
        ("not-model-invocable", "disable-model-invocation: true\n"),
        ("dynamic-js", ""),
    ):
        directory = tmp_path / "skills" / name
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: test guide\n{extra}---\n正文\n",
            encoding="utf-8",
        )
    catalog = await load_skill_catalog(build_skills(root=tmp_path))

    assert set(available_model_skills(
        catalog, available_tools={"read_skill", "execute_js"}, is_admin=False,
    )) == {"general"}
    assert set(available_model_skills(
        catalog, available_tools={"read_skill"}, is_admin=True,
    )) == {"general"}
    assert set(available_model_skills(
        catalog, available_tools={"read_skill", "execute_js"}, is_admin=True,
    )) == {"general", "dynamic-js"}
    assert available_model_skills(
        catalog, available_tools={"execute_js"}, is_admin=True,
    ) == {}


def _tool_ctx(
    skills: dict[str, str], *, is_admin: bool = True, workspace: WorkspaceRuntime | None = None,
) -> RunContext[AgentDeps]:
    deps = AgentDeps(
        connection_id=uuid4(),
        player_name="Alex",
        snapshots=SnapshotBinding(),
        world=WorldBinding(),
        wiki=UnavailableWikiGateway(),
        skills=skills,
        is_admin=is_admin,
        workspace_runtime=workspace,
    )
    model = FunctionModel(lambda messages, info: ModelResponse(parts=[]))
    return RunContext(deps=deps, model=model, usage=RunUsage())


@pytest.mark.asyncio
async def test_read_skill_returns_body_for_known_skill() -> None:
    ctx = _tool_ctx({"dynamic-js": "# Skill: dynamic-js\n正文"})

    result = await read_skill(ctx, " dynamic-js ")

    assert result == {
        "ok": True,
        "status": "loaded",
        "name": "dynamic-js",
        "instructions": "# Skill: dynamic-js\n正文",
    }


@pytest.mark.asyncio
async def test_read_skill_rejects_unknown_name_and_lists_available() -> None:
    ctx = _tool_ctx({"dynamic-js": "正文", "other": "其它"})

    result = await read_skill(ctx, "missing")

    assert result["ok"] is False
    assert result["reason"] == "UNKNOWN_SKILL"
    assert "missing" in str(result["message"])
    assert result["available"] == ["dynamic-js", "other"]


@pytest.mark.asyncio
async def test_read_skill_with_no_skills_available() -> None:
    result = await read_skill(_tool_ctx({}), "dynamic-js")

    assert result["ok"] is False
    assert result["available"] == []


@pytest.mark.asyncio
async def test_read_skill_enforces_player_permission_and_feature_availability(
    tmp_path: Path,
) -> None:
    skills = {
        "dynamic-js": "动态",
        "script-workspace": "工作区",
        "addon-export": "导出",
    }

    skills["general"] = "通用指南"
    non_admin_ctx = _tool_ctx(skills, is_admin=False)
    for name in ("dynamic-js", "script-workspace", "addon-export"):
        non_admin = await read_skill(non_admin_ctx, name)
        assert non_admin["ok"] is False
        assert non_admin["available"] == ["general"]
    assert not non_admin_ctx.deps.dynamic_js_guide_read
    public = await read_skill(non_admin_ctx, "general")
    assert public["ok"] is True
    assert public["instructions"] == "通用指南"
    no_workspace = await read_skill(_tool_ctx(skills), "script-workspace")
    assert no_workspace["ok"] is False
    settings = Settings()
    settings.agent.workspace.enabled = True
    settings.agent.workspace.root_dir = tmp_path / "ws"
    workspace = build_workspace(settings)
    assert workspace is not None
    no_exporter = await read_skill(_tool_ctx(skills, workspace=workspace), "addon-export")
    assert no_exporter["ok"] is False
