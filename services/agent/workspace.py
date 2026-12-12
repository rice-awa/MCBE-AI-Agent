"""世界级工作区：Harness ``FileSystem`` 接入、管理员过滤与写锁门禁。

文件能力完全来自 ``pydantic_ai_harness.file_system.FileSystem``，本模块只负责：

* 解析并创建世界级单根目录；
* 把同一个根目录挂成每次运行的 workspace backend；
* 非管理员看不到文件工具与锁工具；
* 写类文件工具在未持有 ``WorkspaceLock`` 时返回 ``ToolFailed``。

多玩家隔离是提示词层的目录约定，不是 harness 沙箱。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import ToolFailed
from pydantic_ai.tools import RunContext
from pydantic_ai.toolsets import AbstractToolset, ToolsetTool, WrapperToolset
from pydantic_ai.workspaces import LocalWorkspaceBackend
from pydantic_ai_harness.file_system import DEFAULT_TOOL_NAMES, FileSystem

from config.settings import Settings
from services.agent.tools.deps import AgentDeps
from services.agent.workspace_lock import WORKSPACE_LOCK_TOOL_NAMES, WorkspaceLock

#: Harness 默认注册的八个文件工具。
FILE_TOOL_NAMES: frozenset[str] = frozenset(DEFAULT_TOOL_NAMES)

#: 需要持有写锁才能调用的文件工具。
WRITE_FILE_TOOL_NAMES: frozenset[str] = frozenset(
    {"write_file", "edit_file", "create_directory"}
)

#: 导出工具同样只对管理员可见；服务层还会再查一次 ``is_admin``。
EXPORT_TOOL_NAMES: frozenset[str] = frozenset({"export_workspace"})

#: 非管理员看不到的全部工作区工具（文件工具 + 三个锁工具 + 导出工具）。
WORKSPACE_TOOL_NAMES: frozenset[str] = (
    FILE_TOOL_NAMES | WORKSPACE_LOCK_TOOL_NAMES | EXPORT_TOOL_NAMES
)

LOCK_REQUIRED_MESSAGE = "先调用 workspace_lock 获取工作区写锁，再修改工作区文件。"


class WorkspaceConfigurationError(RuntimeError):
    """工作区目录无法创建或不可用；``serve`` 在监听前退出。"""


def resolve_workspace_root(root_dir: Path | str) -> Path:
    """把配置里的根目录解析成绝对路径（相对路径基于当前工作目录）。"""

    root = Path(root_dir).expanduser()
    if not root.is_absolute():
        root = Path.cwd() / root
    return root.resolve()


def _is_admin(ctx: RunContext[Any]) -> bool:
    deps = getattr(ctx, "deps", None)
    return bool(getattr(deps, "is_admin", False))


def _player_name(ctx: RunContext[Any]) -> str:
    deps = getattr(ctx, "deps", None)
    return str(getattr(deps, "player_name", "") or "")


@dataclass
class WorkspaceToolsetGuard(WrapperToolset[AgentDeps]):
    """对已组装工具集做工作区门禁。

    ``get_tools`` 对非管理员隐藏全部工作区工具；``call_tool`` 对写类文件工具检查
    写锁。其余工具原样透传。
    """

    lock: WorkspaceLock

    async def get_tools(
        self, ctx: RunContext[AgentDeps]
    ) -> dict[str, ToolsetTool[AgentDeps]]:
        tools = await self.wrapped.get_tools(ctx)
        if _is_admin(ctx):
            return tools
        return {
            name: tool
            for name, tool in tools.items()
            if name not in WORKSPACE_TOOL_NAMES
        }

    async def call_tool(
        self,
        name: str,
        tool_args: dict[str, Any],
        ctx: RunContext[AgentDeps],
        tool: ToolsetTool[AgentDeps],
    ) -> Any:
        if name in WORKSPACE_TOOL_NAMES and not _is_admin(ctx):
            raise ToolFailed("工作区工具仅管理员可用。")
        if name in WRITE_FILE_TOOL_NAMES:
            lock = getattr(ctx.deps, "workspace_lock", None) or self.lock
            if not await lock.held_by(_player_name(ctx)):
                raise ToolFailed(LOCK_REQUIRED_MESSAGE)
        return await super().call_tool(name, tool_args, ctx, tool)


@dataclass
class WorkspaceAccessCapability(AbstractCapability[AgentDeps]):
    """把工作区门禁挂到本次运行已组装的工具集上。"""

    lock: WorkspaceLock

    def get_wrapper_toolset(
        self, toolset: AbstractToolset[AgentDeps]
    ) -> AbstractToolset[AgentDeps]:
        return WorkspaceToolsetGuard(wrapped=toolset, lock=self.lock)


@dataclass
class WorkspaceFileSystem(FileSystem[AgentDeps]):
    """只在管理员运行时附带工作目录说明。

    ``FileSystem.for_run`` 会追加 ``AnnounceWorkingDirectory``，把服务器绝对路径写进
    指令；非管理员看不到文件工具，也不应该看到这个路径。
    """

    async def for_run(
        self, ctx: RunContext[AgentDeps]
    ) -> AbstractCapability[AgentDeps]:
        if not _is_admin(ctx):
            return self
        return await super().for_run(ctx)


@dataclass(frozen=True, slots=True)
class WorkspaceRuntime:
    """一次启动构造出的工作区：根目录、backend、文件能力与写锁。"""

    root: Path
    backend: LocalWorkspaceBackend
    filesystem: WorkspaceFileSystem
    lock: WorkspaceLock

    def capabilities(self) -> Sequence[AbstractCapability[AgentDeps]]:
        return (self.filesystem, WorkspaceAccessCapability(lock=self.lock))

    def ensure_root(self) -> None:
        """创建根目录；失败时抛出 ``WorkspaceConfigurationError`` 让 ``serve`` 退出。"""

        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise WorkspaceConfigurationError(
                f"无法创建工作区目录 {self.root}: {exc}"
            ) from exc
        if not self.root.is_dir():
            raise WorkspaceConfigurationError(
                f"工作区路径不是目录: {self.root}"
            )


def build_workspace(settings: Settings) -> WorkspaceRuntime | None:
    """按配置构造工作区；关闭时不建目录、不构造任何能力。"""

    config = settings.agent.workspace
    if not config.enabled:
        return None

    root = resolve_workspace_root(config.root_dir)
    filesystem = WorkspaceFileSystem(
        root_dir=root,
        read_only=False,
        tools=DEFAULT_TOOL_NAMES,
        max_read_lines=config.max_read_lines,
        max_read_chars=config.max_read_chars,
        max_list_results=config.max_list_results,
        max_search_results=config.max_search_results,
    )
    return WorkspaceRuntime(
        root=root,
        backend=LocalWorkspaceBackend(root),
        filesystem=filesystem,
        lock=WorkspaceLock(config.lock_lease_seconds),
    )


__all__ = [
    "EXPORT_TOOL_NAMES",
    "FILE_TOOL_NAMES",
    "LOCK_REQUIRED_MESSAGE",
    "WORKSPACE_TOOL_NAMES",
    "WRITE_FILE_TOOL_NAMES",
    "WorkspaceAccessCapability",
    "WorkspaceConfigurationError",
    "WorkspaceFileSystem",
    "WorkspaceRuntime",
    "WorkspaceToolsetGuard",
    "build_workspace",
    "resolve_workspace_root",
]
