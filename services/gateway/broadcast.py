"""按存档保存广播策略。聊天栏和面板在提交时选择同一个正文发送目标。"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

from mcbe_ws_sdk import FlowControlSettings
from mcbe_ws_sdk.gateway.connection import ConnectionState
from pydantic import BaseModel, ConfigDict, Field

from config.logging import get_logger
from config.settings import MinecraftConfig
from core.session import PlayerRuntime
from services.agent.events import SubmitResult
from services.gateway.delivery import TextDelivery, make_tellraw_sender
from services.gateway.events import ConnectionEventBus

if TYPE_CHECKING:
    from services.agent.application import AgentApplication
    from services.permissions import PermissionService

logger = get_logger(__name__)


def normalize_player(player_name: str) -> str:
    return player_name.strip().casefold()


class BroadcastState(BaseModel):
    """单个世界的全员开关与指定提问者名单。"""

    model_config = ConfigDict(extra="forbid")

    all: bool = False
    players: list[str] = Field(default_factory=list)

    def includes(self, player_name: str) -> bool:
        name = normalize_player(player_name)
        return bool(name) and (self.all or any(name == normalize_player(p) for p in self.players))


class BroadcastFile(BaseModel):
    # 旧的全局开关无法归属到具体世界，不能自动继承。
    model_config = ConfigDict(extra="forbid")

    worlds: dict[str, BroadcastState] = Field(default_factory=dict)


class BroadcastStateWriteError(RuntimeError):
    """写入失败，内存仍保留上次成功保存的状态。"""


class BroadcastStore:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def load(self) -> BroadcastFile:
        if not self.path.exists():
            return BroadcastFile()
        return BroadcastFile.model_validate_json(self.path.read_text(encoding="utf-8"))

    def save(self, state: BroadcastFile) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.write_text(state.model_dump_json(indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, self.path)


class BroadcastPolicy:
    def __init__(self, store: BroadcastStore, state: BroadcastFile) -> None:
        self.store = store
        self._state = state
        self._lock = asyncio.Lock()

    @classmethod
    def load(cls, path: Path | str) -> BroadcastPolicy:
        store = BroadcastStore(path)
        try:
            state = store.load()
        except (OSError, ValueError) as exc:
            logger.warning(
                "broadcast_state_load_failed",
                path=str(store.path),
                error_type=type(exc).__name__,
            )
            state = BroadcastFile()
        return cls(store, state)

    @property
    def worlds(self) -> dict[str, BroadcastState]:
        return self._state.model_copy(deep=True).worlds

    def state_for(self, world_id: str) -> BroadcastState:
        state = self._state.worlds.get(world_id)
        return state.model_copy(deep=True) if state else BroadcastState()

    def is_broadcast(self, world_id: str | None, player_name: str) -> bool:
        state = self._state.worlds.get(world_id) if world_id else None
        return state is not None and state.includes(player_name)

    async def update(
        self, world_id: str, mutate: Callable[[BroadcastState], BroadcastState]
    ) -> tuple[BroadcastState, BroadcastState]:
        """串行更新整个文件，返回锁内的前后状态，重复开关不重复通知。"""
        async with self._lock:
            before = self.state_for(world_id)
            after = mutate(before.model_copy(deep=True))
            if before == after:
                return before, after
            updated = BroadcastFile(
                worlds={**self._state.worlds, world_id: after.model_copy(deep=True)}
            )
            try:
                await asyncio.to_thread(self.store.save, updated)
            except OSError as exc:
                logger.warning(
                    "broadcast_state_write_failed",
                    path=str(self.store.path),
                    error_type=type(exc).__name__,
                )
                raise BroadcastStateWriteError("broadcast state could not be persisted") from exc
            self._state = updated
            return before, after


def format_broadcast_state(state: BroadcastState) -> str:
    scope = "开启" if state.all else "关闭"
    players = "、".join(state.players) if state.players else "无"
    return f"本世界 AI 广播：全员={scope} / 指定玩家={players}"


def current_provider(
    player: PlayerRuntime, permissions: PermissionService, world_id: str | None
) -> str | None:
    """新输入和诊断只沿用仍有权使用的选择，不修改已受理的请求。"""
    if player.current_provider and not permissions.allows(player.player_name, world_id, "mcai.model"):
        player.current_provider = None
    return player.current_provider


async def submit_chat(
    app: AgentApplication,
    *,
    connection_id: UUID,
    state: ConnectionState | None,
    player_name: str,
    conversation_id: str,
    text: str,
    player: PlayerRuntime,
    permissions: PermissionService,
    policy: BroadcastPolicy | None,
    bus: ConnectionEventBus,
    flow: FlowControlSettings,
    minecraft: MinecraftConfig,
    log_raw: bool,
) -> SubmitResult:
    """受理前固定本轮可见范围；只有受理成功才公开提问。"""
    world_id = app.world_id_nowait(connection_id)
    public = policy is not None and policy.is_broadcast(world_id, player_name)
    broadcast = None
    if public:
        broadcast = make_tellraw_sender(
            state, flow, target="@a", source="broadcast", log_raw=log_raw
        )
    delivery = TextDelivery(
        player_name=player_name,
        conversation_id=conversation_id,
        bus=bus,
        tellraw=make_tellraw_sender(state, flow, target=player_name, log_raw=log_raw),
        broadcast=broadcast,
        info_color=minecraft.info_color,
        agent_color=minecraft.agent_color,
        error_color=minecraft.error_color,
    )
    result = app.submit(
        connection_id=connection_id,
        player_name=player_name,
        conversation_id=conversation_id,
        text=text,
        sink=delivery,
        provider_name=current_provider(player, permissions, world_id),
        is_public=public,
    )
    if result.accepted and public:
        await delivery.announce_question(text)
    return result
