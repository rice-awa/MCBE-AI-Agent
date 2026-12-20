"""工具共享的运行期依赖。

``AgentDeps`` 由宿主在每次运行时绑定：身份、世界能力与命令策略都在这里注入，
工具本身不接收可自由选择的玩家名。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import UUID

from config.settings import DEFAULT_COMMAND_DENYLIST
from services.agent.contracts import (
    DynamicCodeBinding,
    DynamicCodeGateway,
    SnapshotGateway,
    WikiGateway,
    WorldGateway,
)
from services.agent.tool_feedback import ToolTiming
from services.agent.workspace_lock import WorkspaceLock

if TYPE_CHECKING:
    from services.agent.export.service import WorkspaceExporter
    from services.agent.progress import ProgressRun
    from services.agent.script_feedback import ScriptInbox
    from services.agent.steering import SteerInbox
    from services.agent.workspace import WorkspaceRuntime


@dataclass(slots=True)
class AgentDeps:
    """一次 Agent 运行绑定的身份与世界能力。"""

    connection_id: UUID
    player_name: str
    snapshots: SnapshotGateway
    world: WorldGateway
    wiki: WikiGateway
    request_id: str = ""
    conversation_id: str = ""
    # Fail closed: an unbound binding reports UNAVAILABLE instead of executing.
    dynamic_js: DynamicCodeGateway = field(default_factory=DynamicCodeBinding)
    # Fail closed: a run path that forgets to inject settings still gets the
    # default denylist instead of an unrestricted command channel.
    command_denylist: tuple[str, ...] = DEFAULT_COMMAND_DENYLIST
    # 本轮注入的 <system-reminder> 文本；None 表示不注入。
    reminder_text: str | None = None
    # harness 的 dynamic reminder 每个 model request 都会调用一次；标记保证一轮只注入一次。
    reminder_taken: bool = False
    script_inbox: ScriptInbox | None = None
    # 本轮活跃 run 的中途消息入口；为 None 时 SteeringCapability 不注入任何内容。
    steering: SteerInbox | None = None
    # 工作区管理员门禁：非管理员看不到文件工具，也调用不到锁工具。
    is_admin: bool = False
    # 世界级写锁；工作区关闭时为 None，写类文件工具也不会被注册。
    workspace_lock: WorkspaceLock | None = None
    # 本轮工具获取写租约后保存其凭据，旧任务不能释放后来代次的同名玩家租约。
    workspace_lease_token: str | None = None
    workspace_runtime: WorkspaceRuntime | None = None
    # 工作区导出服务；开关关闭时为 None（工具也已强制禁用，fail closed）。
    export_service: WorkspaceExporter | None = None
    # 持久化写入权限沿用 put_js_deployment 的工具开关；None 表示直接调用未经过工具门禁。
    workspace_persist_allowed: bool | None = None
    # 启动期解析出的 Skill 正文（名称 → 已渲染文本）；read_skill 只读这里。
    skills: Mapping[str, str] = field(default_factory=dict)
    progress: ProgressRun | None = None
    notify_execution: Callable[[str], Awaitable[None]] | None = None

    tool_timings: dict[str, ToolTiming] = field(default_factory=dict)

    def take_reminder(self) -> str | None:
        """取走本轮的提醒文本：第一次调用返回内容，之后一律 ``None``。"""

        if self.reminder_taken or not self.reminder_text:
            return None
        self.reminder_taken = True
        return self.reminder_text


__all__ = ["AgentDeps"]
