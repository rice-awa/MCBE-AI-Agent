"""工具管理器：注册表与配置期启用/禁用。

``TOOL_REGISTRY`` 是工具注册的唯一入口：新增工具 = 在包内加模块 + 在注册表追加
一行，``build_agent`` 不维护硬编码列表。开关来自 ``agent.enabled_tools`` /
``agent.disabled_tools``（配置期生效，改配置后重启）；``enabled_tools`` 存在时以它
为准。工具名是否合法在这里判断，Settings 只做形状规范化。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from config.logging import get_logger
from config.settings import AgentConfig
from services.agent.tools.command import run_command
from services.agent.tools.deployment_actions import (
    delete_js_deployment,
    disable_js_deployment,
)
from services.agent.tools.dynamic_js import (
    execute_js,
    list_js_deployments,
    list_js_runtime,
    list_js_subscriptions,
    put_js_deployment,
    subscribe_js,
    unsubscribe_js,
)
from services.agent.tools.export import export_workspace
from services.agent.tools.run_workspace import run_workspace
from services.agent.tools.skills import read_skill
from services.agent.tools.todo import todo
from services.agent.tools.wiki import wiki_get_page, wiki_search
from services.agent.tools.workspace import workspace_status
from services.agent.tools.world import (
    find_entities,
    get_inventory_snapshot,
    get_look_block,
    get_player_snapshot,
)

logger = get_logger(__name__)

ToolFunc = Callable[..., Awaitable[dict[str, object]]]

_DISABLED_NOTE = (
    "本次未启用以下工具：{names}。不要尝试调用，也不要声称已经调用；"
    "需要它们才能回答时，直接说明这些工具未启用。"
)


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """一个已注册工具：稳定工具名 + 工具函数。"""

    name: str
    func: ToolFunc


def _build_registry(*funcs: ToolFunc) -> tuple[ToolSpec, ...]:
    """按给定顺序构造注册表；工具名取 ``func.__name__`` 并拒绝重复。"""

    specs: list[ToolSpec] = []
    seen: set[str] = set()
    for func in funcs:
        name = func.__name__
        if name in seen:
            raise ValueError(f"工具名重复注册：{name}")
        seen.add(name)
        specs.append(ToolSpec(name=name, func=func))
    return tuple(specs)


# 注册顺序 = 默认注册顺序。
TOOL_REGISTRY: tuple[ToolSpec, ...] = _build_registry(
    get_player_snapshot,
    get_look_block,
    get_inventory_snapshot,
    find_entities,
    run_command,
    wiki_search,
    wiki_get_page,
    read_skill,
    todo,
    execute_js,
    subscribe_js,
    unsubscribe_js,
    list_js_subscriptions,
    put_js_deployment,
    list_js_deployments,
    disable_js_deployment,
    delete_js_deployment,
    workspace_status,
    export_workspace,
    run_workspace,
)

# ``agent.dynamic_js.enabled=false`` 是安全开关：即使 ``enabled_tools`` 显式
# 列出这些工具，也不注册它们。
DYNAMIC_JS_TOOL_NAMES = frozenset(
    {
        "execute_js",
        "subscribe_js",
        "unsubscribe_js",
        "list_js_subscriptions",
        "put_js_deployment",
        "list_js_deployments",
        "disable_js_deployment",
        "delete_js_deployment",
    }
)

# 同理：``agent.workspace.enabled=false`` 时工作区工具必须不可见。
_WORKSPACE_TOOL_NAMES = frozenset(
    {"workspace_status", "run_workspace"}
)

# ``agent.workspace.export.enabled=false`` 时导出工具必须不可见。
_EXPORT_TOOL_NAMES = frozenset({"export_workspace"})


def tool_permitted(name: str, nodes: frozenset[str]) -> bool:
    """复合工具只需有一个可用分支；调用时再按具体参数复核。"""
    if name == "run_command":
        return "mcai.command" in nodes
    if name == "put_js_deployment":
        return nodes.issuperset({"mcai.script", "mcai.script.deploy"})
    if name in DYNAMIC_JS_TOOL_NAMES or name == "list_js_runtime":
        return "mcai.script" in nodes
    if name in _WORKSPACE_TOOL_NAMES:
        return "mcai.workspace" in nodes
    if name in _EXPORT_TOOL_NAMES:
        return nodes.issuperset({"mcai.workspace", "mcai.workspace.export"})
    return True


class ToolConfigurationError(ValueError):
    """``agent.enabled_tools`` / ``agent.disabled_tools`` 配置非法。"""


def _validate_names(
    field: str, names: list[str] | None, available: dict[str, ToolSpec]
) -> set[str]:
    """返回去重后的工具名集合；出现未知工具名时抛 ``ToolConfigurationError``。"""

    if names is None:
        return set()
    unknown = sorted({name for name in names if name not in available})
    if unknown:
        raise ToolConfigurationError(
            f"agent.{field} 包含未知工具名：{', '.join(unknown)}；"
            f"可用工具：{', '.join(spec.name for spec in TOOL_REGISTRY)}"
        )
    return set(names)


@dataclass(frozen=True, slots=True)
class ToolManager:
    """一次启动解析出的工具集合：按注册表顺序的启用项与禁用项。

    ``hidden_note_names`` 是仅在提示词说明里隐去的禁用项；``disabled_names()``
    仍返回它们，供 ``info`` 与审计使用。
    """

    enabled: tuple[ToolSpec, ...]
    disabled: tuple[ToolSpec, ...]
    hidden_note_names: frozenset[str] = frozenset()

    @classmethod
    def from_settings(cls, config: AgentConfig) -> ToolManager:
        """按配置解析工具集合；未知工具名在此处（启动边界）失败。"""

        available = {spec.name: spec for spec in TOOL_REGISTRY}
        disabled_names = _validate_names(
            "disabled_tools", config.disabled_tools, available
        )
        enabled_names = _validate_names(
            "enabled_tools", config.enabled_tools, available
        )
        forced_disabled: set[str] = set()
        hidden_note_names: set[str] = set()
        if not config.dynamic_js.enabled:
            forced_disabled |= DYNAMIC_JS_TOOL_NAMES
            forced_disabled.add("run_workspace")
            hidden_note_names.add("run_workspace")
        if not config.workspace.enabled:
            forced_disabled |= _WORKSPACE_TOOL_NAMES
            hidden_note_names.add("run_workspace")
        if not config.workspace.export.enabled:
            forced_disabled |= _EXPORT_TOOL_NAMES
            # 导出开关关闭是部署选择，不是模型需要知道的能力缺口；提示词
            # 不提及，避免诱导模型尝试一个永远不可用的工具。
            hidden_note_names |= _EXPORT_TOOL_NAMES
        if config.enabled_tools is not None:
            if disabled_names:
                logger.warning(
                    "agent_disabled_tools_ignored",
                    reason="agent.enabled_tools 已设置，以它为准",
                    disabled_tools=sorted(disabled_names),
                )
            selected = enabled_names
            dynamic_requested = (
                set()
                if config.dynamic_js.enabled
                else DYNAMIC_JS_TOOL_NAMES & enabled_names
            )
            if dynamic_requested:
                logger.warning(
                    "dynamic_js_tools_forced_disabled",
                    reason="agent.dynamic_js.enabled=false",
                    tools=sorted(dynamic_requested),
                )
            workspace_requested = (
                set()
                if config.workspace.enabled
                else _WORKSPACE_TOOL_NAMES & enabled_names
            )
            if workspace_requested:
                logger.warning(
                    "workspace_tools_forced_disabled",
                    reason="agent.workspace.enabled=false",
                    tools=sorted(workspace_requested),
                )
            export_requested = (
                set()
                if config.workspace.export.enabled
                else _EXPORT_TOOL_NAMES & enabled_names
            )
            if export_requested:
                logger.warning(
                    "export_tools_forced_disabled",
                    reason="agent.workspace.export.enabled=false",
                    tools=sorted(export_requested),
                )
        else:
            selected = set(available) - disabled_names
        selected -= forced_disabled

        return cls(
            enabled=tuple(
                spec for spec in TOOL_REGISTRY if spec.name in selected
            ),
            disabled=tuple(
                spec for spec in TOOL_REGISTRY if spec.name not in selected
            ),
            hidden_note_names=frozenset(hidden_note_names),
        )

    @property
    def workspace_persist_allowed(self) -> bool:
        """用配置期授权判断持久化能力，独立于模型当步可见的内联写入工具。"""
        return any(spec.name == "put_js_deployment" for spec in self.enabled)

    def functions(self) -> list[ToolFunc]:
        """两个查询均获准时合并模型入口，单独启用的查询仍按原配置提供。"""
        functions = [spec.func for spec in self.enabled]
        if list_js_subscriptions in functions and list_js_deployments in functions:
            functions[functions.index(list_js_subscriptions)] = list_js_runtime
            functions.remove(list_js_deployments)
        return functions

    def disabled_names(self) -> tuple[str, ...]:
        return tuple(spec.name for spec in self.disabled)

    def disabled_prompt_note(self, nodes: frozenset[str] | None = None) -> str:
        """追加到系统提示词的未启用说明；没有需要说明的禁用工具时为空串。"""

        names = [
            name
            for name in self.disabled_names()
            if name not in self.hidden_note_names and (nodes is None or tool_permitted(name, nodes))
        ]
        if not names:
            return ""
        return _DISABLED_NOTE.format(names="、".join(names))


__all__ = [
    "DYNAMIC_JS_TOOL_NAMES",
    "TOOL_REGISTRY",
    "ToolConfigurationError",
    "ToolFunc",
    "ToolManager",
    "ToolSpec",
]
