"""Server-wide AI answer broadcast policy, persistence and sink wrapper.

The gateway decides once per submitted turn whether to broadcast.  When the
policy matches, :class:`BroadcastSink` wraps the requesting player's
:class:`~services.gateway.delivery.TextDelivery`, forwards every event
untouched and, after a successful run, sends the question and the answer as
two ``tellraw @a`` lines through the requesting connection's SDK delivery.

Broadcasting is best effort: failures are logged and never change the answer,
the JSONL turn or the run's terminal state.  Failures, cancellations and
timeouts produce ``RunFailed`` instead of ``RunCompleted``, so they never
broadcast.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from mcbe_ws_sdk import FlowControlSettings
from mcbe_ws_sdk.gateway.connection import ConnectionState
from pydantic import BaseModel, ConfigDict, Field

from config.logging import get_logger
from config.settings import Settings
from services.agent.events import AgentEvent, EventSink, RunCompleted
from services.gateway.delivery import TellrawSender, make_tellraw_sender

logger = get_logger(__name__)

BROADCAST_TARGET = "@a"

#: ``"all"`` (everyone) or ``"player"`` (the asker is on the list).
BroadcastMode = Literal["all", "player"]


class BroadcastState(BaseModel):
    """Global broadcast policy; the default is fully off."""

    model_config = ConfigDict(extra="forbid")

    all: bool = False
    players: list[str] = Field(default_factory=list)


class BroadcastStateWriteError(RuntimeError):
    """The policy could not be persisted; the in-memory state is unchanged."""


def normalize_player(player_name: str) -> str:
    """Casefold-insensitive player key used for matching and de-duplication."""
    return player_name.strip().casefold()


class BroadcastStore:
    """Read / atomically write the broadcast policy JSON file."""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> BroadcastState:
        """Load the persisted state; a missing file means the default off state."""
        if not self._path.exists():
            return BroadcastState()
        raw = json.loads(self._path.read_text(encoding="utf-8"))
        return BroadcastState.model_validate(raw)

    def save(self, state: BroadcastState) -> None:
        """Write ``state`` through a temporary file and ``os.replace``."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            state.model_dump(), ensure_ascii=False, indent=2
        ) + "\n"
        temporary = self._path.with_name(self._path.name + ".tmp")
        temporary.write_text(payload, encoding="utf-8")
        os.replace(temporary, self._path)


class BroadcastPolicy:
    """Hold and mutate the broadcast policy; judge one player at a time."""

    def __init__(self, store: BroadcastStore, state: BroadcastState) -> None:
        self._store = store
        self._state = state
        self._lock = asyncio.Lock()

    @classmethod
    def load(cls, path: Path | str) -> BroadcastPolicy:
        """Load from ``path``; an unreadable/corrupt file falls back to off."""
        store = BroadcastStore(path)
        try:
            state = store.load()
        except (OSError, ValueError) as exc:
            logger.warning(
                "broadcast_state_load_failed",
                path=str(store.path),
                error_type=type(exc).__name__,
            )
            state = BroadcastState()
        return cls(store, state)

    @property
    def store(self) -> BroadcastStore:
        return self._store

    @property
    def state(self) -> BroadcastState:
        """A snapshot copy; callers cannot mutate the live policy."""
        return self._state.model_copy(deep=True)

    def mode_for(self, player_name: str) -> BroadcastMode | None:
        """Return ``"all"`` / ``"player"`` when the player is broadcast, else ``None``."""
        name = normalize_player(player_name)
        if not name:
            return None
        state = self._state
        if state.all:
            return "all"
        if any(name == normalize_player(entry) for entry in state.players):
            return "player"
        return None

    def is_broadcast(self, player_name: str) -> bool:
        return self.mode_for(player_name) is not None

    async def update(
        self, mutate: Callable[[BroadcastState], BroadcastState]
    ) -> BroadcastState:
        """Serialize read-modify-write; persist first, then swap memory.

        ``mutate`` receives a deep copy.  A failed write raises
        :class:`BroadcastStateWriteError` and leaves the live state untouched.
        """
        async with self._lock:
            new_state = BroadcastState.model_validate(
                mutate(self._state.model_copy(deep=True)).model_dump()
            )
            try:
                await asyncio.to_thread(self._store.save, new_state)
            except OSError as exc:
                logger.warning(
                    "broadcast_state_write_failed",
                    path=str(self._store.path),
                    error_type=type(exc).__name__,
                )
                raise BroadcastStateWriteError(
                    "broadcast state could not be persisted"
                ) from exc
            self._state = new_state
            return new_state.model_copy(deep=True)


def format_broadcast_state(state: BroadcastState) -> str:
    """Render the policy for in-game replies."""
    scope = "开启" if state.all else "关闭"
    players = "、".join(state.players) if state.players else "无"
    return f"AI广播状态: 全服={scope} / 指定玩家={players}"


def is_admin(settings: Settings, player_name: str) -> bool:
    """``dev_mode`` makes everyone an admin; otherwise ``auth.admins`` decides."""
    if settings.dev_mode:
        return True
    name = normalize_player(player_name)
    if not name:
        return False
    return any(name == normalize_player(admin) for admin in settings.auth.admins)


def make_broadcast_sender(
    state: ConnectionState | None,
    flow: FlowControlSettings,
    *,
    log_raw: bool = False,
) -> TellrawSender:
    """Build the ``tellraw @a`` sender that reuses the requester's connection."""
    return make_tellraw_sender(
        state, flow, target=BROADCAST_TARGET, log_raw=log_raw
    )


class BroadcastSink:
    """Forward every Agent event, then broadcast one successful answer."""

    def __init__(
        self,
        inner: EventSink,
        *,
        player_name: str,
        question: str,
        sender: TellrawSender,
        info_color: str,
        agent_color: str,
        mode: BroadcastMode,
    ) -> None:
        self._inner = inner
        self._player_name = player_name
        self._question = question
        self._sender = sender
        self._info_color = info_color
        self._agent_color = agent_color
        self._mode = mode
        # A re-queued turn reuses the same sink with a different prompt; after
        # ``reset()`` the stale question must not be paired with a new answer.
        self._active = True

    async def __call__(self, event: AgentEvent) -> None:
        await self.handle(event)

    async def handle(self, event: AgentEvent) -> None:
        await self._inner(event)
        if self._active and isinstance(event, RunCompleted):
            await self._broadcast(event.text)

    def reset(self) -> None:
        """Reset the wrapped sink and stop broadcasting on a reused turn."""
        reset = getattr(self._inner, "reset", None)
        if callable(reset):
            reset()
        self._active = False

    async def _broadcast(self, answer: str) -> None:
        question_line = f"【AI广播】{self._player_name} 问：{self._question}"
        answer_line = f"【AI广播】AI 答：{answer}"
        try:
            await self._sender(question_line, self._info_color)
            if answer.strip():
                await self._sender(answer_line, self._agent_color)
        except Exception as exc:  # noqa: BLE001 - broadcast is best effort
            logger.warning(
                "broadcast_failed",
                mode=self._mode,
                player_name=self._player_name,
                error_type=type(exc).__name__,
            )
            return
        logger.info(
            "broadcast_sent",
            mode=self._mode,
            player_name=self._player_name,
            chars=len(question_line) + len(answer_line),
        )


__all__ = [
    "BROADCAST_TARGET",
    "BroadcastMode",
    "BroadcastPolicy",
    "BroadcastSink",
    "BroadcastState",
    "BroadcastStateWriteError",
    "BroadcastStore",
    "format_broadcast_state",
    "is_admin",
    "make_broadcast_sender",
    "normalize_player",
]
