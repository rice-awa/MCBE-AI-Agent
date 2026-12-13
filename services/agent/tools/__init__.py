"""Agent 工具包：工具定义、共享依赖与工具管理器。

按职责分模块：``deps``（``AgentDeps``）、``world``、``command``、``wiki``
（工具实现）、``manager``（注册表与启用/禁用）。工具函数在
``manager.TOOL_REGISTRY`` 登记，由 ``ToolManager`` 交给 ``build_agent``。
"""

from services.agent.tools.command import run_command
from services.agent.tools.deps import AgentDeps
from services.agent.tools.dynamic_js import (
    delete_js_deployment,
    disable_js_deployment,
    execute_js,
    list_js_deployments,
    list_js_subscriptions,
    put_js_deployment,
    subscribe_js,
    unsubscribe_js,
)
from services.agent.tools.export import export_workspace
from services.agent.tools.manager import (
    TOOL_REGISTRY,
    ToolConfigurationError,
    ToolFunc,
    ToolManager,
    ToolSpec,
)
from services.agent.tools.run_workspace import run_workspace
from services.agent.tools.skills import read_skill
from services.agent.tools.todo import todo
from services.agent.tools.wiki import wiki_get_page, wiki_search
from services.agent.tools.workspace import (
    workspace_lock,
    workspace_status,
    workspace_unlock,
)
from services.agent.tools.world import (
    find_entities,
    get_inventory_snapshot,
    get_look_block,
    get_player_snapshot,
)

__all__ = [
    "TOOL_REGISTRY",
    "AgentDeps",
    "ToolConfigurationError",
    "ToolFunc",
    "ToolManager",
    "ToolSpec",
    "delete_js_deployment",
    "disable_js_deployment",
    "execute_js",
    "export_workspace",
    "find_entities",
    "get_inventory_snapshot",
    "get_look_block",
    "get_player_snapshot",
    "list_js_deployments",
    "list_js_subscriptions",
    "read_skill",
    "run_workspace",
    "run_command",
    "put_js_deployment",
    "subscribe_js",
    "todo",
    "unsubscribe_js",
    "wiki_get_page",
    "wiki_search",
    "workspace_lock",
    "workspace_status",
    "workspace_unlock",
]
