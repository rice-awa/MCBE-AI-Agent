"""``AgentApplication``：队列、每玩家串行、取消与历史的所有者。

Gateway 只调用 ``submit`` / ``session`` / ``cancel_connection`` /
``cancel_player``；本模块不导入 SDK DTO、DDUI 类型或分片逻辑。
"""

from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

from pydantic_ai import ModelSettings
from pydantic_ai.models import Model

from config.observability import record_request_finished, record_request_start
from config.settings import ProviderConfig, Settings
from core.session import DEFAULT_CONVERSATION_ID, normalize_conversation_id
from services.agent.agent_core import RunOutcome, build_agent, run_agent, sanitize_error
from services.agent.context import bound_turns, trim_history_with_model
from services.agent.contracts import SnapshotGateway
from services.agent.events import (
    EventSink,
    RunCompleted,
    RunFailed,
    SessionResult,
    SubmitResult,
)
from services.agent.history import ConversationStore
from services.agent.providers import ModelRegistry
from services.agent.tools import AgentDeps

PlayerKey = tuple[UUID, str]
RuntimeKey = tuple[UUID, str, str]
ModelFactory = Callable[[ProviderConfig], Model]

# Connection ids are never reused, so remembering every closed one would grow
# without bound over a long-running world with frequent reconnects. Only recent
# closures are needed to reject a submit that races teardown.
_CLOSED_CONNECTION_MEMORY = 256


class AgentApplication:
    """Agent 的应用层。"""

    def __init__(
        self,
        settings: Settings,
        snapshots: SnapshotGateway,
        *,
        model_factory: ModelFactory | None = None,
    ) -> None:
        self._settings = settings
        self._snapshots = snapshots
        self._store = ConversationStore(settings.storage.conversations_dir)
        self._model_factory = model_factory
        self._registry = None if model_factory is not None else ModelRegistry(settings)
        self._agent = build_agent(settings)

        self._locks: dict[PlayerKey, asyncio.Lock] = {}
        self._runtime: dict[RuntimeKey, list[Any]] = {}
        self._active: dict[PlayerKey, str] = {}
        self._generations: dict[PlayerKey, int] = defaultdict(int)
        self._pending: dict[PlayerKey, int] = defaultdict(int)
        self._tasks: dict[PlayerKey, set[asyncio.Task[None]]] = defaultdict(set)
        self._connection_tasks: dict[UUID, set[asyncio.Task[None]]] = defaultdict(set)
        self._cancelled_connections: set[UUID] = set()
        self._cancelled_order: deque[UUID] = deque()
        self._shutdown = False

    # -- 生命周期 ---------------------------------------------------------
    async def start(self) -> None:
        await asyncio.to_thread(self._store.ensure_root)

    async def shutdown(self) -> None:
        self._shutdown = True
        tasks = [task for bucket in list(self._tasks.values()) for task in bucket]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._connection_tasks.clear()
        if self._registry is not None:
            await self._registry.shutdown()

    # -- 提交 -------------------------------------------------------------
    def submit(
        self,
        *,
        connection_id: UUID,
        player_name: str,
        conversation_id: str | None,
        text: str,
        sink: EventSink,
        provider_name: str | None = None,
        context_enabled: bool = True,
    ) -> SubmitResult:
        """立即返回受理/繁忙/拒绝；LLM 在后台任务中运行。"""

        if self._shutdown:
            return SubmitResult.rejected("SHUTTING_DOWN")
        if connection_id in self._cancelled_connections:
            return SubmitResult.rejected("CONNECTION_CLOSED")

        player = (player_name or "").strip()
        if not player:
            return SubmitResult.rejected("INVALID_PLAYER")
        prompt = (text or "").strip()
        if not prompt:
            return SubmitResult.rejected("EMPTY_MESSAGE")

        resolved_provider = provider_name or None
        try:
            config = self._settings.provider(resolved_provider)
        except KeyError:
            return SubmitResult.rejected("UNKNOWN_PROVIDER")

        player_key: PlayerKey = (connection_id, player)
        if self._pending[player_key] >= self._settings.agent.max_pending_per_player:
            return SubmitResult.busy()

        conversation = normalize_conversation_id(
            conversation_id or self.active_conversation(connection_id, player)
        )
        self._active[player_key] = conversation
        response_id = uuid4().hex
        generation = self._generations[player_key]
        self._pending[player_key] += 1

        # 受理即写一条 running 请求，让本地审计平台实时看到排队/运行中的请求。
        record_request_start(
            request_id=response_id,
            player=player,
            conversation=conversation,
            provider=resolved_provider or self._settings.default_provider,
            model=config.model,
            prompt=prompt,
        )

        task = asyncio.get_running_loop().create_task(
            self._run(
                connection_id=connection_id,
                player_name=player,
                conversation_id=conversation,
                text=prompt,
                sink=sink,
                config=config,
                provider_name=resolved_provider,
                generation=generation,
                context_enabled=context_enabled,
                response_id=response_id,
            )
        )
        self._tasks[player_key].add(task)
        self._connection_tasks[connection_id].add(task)
        task.add_done_callback(
            lambda finished: self._forget_task(player_key, connection_id, finished)
        )
        return SubmitResult.ok(response_id)

    async def _run(
        self,
        *,
        connection_id: UUID,
        player_name: str,
        conversation_id: str,
        text: str,
        sink: EventSink,
        config: ProviderConfig,
        provider_name: str | None,
        generation: int,
        context_enabled: bool,
        response_id: str,
    ) -> None:
        player_key: PlayerKey = (connection_id, player_name)
        provider_label = provider_name or self._settings.default_provider
        audit_finished = False
        try:
            async with self._lock_for(player_key):
                if self._is_stale(player_key, generation):
                    record_request_finished(
                        request_id=response_id,
                        success=False,
                        code="CANCELLED",
                        message="本次请求已取消",
                    )
                    return

                history = (
                    await self._load_history(connection_id, player_name, conversation_id)
                    if context_enabled
                    else []
                )
                model = self._model_for(config, provider_name)
                model_settings = self._model_settings(provider_name)
                trimmed = await trim_history_with_model(
                    history,
                    model=model,
                    model_settings=model_settings,
                    context_window=config.context_window,
                    output_reserve=self._settings.agent.context_output_reserve_tokens,
                    instructions=self._settings.agent.instructions,
                )

                outcome: RunOutcome = await run_agent(
                    self._agent,
                    model=model,
                    model_settings=model_settings,
                    prompt=text,
                    history=trimmed,
                    deps=AgentDeps(
                        connection_id=connection_id,
                        player_name=player_name,
                        snapshots=self._snapshots,
                    ),
                    settings=self._settings,
                    sink=sink,
                    player_name=player_name,
                    conversation_id=conversation_id,
                    response_id=response_id,
                    provider_name=provider_label,
                )

                # 先落审计终态：无论结果是否因断线被丢弃，这次运行都已经结束。
                record_request_finished(
                    request_id=response_id,
                    success=outcome.success,
                    text=outcome.text,
                    usage=outcome.usage,
                    code=outcome.error_code,
                    message=outcome.error_message,
                )
                audit_finished = True

                # 断线/取消后旧结果不得写回，也不得再发事件。
                if self._is_stale(player_key, generation):
                    return

                if outcome.success:
                    if context_enabled:
                        bounded = bound_turns(
                            [*trimmed, *outcome.messages],
                            max_turns=self._settings.agent.max_history_turns,
                        )
                        await asyncio.to_thread(
                            self._store.save,
                            player_name,
                            conversation_id,
                            bounded,
                        )
                        self._runtime[
                            (connection_id, player_name, conversation_id)
                        ] = bounded
                        # Cancellation may arrive while the save runs in a
                        # worker thread; never publish a stale completion.
                        if self._is_stale(player_key, generation):
                            return
                    await self._emit(
                        sink,
                        RunCompleted(
                            player_name=player_name,
                            conversation_id=conversation_id,
                            response_id=response_id,
                            text=outcome.text,
                            usage=dict(outcome.usage),
                        ),
                    )
                else:
                    await self._emit(
                        sink,
                        RunFailed(
                            player_name=player_name,
                            conversation_id=conversation_id,
                            response_id=response_id,
                            code=outcome.error_code or "LLM_ERROR",
                            message=outcome.error_message or "模型调用失败",
                        ),
                    )
        except asyncio.CancelledError:
            if not audit_finished:
                record_request_finished(
                    request_id=response_id,
                    success=False,
                    code="CANCELLED",
                    message="本次请求已取消",
                )
            if not self._is_stale(player_key, generation):
                await self._emit(
                    sink,
                    RunFailed(
                        player_name=player_name,
                        conversation_id=conversation_id,
                        response_id=response_id,
                        code="CANCELLED",
                        message="本次请求已取消",
                    ),
                )
            raise
        except Exception as exc:  # noqa: BLE001 - 转为脱敏终态
            if not audit_finished:
                record_request_finished(
                    request_id=response_id,
                    success=False,
                    code="LLM_ERROR",
                    message=sanitize_error(exc),
                )
            if not self._is_stale(player_key, generation):
                await self._emit(
                    sink,
                    RunFailed(
                        player_name=player_name,
                        conversation_id=conversation_id,
                        response_id=response_id,
                        code="LLM_ERROR",
                        message=sanitize_error(exc),
                    ),
                )
        finally:
            self._pending[player_key] = max(0, self._pending.get(player_key, 1) - 1)

    # -- 会话 -------------------------------------------------------------
    async def session(
        self,
        *,
        connection_id: UUID,
        player_name: str,
        action: str,
        conversation_id: str | None = None,
        session_id: str | None = None,
    ) -> SessionResult:
        action = (action or "").strip().lower()
        player = (player_name or "").strip()
        if not player:
            return self._session_error(action, "INVALID_PLAYER", "player_name is required")
        if self._shutdown:
            return self._session_error(
                action, "SHUTTING_DOWN", "application is shutting down"
            )

        player_key: PlayerKey = (connection_id, player)
        active = self.active_conversation(connection_id, player)
        try:
            if action == "list":
                conversations = await asyncio.to_thread(
                    self._store.list, player, active
                )
                return SessionResult(
                    ok=True,
                    action=action,
                    data={
                        "conversations": conversations,
                        "active_conversation_id": active,
                    },
                )

            if action == "new":
                conversation = f"c-{uuid4().hex[:8]}"
                while await asyncio.to_thread(
                    self._store.conversation_exists, player, conversation
                ):
                    conversation = f"c-{uuid4().hex[:8]}"
                await asyncio.to_thread(
                    self._store.save, player, conversation, []
                )
                self._runtime[(connection_id, player, conversation)] = []
                self._active[player_key] = conversation
                return SessionResult(
                    ok=True, action=action, data={"conversation_id": conversation}
                )

            if action == "switch":
                if not conversation_id:
                    return self._session_error(
                        action,
                        "MISSING_CONVERSATION_ID",
                        "conversation_id is required",
                    )
                conversation = normalize_conversation_id(conversation_id)
                if not await asyncio.to_thread(
                    self._store.conversation_exists, player, conversation
                ):
                    await asyncio.to_thread(
                        self._store.save, player, conversation, []
                    )
                self._active[player_key] = conversation
                return SessionResult(
                    ok=True, action=action, data={"conversation_id": conversation}
                )

            if action == "save":
                conversation = normalize_conversation_id(conversation_id or active)
                data = await asyncio.to_thread(
                    self._store.save_session,
                    player,
                    conversation,
                    session_id,
                    None,
                )
                return SessionResult(ok=True, action=action, data=dict(data))

            if action == "restore":
                if not session_id:
                    return self._session_error(
                        action, "MISSING_SESSION_ID", "session_id is required"
                    )
                resolved_session_id = session_id.strip()
                if not await asyncio.to_thread(
                    self._store.saved_exists, player, resolved_session_id
                ):
                    return self._session_error(
                        action, "NOT_FOUND", "saved session not found"
                    )
                messages = await asyncio.to_thread(
                    self._store.load_saved, player, resolved_session_id
                )
                conversation = normalize_conversation_id(conversation_id or active)
                await asyncio.to_thread(
                    self._store.save, player, conversation, messages
                )
                self._runtime[(connection_id, player, conversation)] = list(messages)
                self._active[player_key] = conversation
                return SessionResult(
                    ok=True,
                    action=action,
                    data={
                        "conversation_id": conversation,
                        "session_id": resolved_session_id,
                        "message_count": len(messages),
                    },
                )

            if action == "delete":
                if session_id:
                    resolved_session_id = session_id.strip()
                    await asyncio.to_thread(
                        self._store.delete_saved, player, resolved_session_id
                    )
                    return SessionResult(
                        ok=True,
                        action=action,
                        data={"deleted_session_id": resolved_session_id},
                    )
                if conversation_id:
                    conversation = normalize_conversation_id(conversation_id)
                    await asyncio.to_thread(
                        self._store.delete, player, conversation
                    )
                    self._runtime.pop(
                        (connection_id, player, conversation), None
                    )
                    if self.active_conversation(connection_id, player) == conversation:
                        self._active[player_key] = DEFAULT_CONVERSATION_ID
                    return SessionResult(
                        ok=True,
                        action=action,
                        data={"deleted_conversation_id": conversation},
                    )
                return self._session_error(
                    action,
                    "MISSING_TARGET",
                    "session_id or conversation_id is required",
                )

            if action == "clear":
                conversation = normalize_conversation_id(conversation_id or active)
                await asyncio.to_thread(
                    self._store.clear, player, conversation
                )
                self._runtime[(connection_id, player, conversation)] = []
                return SessionResult(
                    ok=True,
                    action=action,
                    data={"conversation_id": conversation, "message_count": 0},
                )

            if action == "status":
                messages = await self._load_history(
                    connection_id, player, active
                )
                return SessionResult(
                    ok=True,
                    action=action,
                    data={
                        "conversation_id": active,
                        "message_count": len(messages),
                        "is_active": True,
                    },
                )

            if action == "saved":
                sessions = await asyncio.to_thread(
                    self._store.list_saved, player
                )
                return SessionResult(
                    ok=True, action=action, data={"sessions": sessions}
                )
        except Exception as exc:  # noqa: BLE001 - 不泄露文件路径或正文
            return self._session_error(action, "SESSION_ERROR", sanitize_error(exc))

        return self._session_error(
            action, "INVALID_ACTION", f"unsupported session action: {action or '<empty>'}"
        )

    # -- 取消 -------------------------------------------------------------
    async def cancel_connection(self, connection_id: UUID) -> None:
        self._remember_cancelled_connection(connection_id)
        player_keys = self._player_keys_for_connection(connection_id)
        for key in player_keys:
            self._generations[key] += 1

        tasks = list(self._connection_tasks.get(connection_id, ()))
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        for key in player_keys:
            self._purge_player(key)

    async def cancel_player(self, connection_id: UUID, player_name: str) -> None:
        player = (player_name or "").strip()
        if not player:
            return
        player_key: PlayerKey = (connection_id, player)
        self._generations[player_key] += 1

        tasks = list(self._tasks.get(player_key, ()))
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._purge_player(player_key)

    # -- 查询 -------------------------------------------------------------
    def active_conversation(self, connection_id: UUID, player_name: str) -> str:
        return self._active.get(
            (connection_id, player_name), DEFAULT_CONVERSATION_ID
        )

    # -- 内部 -------------------------------------------------------------
    def _lock_for(self, player_key: PlayerKey) -> asyncio.Lock:
        lock = self._locks.get(player_key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[player_key] = lock
        return lock

    def _remember_cancelled_connection(self, connection_id: UUID) -> None:
        if connection_id in self._cancelled_connections:
            return
        self._cancelled_connections.add(connection_id)
        self._cancelled_order.append(connection_id)
        while len(self._cancelled_order) > _CLOSED_CONNECTION_MEMORY:
            self._cancelled_connections.discard(self._cancelled_order.popleft())

    def _is_stale(self, player_key: PlayerKey, generation: int) -> bool:
        return (
            player_key[0] in self._cancelled_connections
            or self._generations[player_key] != generation
        )

    def _model_for(
        self, config: ProviderConfig, provider_name: str | None
    ) -> Model:
        if self._model_factory is not None:
            return self._model_factory(config)
        assert self._registry is not None
        return self._registry.get_model(provider_name)

    def _model_settings(self, provider_name: str | None) -> ModelSettings | None:
        if self._registry is None:
            return None
        return self._registry.model_settings(provider_name)

    async def _load_history(
        self, connection_id: UUID, player_name: str, conversation_id: str
    ) -> list[Any]:
        key: RuntimeKey = (connection_id, player_name, conversation_id)
        cached = self._runtime.get(key)
        if cached is not None:
            return list(cached)
        messages = await asyncio.to_thread(
            self._store.load, player_name, conversation_id
        )
        self._runtime[key] = list(messages)
        return messages

    async def _emit(self, sink: EventSink, event: Any) -> None:
        try:
            await sink(event)
        except Exception:  # noqa: BLE001 - 呈现失败不改变运行终态
            return

    def _player_keys_for_connection(self, connection_id: UUID) -> list[PlayerKey]:
        keys: set[PlayerKey] = {
            (key[0], key[1])
            for key in self._runtime
            if key[0] == connection_id
        }
        for mapping in (
            self._active,
            self._generations,
            self._pending,
            self._tasks,
            self._locks,
        ):
            for key in mapping:
                if key[0] == connection_id:
                    keys.add(key)
        return list(keys)

    def _purge_player(self, player_key: PlayerKey) -> None:
        connection_id, player_name = player_key
        for key in [
            key
            for key in self._runtime
            if key[0] == connection_id and key[1] == player_name
        ]:
            self._runtime.pop(key, None)
        self._active.pop(player_key, None)
        self._locks.pop(player_key, None)
        self._generations.pop(player_key, None)
        self._pending.pop(player_key, None)
        self._tasks.pop(player_key, None)

    def _forget_task(
        self,
        player_key: PlayerKey,
        connection_id: UUID,
        task: asyncio.Task[None],
    ) -> None:
        bucket = self._tasks.get(player_key)
        if bucket is not None:
            bucket.discard(task)
            if not bucket:
                self._tasks.pop(player_key, None)
        connection_bucket = self._connection_tasks.get(connection_id)
        if connection_bucket is not None:
            connection_bucket.discard(task)
            if not connection_bucket:
                self._connection_tasks.pop(connection_id, None)

    @staticmethod
    def _session_error(action: str, code: str, message: str) -> SessionResult:
        return SessionResult(
            ok=False, action=action, error_code=code, error_message=message
        )


__all__ = ["AgentApplication", "ModelFactory"]
