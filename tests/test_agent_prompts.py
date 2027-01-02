"""提示词文件加载与思考输出的离线测试。"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic_ai.messages import ToolReturnPart
from pydantic_ai.models.function import DeltaThinkingPart, DeltaToolCall, FunctionModel

from config.settings import Settings
from services.agent.application import AgentApplication
from services.agent.contracts import PlayerSnapshotOutcome, SnapshotStatus
from services.agent.events import RunCompleted, RunFailed, ThinkingDelta
from services.agent.prompts import PromptConfigurationError, load_system_prompt
from services.agent.providers import ModelRegistry

ROOT = Path(__file__).resolve().parents[1]


class _Snapshots:
    async def fetch_player_snapshot(
        self, connection_id: Any, player_name: str
    ) -> PlayerSnapshotOutcome:
        return PlayerSnapshotOutcome(
            status=SnapshotStatus.UNAVAILABLE,
            target=player_name,
            message="unavailable",
        )


class _Collector:
    def __init__(self) -> None:
        self.events: list[Any] = []
        self.done = asyncio.Event()

    async def __call__(self, event: Any) -> None:
        self.events.append(event)
        if isinstance(event, (RunCompleted, RunFailed)):
            self.done.set()


def _settings(
    tmp_path: Path,
    *,
    prompt_file: Path | None = None,
    show_thinking: bool = False,
    thinking_summary: bool | None = None,
) -> Settings:
    agent: dict[str, Any] = {
        "system_prompt_file": str(prompt_file or (ROOT / "prompts" / "system.md")),
        "show_thinking": show_thinking,
    }
    if thinking_summary is not None:
        agent["thinking_summary"] = thinking_summary
    return Settings.model_validate(
        {
            "providers": {
                "default": "main",
                "main": {
                    "protocol": "openai-chat-completions",
                    "model": "test-model",
                },
            },
            "storage": {"conversations_dir": str(tmp_path / "conversations")},
            "agent": agent,
        }
    )


# ---------------------------------------------------------------------------
# 加载器
# ---------------------------------------------------------------------------


def test_load_system_prompt_reads_single_file_and_strips(tmp_path: Path) -> None:
    prompt_file = tmp_path / "system.md"
    prompt_file.write_text("  第一段\n第二段  \n", encoding="utf-8")

    assert load_system_prompt(prompt_file) == "第一段\n第二段"


def test_load_system_prompt_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(PromptConfigurationError, match="not found"):
        load_system_prompt(tmp_path / "missing.md")


def test_load_system_prompt_rejects_directory_path(tmp_path: Path) -> None:
    prompt_dir = tmp_path / "prompts"
    prompt_dir.mkdir()

    with pytest.raises(PromptConfigurationError, match="not found"):
        load_system_prompt(prompt_dir)


def test_load_system_prompt_rejects_blank_file(tmp_path: Path) -> None:
    prompt_file = tmp_path / "system.md"
    prompt_file.write_text(" \n\t", encoding="utf-8")

    with pytest.raises(PromptConfigurationError, match="empty"):
        load_system_prompt(prompt_file)


def test_system_prompt_prioritizes_player_outcomes_and_verified_effects() -> None:
    prompt = load_system_prompt(ROOT / "prompts" / "system.md")

    for required in (
        "先回答他现在最关心的事",
        "查世界用只读工具",
        "只用本轮可用的能力",
        "当前上下文已有完整指南就直接用",
        "临时订阅在本轮结束时清理",
        "看到效果后再说成功",
        "世界重载后不恢复",
        'target="schedule"',
        "先查原部署的触发和报错记录",
        "玩家主动要代码、排障或教学时",
        "不使用 Markdown 或 emoji",
    ):
        assert required in prompt

    for terms in (
        ("工作区", "动态 JS", "可重复使用", "同世界所有玩家"),
        ("谁触发", "不硬编码", "按玩家隔离", "按场次"),
        ("只对本人", "说明冲突", "一次性操作只作用于请求的目标"),
        ("一次性", "不带 deployment_id", "execute_js"),
        ("道具", "优先", "工作区", "TypeScript"),
        ("run_workspace", "默认", 'lifecycle="persistent"', "稳定", "deployment_id"),
        ("独立", "entry", "整包"),
        ("明确", "临时试玩", 'lifecycle="schedule"'),
        ("更新", "原作用域", "ID"),
        ("切换", "查旧实例", "停旧", "核对已停止", "再发布"),
        ("list_js_runtime", 'target="world"', 'target="schedule"'),
        ("workspace_status(entry=", "编译版本"),
        ("只检查", "run_workspace(check_only=true)"),
        ("导出", "主入口", ".mcaddon", "源码"),
        ("FILE_CHANGED", "重读"),
    ):
        assert any(all(term in line for term in terms) for line in prompt.splitlines()), terms


# ---------------------------------------------------------------------------
# 运行期装配
# ---------------------------------------------------------------------------


async def _run_app(
    tmp_path: Path,
    *,
    prompt_file: Path | None = None,
    show_thinking: bool = False,
    stream: Any,
) -> tuple[_Collector, list[str]]:
    seen_instructions: list[str] = []

    async def recording_stream(messages: Any, info: Any) -> Any:
        seen_instructions.append(info.instructions or "")
        async for item in stream(messages, info):
            yield item

    settings = _settings(
        tmp_path, prompt_file=prompt_file, show_thinking=show_thinking
    )
    app = AgentApplication(
        settings,
        _Snapshots(),
        model_factory=lambda config: FunctionModel(
            stream_function=recording_stream, model_name=config.model
        ),
    )
    collector = _Collector()
    result = app.submit(
        connection_id=uuid4(),
        player_name="Alice",
        conversation_id=None,
        text="你好",
        sink=collector,
    )
    assert result.accepted is True
    await asyncio.wait_for(collector.done.wait(), timeout=5)
    await app.shutdown()
    return collector, seen_instructions


@pytest.mark.asyncio
async def test_application_runs_with_markdown_instructions(tmp_path: Path) -> None:
    prompt_file = tmp_path / "prompts" / "system.md"
    prompt_file.parent.mkdir()
    prompt_file.write_text("身份与风格", encoding="utf-8")

    async def stream(messages: Any, info: Any) -> Any:
        yield "收到。"

    collector, seen = await _run_app(
        tmp_path, prompt_file=prompt_file, stream=stream
    )

    assert len(seen) == 1
    assert seen[0].startswith("身份与风格")
    assert "本次未启用以下工具" in seen[0]
    completed = collector.events[-1]
    assert isinstance(completed, RunCompleted)
    assert completed.text == "收到。"


@pytest.mark.asyncio
async def test_thinking_is_emitted_only_when_enabled(tmp_path: Path) -> None:
    async def stream(messages: Any, info: Any) -> Any:
        yield {0: DeltaThinkingPart(content="先想")}
        yield {0: DeltaThinkingPart(content="一想。")}
        yield "答案。"

    enabled, _ = await _run_app(tmp_path, show_thinking=True, stream=stream)
    thinking = [event for event in enabled.events if isinstance(event, ThinkingDelta)]
    assert "".join(event.text for event in thinking) == "先想一想。"
    assert isinstance(enabled.events[-1], RunCompleted)
    assert enabled.events[-1].text == "答案。"

    disabled, _ = await _run_app(tmp_path, show_thinking=False, stream=stream)
    assert not any(
        isinstance(event, ThinkingDelta) for event in disabled.events
    )
    assert isinstance(disabled.events[-1], RunCompleted)
    assert disabled.events[-1].text == "答案。"


# ---------------------------------------------------------------------------
# Skill 目录、读取与撤权
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("dynamic_js", "disabled", "listing"),
    [
        (False, [], None),
        (True, [], "list_js_runtime"),
        (True, ["list_js_subscriptions"], "list_js_deployments"),
        (True, ["list_js_deployments"], "list_js_subscriptions"),
        (True, ["list_js_deployments", "list_js_subscriptions"], None),
    ],
)
async def test_chat_tools_follow_player_and_revocation(
    tmp_path: Path, dynamic_js: bool, disabled: list[str], listing: str | None,
) -> None:
    settings = _settings(tmp_path)
    settings.auth.admins = ["Alice"]
    settings.agent.mcp.enabled = False
    settings.agent.workspace.enabled = False
    settings.agent.dynamic_js.enabled = dynamic_js
    settings.agent.disabled_tools = disabled
    base = {
        "get_player_snapshot", "get_look_block", "get_inventory_snapshot", "find_entities",
        "run_command", "wiki_search", "wiki_get_page", "read_skill", "todo",
    }
    extra = {
        "execute_js", "put_js_deployment", "disable_js_deployment",
        "delete_js_deployment",
    }
    if listing:
        extra.add(listing)
    seen: list[tuple[list[str], str]] = []

    async def stream(messages: Any, info: Any) -> Any:
        for tool in info.function_tools:
            if tool.name == "list_js_runtime":
                target = tool.parameters_json_schema["properties"]["target"]
                assert set(target["enum"]) == {"world", "schedule", "all"}
                assert target["default"] == "all"
        seen.append(([tool.name for tool in info.function_tools], info.instructions or ""))
        yield "你好"

    app = AgentApplication(
        settings, _Snapshots(), model_factory=lambda _: FunctionModel(stream_function=stream)
    )
    connection_id = uuid4()
    await app.start()
    try:
        for player, admin in [("Alice", True), ("Bob", False), ("Alice", False)]:
            if player == "Alice" and not admin:
                settings.auth.admins = []
            collector = _Collector()
            app.submit(
                connection_id=connection_id, player_name=player, conversation_id=None,
                text="你好", sink=collector,
            )
            await asyncio.wait_for(collector.done.wait(), timeout=5)
            assert isinstance(collector.events[-1], RunCompleted)
            tools, prompt = seen.pop()
            has_js = admin and dynamic_js
            assert sorted(tools) == sorted(base | extra if has_js else base)
            assert ("- dynamic-js：" in prompt) == has_js
    finally:
        await app.shutdown()


@pytest.mark.parametrize(
    ("enabled", "disabled", "read_enabled"),
    [
        (None, [], True),
        (["read_skill"], [], True),
        (None, ["read_skill"], False),
        (["wiki_search"], [], False),
    ],
)
async def test_non_admin_reads_custom_skill_without_unlocking_admin_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    enabled: list[str] | None, disabled: list[str], read_enabled: bool,
) -> None:
    shutil.copytree(ROOT / "skills", tmp_path / "skills")
    public_skill = tmp_path / "skills" / "general"
    public_skill.mkdir()
    (public_skill / "SKILL.md").write_text(
        "---\nname: general\ndescription: 通用指南\n---\n公开正文\n", encoding="utf-8",
    )
    monkeypatch.setattr("services.agent.skills.REPO_ROOT", tmp_path)
    settings = _settings(tmp_path)
    settings.auth.admins = ["Alice"]
    settings.agent.mcp.enabled = False
    settings.agent.dynamic_js.enabled = True
    settings.agent.workspace.enabled = True
    settings.agent.workspace.root_dir = tmp_path / "ws"
    settings.agent.workspace.export.enabled = True
    settings.agent.enabled_tools = enabled
    settings.agent.disabled_tools = disabled
    calls: list[str] = []
    replies: list[dict[str, Any]] = []
    seen: list[set[str]] = []
    admin_tools = {
        "execute_js", "subscribe_js", "unsubscribe_js", "put_js_deployment",
        "list_js_runtime", "list_js_deployments", "list_js_subscriptions",
        "disable_js_deployment", "delete_js_deployment", "run_workspace",
        "workspace_status", "export_workspace", "read_file", "write_file",
    }

    async def stream(messages: Any, info: Any) -> Any:
        offered = {tool.name for tool in info.function_tools}
        seen.append(offered)
        assert offered.isdisjoint(admin_tools)
        assert ("read_skill" in offered) == read_enabled
        instructions = info.instructions or ""
        assert ("- general：通用指南" in instructions) == read_enabled
        assert "公开正文" not in instructions
        for name in ("dynamic-js", "script-workspace", "addon-export"):
            assert f"- {name}：" not in instructions
        if read_enabled:
            if not calls:
                calls.append("general")
                yield {0: DeltaToolCall(name="read_skill", json_args='{"name":"general"}')}
                return
            replies.append(next(
                part.content for message in reversed(messages) for part in message.parts
                if isinstance(part, ToolReturnPart) and part.tool_name == "read_skill"
            ))
            if len(calls) == 1:
                calls.append("dynamic-js")
                yield {0: DeltaToolCall(name="read_skill", json_args='{"name":"dynamic-js"}')}
                return
        yield "完成"

    app = AgentApplication(
        settings, _Snapshots(), model_factory=lambda _: FunctionModel(stream_function=stream)
    )
    await app.start()
    try:
        collector = _Collector()
        app.submit(
            connection_id=uuid4(), player_name="Bob", conversation_id=None,
            text="查阅指南", sink=collector,
        )
        await asyncio.wait_for(collector.done.wait(), timeout=5)
        assert isinstance(collector.events[-1], RunCompleted)
        assert seen
        if read_enabled:
            assert calls == ["general", "dynamic-js"]
            assert replies[0]["status"] == "loaded"
            assert "公开正文" in replies[0]["instructions"]
            assert replies[1]["status"] == "rejected"
            assert replies[1]["available"] == ["general"]
            assert seen[0] == seen[1] == seen[2]
        else:
            assert calls == replies == []
    finally:
        await app.shutdown()


async def test_missing_dynamic_js_guide_keeps_allowlisted_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    shutil.copytree(ROOT / "skills/script-workspace", tmp_path / "skills/script-workspace")
    monkeypatch.setattr("services.agent.skills.REPO_ROOT", tmp_path)
    await _check_skill_access(
        tmp_path, ["read_skill", "workspace_status", "subscribe_js", "put_js_deployment"],
        [], "script-workspace", bound=True,
    )


@pytest.mark.parametrize(
    ("enabled", "disabled", "skill", "bound"),
    [
        (None, [], "script-workspace", True),
        (None, [], "dynamic-js", False),
        (None, [], "dynamic-js", True),
        (None, ["unsubscribe_js", "put_js_deployment"], "dynamic-js", True),
        (["read_skill", "execute_js"], [], "dynamic-js", True),
        (["read_skill", "run_workspace"], [], "script-workspace", True),
        (["read_skill", "export_workspace"], [], "addon-export", True),
        (["read_skill", "workspace_status"], [], "script-workspace", True),
        (["workspace_status"], [], None, True),
        (["subscribe_js", "unsubscribe_js", "put_js_deployment"], [], None, True),
        (None, ["read_skill"], None, True),
        (["read_skill", "run_workspace", "export_workspace"], [], None, False),
    ],
)
async def test_skill_access_tracks_offered_tools_and_revocation(
    tmp_path: Path, enabled: list[str] | None, disabled: list[str],
    skill: str | None, bound: bool,
) -> None:
    await _check_skill_access(tmp_path, enabled, disabled, skill, bound)


async def _check_skill_access(
    tmp_path: Path, enabled: list[str] | None, disabled: list[str],
    skill: str | None, bound: bool,
) -> None:
    class Snapshots(_Snapshots):
        async def world_identity(self, connection_id: Any) -> str | None:
            return world_id

    world_id = str(uuid4()) if bound else None
    settings = _settings(tmp_path)
    settings.auth.admins = ["Alice"]
    settings.agent.mcp.enabled = False
    settings.agent.dynamic_js.enabled = True
    settings.agent.workspace.enabled = True
    settings.agent.workspace.root_dir = tmp_path / "ws"
    settings.agent.workspace.export.enabled = True
    settings.agent.enabled_tools = enabled
    settings.agent.disabled_tools = disabled
    offered: set[str] = set()
    after_read: set[str] = set()
    descriptions: dict[str, str] = {}
    instructions: list[str] = []
    prompt = ""
    history: list[dict[str, Any]] = []
    result: object = None

    async def stream(messages: Any, info: Any) -> Any:
        nonlocal offered, prompt, history, result
        instructions.append(info.instructions or "")
        if not offered:
            descriptions.clear()
            descriptions.update({tool.name: tool.description or "" for tool in info.function_tools})
            offered = set(descriptions)
            parts = [part for message in messages for part in message.parts]
            prompt = (info.instructions or "") + "".join(
                part.content for part in parts if isinstance(getattr(part, "content", None), str)
            )
            history = [
                part.content for part in parts
                if isinstance(part, ToolReturnPart) and isinstance(part.content, dict)
            ]
            if "read_skill" in offered:
                yield {0: DeltaToolCall(
                    name="read_skill", json_args=json.dumps({"name": skill or "script-workspace"})
                )}
                return
        else:
            after_read.update(tool.name for tool in info.function_tools)
            result = next(
                part.content for message in reversed(messages) for part in message.parts
                if isinstance(part, ToolReturnPart) and part.tool_name == "read_skill"
            )
        yield "完成"

    app = AgentApplication(
        settings, Snapshots(), model_factory=lambda _: FunctionModel(stream_function=stream)
    )
    connection_id = uuid4()
    await app.start()
    try:
        # 再跑一轮同权限请求，确保上轮读过的指南不会让工具常驻。
        admins = (True, True, False) if skill == "dynamic-js" and bound else (True, False)
        for admin in admins:
            settings.auth.admins = ["Alice"] if admin else []
            offered.clear()
            after_read.clear()
            instructions.clear()
            result = None
            collector = _Collector()
            app.submit(
                connection_id=connection_id, player_name="Alice", conversation_id=None,
                text="查阅指南", sink=collector,
            )
            await asyncio.wait_for(collector.done.wait(), timeout=5)
            assert isinstance(collector.events[-1], RunCompleted)
            if admin and "read_skill" in disabled:
                assert "read_skill" not in offered
                assert "read_skill" not in descriptions["execute_js"]
                assert {"subscribe_js", "unsubscribe_js", "put_js_deployment"} <= offered
            if admin and bound and enabled:
                assert offered & {
                    "execute_js", "run_workspace", "export_workspace", "workspace_status",
                    "read_skill", "put_js_deployment", "list_js_runtime", "list_js_deployments",
                    "list_js_subscriptions", "subscribe_js", "unsubscribe_js",
                } == set(enabled)
            if not bound or not admin:
                assert offered.isdisjoint({"run_workspace", "export_workspace", "workspace_status"})
            hidden = {"subscribe_js", "unsubscribe_js"}
            if bound:
                hidden.add("put_js_deployment")
            if not admin or "- dynamic-js：" in instructions[0]:
                assert offered.isdisjoint(hidden)
            if skill and admin:
                allowed = hidden & set(enabled) if enabled is not None else hidden - set(disabled)
                unlocked = allowed if skill == "dynamic-js" else set()
                assert after_read == offered | unlocked
                assert isinstance(result, dict) and result.get("status") == "loaded", result
                assert result["name"] == skill and result["instructions"]
                assert len(instructions) == 2 and instructions[0] == instructions[1]
                assert f"- {skill}：" in instructions[0]
                assert prompt.count("可用 Skill（") == 1
                if enabled is None:
                    assert {"execute_js", "list_js_runtime"} <= offered
                    assert offered.isdisjoint({"list_js_deployments", "list_js_subscriptions"})
                    assert ("put_js_deployment" in offered) == (not bound)
                    assert ("run_workspace" in offered) == bound
                    assert ("- script-workspace：" in prompt) == bound
                    assert ("- addon-export：" in prompt) == bound
                summary = instructions[0].split(f"- {skill}：", 1)[1].splitlines()[0]
                terms = {
                    "dynamic-js": ("一次性", "诊断", "工作区", 'read_skill("dynamic-js")', "本轮"),
                    "script-workspace": ("单文件", "主入口", "整包", "持久", "临时试玩"),
                    "addon-export": ("主入口", ".mcaddon", "dev"),
                }
                for term in terms[skill]:
                    assert term in summary
            else:
                assert "可用 Skill（" not in prompt
                assert "用 read_skill" not in prompt
                read_enabled = "read_skill" in enabled if enabled is not None else (
                    "read_skill" not in disabled
                )
                assert ("read_skill" in offered) == read_enabled
                if read_enabled:
                    assert after_read == offered
                    assert isinstance(result, dict) and result.get("status") == "rejected"
                    assert result.get("available") == []
            if not admin:
                assert "execute_js" not in offered
            if not admin and skill:
                assert history[0]["instructions"] == "历史指南已省略。"
    finally:
        await app.shutdown()


# ---------------------------------------------------------------------------
# 思考设置
# ---------------------------------------------------------------------------


def test_show_thinking_does_not_write_thinking_summary() -> None:
    settings = Settings.model_validate(
        {"agent": {"thinking": "high", "show_thinking": True}}
    )
    registry = ModelRegistry(settings)

    mapped = registry.model_settings()

    assert mapped["thinking"] == "high"
    assert "thinking_summary" not in mapped


def test_thinking_summary_is_written_only_when_explicit() -> None:
    settings = Settings.model_validate(
        {"agent": {"thinking": True, "thinking_summary": False}}
    )
    registry = ModelRegistry(settings)

    assert registry.model_settings()["thinking_summary"] is False


def test_thinking_settings_defaults() -> None:
    settings = Settings()
    registry = ModelRegistry(settings)

    assert settings.agent.thinking is True
    assert settings.agent.thinking_summary is None
    assert settings.agent.show_thinking is False
    mapped = registry.model_settings()
    assert mapped["thinking"] is True
    assert "thinking_summary" not in mapped
