"""Host gateway server assembled on the MCBEWS/2 SDK entry point.

``HostGatewayServer`` owns the host-side collaborators (sessions, event buses,
business capabilities, command handlers and the connection hook) and starts
:class:`mcbe_ws_sdk.McbeServer`.  It has no broker, no V1 profile and no addon
bridge service: business flows through ``server.v2`` and the SDK's delivery.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any

from mcbe_ws_sdk import DiagnosticSettings, McbeServer, V2Bridge

from config.logging import get_logger
from config.settings import Settings
from services.agent.contracts import (
    DynamicCodeBinding,
    SnapshotBinding,
    WorldBinding,
)
from services.auth.jwt_handler import JWTHandler
from services.gateway.agent_gateway import V2SnapshotGateway, V2WorldGateway
from services.gateway.broadcast import BroadcastPolicy
from services.gateway.business import HostBusiness
from services.gateway.command_handlers import HostCommandHandlers
from services.gateway.dynamic_code import (
    CANCEL_MARGIN_SECONDS,
    DEADLINE_SECONDS,
    V2DynamicCodeGateway,
)
from services.gateway.events import EventBusRegistry
from services.gateway.hook import HostConnectionHook
from services.gateway.session_store import HostSessionStore
from services.gateway.settings_map import (
    build_gateway_settings,
    build_message_surface,
)
from services.gateway.sink import HostResponseSink
from services.permissions import PermissionService

logger = get_logger(__name__)


class HostGatewayServer:
    """Own the MCBEWS/2 server plus host application collaborators."""

    def __init__(
        self,
        settings: Settings,
        jwt_handler: JWTHandler,
        agent_app: Any,
        snapshot_binding: SnapshotBinding,
        world_binding: WorldBinding,
        dynamic_code_binding: DynamicCodeBinding | None = None,
        *,
        permissions: PermissionService | None = None,
    ) -> None:
        self._settings = settings
        permissions = permissions or PermissionService(settings)
        self._jwt = jwt_handler
        self._agent_app = agent_app

        self._gateway_settings = build_gateway_settings(settings)
        self._flow = self._gateway_settings.flow
        self._log_raw = settings.logging.enable_ws_raw_log

        self._sessions = HostSessionStore(dev_mode=settings.dev_mode)
        self._buses = EventBusRegistry()
        # The gateway deadline owns the dynamic-JS timeout path (immediate
        # cancel + UNKNOWN/TIMEOUT classification).  The SDK request timeout
        # sits above it with one cancel round trip of slack, so the SDK never
        # pre-empts the gateway and a late but successful receipt still counts.
        self._v2 = V2Bridge(
            timeout_seconds=DEADLINE_SECONDS + CANCEL_MARGIN_SECONDS
        )
        self._snapshots = V2SnapshotGateway(self._v2)
        self._dynamic_code = V2DynamicCodeGateway(
            self._v2, settings, permissions=permissions, world_id_nowait=agent_app.world_id_nowait,
        )
        self._dynamic_code_binding = (
            dynamic_code_binding
            if dynamic_code_binding is not None
            else DynamicCodeBinding()
        )
        self._dynamic_code_binding.bind(self._dynamic_code)
        # AgentApplication is constructed before the SDK server exists, so it
        # receives a lazy SnapshotBinding that we resolve here.
        snapshot_binding.bind(self._snapshots)

        self._surface = build_message_surface(settings)
        # 广播策略启动时加载一次；文件缺失/损坏回落默认关闭，不阻止 serve。
        self._broadcast = BroadcastPolicy.load(settings.storage.broadcast_file)

        self._handlers = HostCommandHandlers(
            settings=settings,
            jwt_handler=jwt_handler,
            sessions=self._sessions,
            buses=self._buses,
            agent_app=agent_app,
            flow=self._flow,
            broadcast_policy=self._broadcast,
            permissions=permissions,
            log_raw=self._log_raw,
        )
        self._hook = HostConnectionHook(
            settings=settings,
            sessions=self._sessions,
            buses=self._buses,
            handlers=self._handlers,
            agent_app=agent_app,
            snapshots=self._snapshots,
            flow=self._flow,
            log_raw=self._log_raw,
        )
        self._sink = HostResponseSink(self._flow, log_raw=self._log_raw)

        self._server = McbeServer(
            settings=self._gateway_settings,
            hook=self._hook,
            sink=self._sink,
            registry=self._handlers.commands.registry,
            surface=self._surface,
            diagnostics=(
                DiagnosticSettings(full_packets=False)
                if settings.logging.enable_ws_diagnostics
                else None
            ),
            v2=self._v2,
        )
        # Native commands need the manager owned by the SDK server, so the
        # world gateway is constructed after ``McbeServer`` exists.
        self._world = V2WorldGateway(self._v2, self._server.manager)
        world_binding.bind(self._world)
        self._business = HostBusiness(
            registry=self._v2.registry,
            streams=self._v2.streams,
            manager=self._server.manager,
            sessions=self._sessions,
            buses=self._buses,
            agent_app=agent_app,
            settings=settings,
            jwt_handler=jwt_handler,
            flow=self._flow,
            broadcast_policy=self._broadcast,
            permissions=permissions,
            log_raw=self._log_raw,
        )
        self._business.bind_world(self._world)
        self._business.bind_script_gateway(self._dynamic_code)
        self._business.register()
        # 故障账本只在确认新故障后发一个轻量信号；是否真正诊断由
        # ``AgentApplication`` 按玩家队列、会话与权限复核决定。
        self._dynamic_code.set_fault_listener(self._notify_script_faults, access=self._business.script_fault_access)
        bind = getattr(agent_app, "bind_fault_support", None)
        if bind is not None:
            bind(
                access=self._business.script_fault_access,
                sink=self._business.build_private_sink,
                provider=self._business.script_fault_provider,
            )

        self._task: asyncio.Task[None] | None = None

    def _notify_script_faults(self, connection_id: Any, player_name: str) -> None:
        """账本变更回调：发布者所属连接/玩家收到一个轻量信号。"""

        if self._sessions.get(connection_id) is None:
            return
        self._agent_app.notify_script_fault(connection_id, player_name)

    # -- read-only collaborators (tests / wiring) ------------------------------

    @property
    def server(self) -> McbeServer:
        return self._server

    @property
    def sessions(self) -> HostSessionStore:
        return self._sessions

    @property
    def buses(self) -> EventBusRegistry:
        return self._buses

    @property
    def handlers(self) -> HostCommandHandlers:
        return self._handlers

    @property
    def business(self) -> HostBusiness:
        return self._business

    @property
    def broadcast(self) -> BroadcastPolicy:
        return self._broadcast

    @property
    def snapshots(self) -> V2SnapshotGateway:
        return self._snapshots

    @property
    def snapshot_gateway(self) -> V2SnapshotGateway:
        """The gateway bound into the Agent application's ``SnapshotBinding``."""
        return self._snapshots

    @property
    def world_gateway(self) -> V2WorldGateway:
        """The gateway bound into the Agent application's ``WorldBinding``."""
        return self._world

    @property
    def dynamic_code(self) -> V2DynamicCodeGateway:
        """The gateway bound into the Agent application's ``DynamicCodeBinding``."""
        return self._dynamic_code

    # -- lifetime -------------------------------------------------------------

    async def start(self) -> None:
        if self._settings.dev_mode:
            logger.warning(
                "dev_mode_enabled",
                message="开发模式已启用 - 身份验证已跳过，仅用于本地开发调试！",
            )
        if self._task is not None and not self._task.done():
            logger.warning("host_gateway_already_running")
            return
        # ``Application.start()`` owns ``agent_app.start()``; the gateway only
        # starts the SDK server so the application lifecycle has one owner.
        self._task = asyncio.create_task(
            self._server.run_lifetime(),
            name="mcbe-server",
        )
        logger.info(
            "host_gateway_started",
            host=self._settings.host,
            port=self._settings.port,
            dev_mode=self._settings.dev_mode,
        )

    async def stop(self) -> None:
        logger.info("stopping_host_gateway")
        await self._server.stop()
        if self._task is not None:
            if not self._task.done():
                self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None

        for connection_id in self._sessions.ids():
            with suppress(Exception):
                await self._agent_app.cancel_connection(connection_id)
            self._buses.close(connection_id)
            self._sessions.remove(connection_id)
        with suppress(Exception):
            await self._agent_app.shutdown()

        logger.info("host_gateway_stopped")


__all__ = ["HostGatewayServer"]
