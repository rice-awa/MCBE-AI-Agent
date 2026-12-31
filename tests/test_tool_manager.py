"""工具管理器的离线测试：注册表、解析规则与未启用说明。"""

from __future__ import annotations

from pathlib import Path

import pytest
from structlog.testing import capture_logs

from config.settings import AgentConfig
from services.agent.tools import (
    TOOL_REGISTRY,
    ToolConfigurationError,
    ToolManager,
)

ROOT = Path(__file__).resolve().parents[1]
GUARDS_FILE = (
    ROOT
    / "MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json"
)

EXPECTED_ORDER = [
    "get_player_snapshot",
    "get_look_block",
    "get_inventory_snapshot",
    "find_entities",
    "run_command",
    "wiki_search",
    "wiki_get_page",
    "read_skill",
    "todo",
    "execute_js",
    "subscribe_js",
    "unsubscribe_js",
    "list_js_subscriptions",
    "put_js_deployment",
    "list_js_deployments",
    "disable_js_deployment",
    "delete_js_deployment",
    "workspace_status",
    "export_workspace",
    "run_workspace",
]
DYNAMIC_JS_TOOLS = {
    "execute_js",
    "subscribe_js",
    "unsubscribe_js",
    "list_js_subscriptions",
    "put_js_deployment",
    "list_js_deployments",
    "disable_js_deployment",
    "delete_js_deployment",
}
WORKSPACE_TOOLS = {
    "workspace_status",
    "run_workspace",
}
EXPORT_TOOLS = {"export_workspace"}
FORCED_DISABLED_BY_DEFAULT = tuple(
    name
    for name in EXPECTED_ORDER
    if name in DYNAMIC_JS_TOOLS | WORKSPACE_TOOLS | EXPORT_TOOLS
)
BASE_TOOLS = [
    name
    for name in EXPECTED_ORDER
    if name not in DYNAMIC_JS_TOOLS
    and name not in WORKSPACE_TOOLS
    and name not in EXPORT_TOOLS
]


def _manager(**overrides: object) -> ToolManager:
    return ToolManager.from_settings(AgentConfig.model_validate(overrides))


def _names(manager: ToolManager) -> list[str]:
    return [func.__name__ for func in manager.functions()]


def test_registry_names_match_functions_and_keep_order() -> None:
    assert [spec.name for spec in TOOL_REGISTRY] == EXPECTED_ORDER
    assert [spec.func.__name__ for spec in TOOL_REGISTRY] == EXPECTED_ORDER


def test_default_config_registers_every_tool_in_registry_order() -> None:
    manager = _manager()

    assert _names(manager) == BASE_TOOLS
    assert manager.disabled_names() == FORCED_DISABLED_BY_DEFAULT
    assert "本次未启用以下工具" in manager.disabled_prompt_note()


def test_disabled_tools_removes_named_tools() -> None:
    manager = _manager(disabled_tools=["run_command"])

    assert _names(manager) == [
        name for name in BASE_TOOLS if name != "run_command"
    ]
    assert manager.disabled_names() == (
        "run_command",
        *FORCED_DISABLED_BY_DEFAULT,
    )
    assert manager.disabled_prompt_note() == (
        "本次未启用以下工具：run_command、execute_js、subscribe_js、"
        "unsubscribe_js、list_js_subscriptions、put_js_deployment、"
        "list_js_deployments、disable_js_deployment、delete_js_deployment、"
        "workspace_status。"
        "不要尝试调用，也不要声称已经调用；"
        "需要它们才能回答时，直接说明这些工具未启用。"
    )
    # 导出开关关闭是部署选择，提示词不提及，但 info / 审计仍能看到。
    assert "export_workspace" in manager.disabled_names()
    assert "export_workspace" not in manager.disabled_prompt_note()


def test_enabled_tools_takes_precedence_over_disabled_tools() -> None:
    with capture_logs() as logs:
        manager = _manager(
            enabled_tools=["wiki_search"], disabled_tools=["wiki_search"]
        )

    assert _names(manager) == ["wiki_search"]
    assert manager.disabled_names() == tuple(
        name for name in EXPECTED_ORDER if name != "wiki_search"
    )
    assert any(
        entry.get("log_level") == "warning"
        and entry.get("event") == "agent_disabled_tools_ignored"
        for entry in logs
    )


def test_enabled_tools_keeps_registry_order_and_folds_duplicates() -> None:
    manager = _manager(
        enabled_tools=["wiki_get_page", "wiki_search", "wiki_search"]
    )

    assert _names(manager) == ["wiki_search", "wiki_get_page"]


def test_disabled_tools_folds_duplicates() -> None:
    manager = _manager(disabled_tools=["run_command", "run_command"])

    assert _names(manager) == [
        name for name in BASE_TOOLS if name != "run_command"
    ]


def test_empty_enabled_tools_registers_nothing() -> None:
    manager = _manager(enabled_tools=[])

    assert manager.functions() == []
    assert manager.disabled_names() == tuple(EXPECTED_ORDER)
    assert "本次未启用以下工具" in manager.disabled_prompt_note()


def test_unknown_name_in_disabled_tools_fails() -> None:
    with pytest.raises(ToolConfigurationError) as excinfo:
        _manager(disabled_tools=["run_commands"])

    message = str(excinfo.value)
    assert "agent.disabled_tools" in message
    assert "run_commands" in message
    for name in EXPECTED_ORDER:
        assert name in message


def test_unknown_name_in_enabled_tools_fails() -> None:
    with pytest.raises(ToolConfigurationError) as excinfo:
        _manager(enabled_tools=["wiki_search", "wiki_fetch"])

    message = str(excinfo.value)
    assert "agent.enabled_tools" in message
    unknown_part, _, available_part = message.partition("可用工具")
    assert "wiki_fetch" in unknown_part
    assert "wiki_search" not in unknown_part
    assert "wiki_search" in available_part


def test_unknown_name_is_rejected_even_when_enabled_tools_wins() -> None:
    with pytest.raises(ToolConfigurationError, match="agent.disabled_tools"):
        _manager(enabled_tools=["wiki_search"], disabled_tools=["nope"])


def test_disabled_prompt_note_lists_every_disabled_tool() -> None:
    manager = _manager(disabled_tools=["run_command", "wiki_get_page"])

    assert manager.disabled_names() == (
        "run_command",
        "wiki_get_page",
        "execute_js",
        "subscribe_js",
        "unsubscribe_js",
        "list_js_subscriptions",
        "put_js_deployment",
        "list_js_deployments",
        "disable_js_deployment",
        "delete_js_deployment",
        "workspace_status",
        "export_workspace",
        "run_workspace",
    )
    assert (
        "本次未启用以下工具：run_command、wiki_get_page、execute_js、"
        "subscribe_js、unsubscribe_js、list_js_subscriptions、put_js_deployment、"
        "list_js_deployments、disable_js_deployment、delete_js_deployment、"
        "workspace_status。"
    ) in manager.disabled_prompt_note()
    assert "export_workspace" in manager.disabled_names()
    assert "export_workspace" not in manager.disabled_prompt_note()


def test_export_note_is_listed_when_only_unselected() -> None:
    manager = _manager(
        enabled_tools=["wiki_search"],
        workspace={
            "enabled": True,
            "export": {
                "enabled": True,
                "template_dir": str(
                    ROOT / "config" / "templates" / "addon"
                ),
            },
        },
    )

    assert "export_workspace" in manager.disabled_names()
    assert "export_workspace" in manager.disabled_prompt_note()


def test_dynamic_js_disabled_forces_tools_off_even_when_enabled_tools_lists_them() -> None:
    with capture_logs() as logs:
        manager = _manager(
            enabled_tools=["wiki_search", "execute_js"],
            dynamic_js={"enabled": False},
        )

    assert _names(manager) == ["wiki_search"]
    assert set(manager.disabled_names()) == set(EXPECTED_ORDER) - {"wiki_search"}
    assert any(
        entry.get("event") == "dynamic_js_tools_forced_disabled"
        for entry in logs
    )


def test_dynamic_js_enabled_registers_tools(tmp_path: Path) -> None:
    manager = _manager(
        enabled_tools=sorted(DYNAMIC_JS_TOOLS),
        dynamic_js={
            "enabled": True,
            "guards_file": str(GUARDS_FILE),
            "audit_file": str(tmp_path / "dynamic_js_audit.jsonl"),
        },
    )

    assert {spec.name for spec in manager.enabled} == DYNAMIC_JS_TOOLS
    assert set(_names(manager)) == DYNAMIC_JS_TOOLS - {
        "list_js_deployments", "list_js_subscriptions",
    } | {"list_js_runtime"}
    assert manager.workspace_persist_allowed
    assert not _manager(
        dynamic_js={"enabled": True}, disabled_tools=["put_js_deployment"],
    ).workspace_persist_allowed


def test_workspace_disabled_forces_status_off() -> None:
    with capture_logs() as logs:
        manager = _manager(
            enabled_tools=["wiki_search", "workspace_status"],
        )

    assert _names(manager) == ["wiki_search"]
    assert "workspace_status" in manager.disabled_names()
    assert any(
        entry.get("event") == "workspace_tools_forced_disabled"
        for entry in logs
    )


def test_workspace_enabled_registers_status(tmp_path: Path) -> None:
    manager = _manager(
        enabled_tools=sorted(WORKSPACE_TOOLS),
        workspace={"enabled": True, "root_dir": str(tmp_path / "ws")},
    )

    assert _names(manager) == [
        name for name in EXPECTED_ORDER if name in WORKSPACE_TOOLS - {"run_workspace"}
    ]
    assert "workspace_status" not in manager.disabled_names()
