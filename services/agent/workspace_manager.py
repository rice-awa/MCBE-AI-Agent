"""同一存档的在线连接共用文件、写锁和导出服务。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from pydantic_ai import Agent

from config.logging import get_logger
from config.settings import Settings
from services.agent.dynamic_js.guards import load_guard_rules
from services.agent.export.service import (
    ExportConfigurationError,
    WorkspaceExporter,
    build_exporter,
    export_templates,
)
from services.agent.tools import AgentDeps
from services.agent.workspace import (
    WorkspaceConfigurationError,
    WorkspaceRuntime,
    build_workspace,
    resolve_workspace_root,
)
from services.agent.workspace_compiler import WorkspaceCompiler

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class WorldWorkspace:
    runtime: WorkspaceRuntime
    exporter: WorkspaceExporter | None
    agent: Agent[AgentDeps, str]


class WorkspaceManager:
    def __init__(
        self,
        settings: Settings,
        make_agent: Callable[[WorkspaceRuntime], Agent[AgentDeps, str]],
    ) -> None:
        self._settings = settings
        self._compiler = WorkspaceCompiler()
        self._rules = load_guard_rules(settings.agent.dynamic_js.guards_file)
        self._make_agent = make_agent
        export = settings.agent.workspace.export
        self._templates = export_templates(export) if export.enabled else None
        self._worlds: dict[str, WorldWorkspace] = {}
        self._creating = asyncio.Lock()

    def ensure_roots(self) -> None:
        config = self._settings.agent.workspace
        try:
            root = resolve_workspace_root(config.root_dir)
            root.mkdir(parents=True, exist_ok=True)
            self._compiler.prepare(config.export.esbuild_path, root)
            if config.export.enabled:
                parent = resolve_workspace_root(config.export.output_dir)
                (parent / config.export.server_id).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise WorkspaceConfigurationError(f"工作区父目录不可用: {exc}") from exc

    def _prepare(self, world_id: UUID) -> tuple[WorkspaceRuntime, WorkspaceExporter | None]:
        runtime = build_workspace(
            self._settings, world_id=world_id, compiler=self._compiler, rules=self._rules
        )
        assert runtime is not None
        runtime.ensure_root(prepare_compiler=False)
        exporter = build_exporter(
            self._settings, runtime, templates=self._templates
        )
        if exporter is not None:
            exporter.ensure_output_root()
        return runtime, exporter

    def current(self, world_id: str | None) -> WorldWorkspace | None:
        return self._worlds.get(world_id) if world_id else None

    async def bind(self, world_id: str | None) -> WorldWorkspace | None:
        if not world_id:
            return None
        if existing := self.current(world_id):
            return existing
        try:
            key = UUID(world_id)
        except ValueError:
            return None
        if key.version != 4 or str(key) != world_id:
            return None
        # 同一存档并发首轮只发布一套 runtime 和写锁。
        async with self._creating:
            if existing := self.current(world_id):
                return existing
            try:
                runtime, exporter = await asyncio.to_thread(self._prepare, key)
            except (OSError, WorkspaceConfigurationError, ExportConfigurationError) as exc:
                logger.warning("workspace_unavailable", world_id=world_id, error=str(exc))
                return None
            binding = WorldWorkspace(runtime, exporter, self._make_agent(runtime))
            self._worlds[world_id] = binding
            return binding

    def discard(self, world_id: str) -> None:
        self._worlds.pop(world_id, None)

    async def clear(self) -> None:
        worlds = list(self._worlds.values())
        self._worlds.clear()
        for world in worlds:
            await world.runtime.lock.clear()
