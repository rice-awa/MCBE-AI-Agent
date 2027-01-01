"""``AgentApplication``：队列、每玩家串行、取消与会话历史的所有者。

Gateway 只调用 ``submit`` / ``session`` / ``ensure_session`` /
``cancel_connection`` / ``cancel_player`` / ``request_stop``；本模块不导入 SDK
DTO、DDUI 类型或分片逻辑。

会话生命周期：

* 新连接的玩家初始没有 active 会话；第一次聊天或 ``new`` 时创建。
* 已运行的聊天轮次按原会话保存轨迹，只有成功轮次写最终答复。
* 上下文从会话历史加载：启用压缩时超阈值才摘要最旧整轮并按 ``keep_tokens`` 保留
  尾部原文；压缩失败、超时或摘要过期时只在内存内按预算裁剪，不改变本轮终态，也不落盘。
"""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict, deque
from collections.abc import Callable
from contextlib import AsyncExitStack
from dataclasses import replace
from pathlib import Path
from types import TracebackType
from typing import Any
from uuid import UUID, uuid4

from pydantic_ai import Agent, ModelSettings, capture_run_messages
from pydantic_ai.messages import ModelMessage, ModelRequest
from pydantic_ai.models import Model
from pydantic_ai_harness.skills import SkillCatalog

from config.logging import get_logger
from config.observability import (
    record_request_finished,
    record_request_start,
    record_step_event,
    step_event_recorder,
)
from config.settings import ProviderConfig, Settings
from services.agent.agent_core import (
    RunOutcome,
    build_agent,
    interrupted_history,
    prepare_history,
    run_agent,
    sanitize_error,
)
from services.agent.compaction import compaction_plan, count_user_turns, maybe_compact
from services.agent.context import token_budget, trim_history
from services.agent.contracts import (
    DynamicCodeBinding,
    DynamicCodeGateway,
    SnapshotGateway,
    WikiGateway,
    WorldBinding,
    WorldGateway,
)
from services.agent.error_feedback import LastOutcome, feedback_reminder, interrupted_prompt
from services.agent.events import (
    EventSink,
    Notice,
    RunCompleted,
    RunFailed,
    SessionResult,
    SubmitResult,
    TextDelta,
)
from services.agent.gateway_retry import ModelPermissionDenied, model_access
from services.agent.history import ConversationStore
from services.agent.mcp import McpRuntime, McpServerStatus, start_mcp
from services.agent.progress import ProgressCapability, ProgressRun, ProgressStore
from services.agent.prompts import load_system_prompt
from services.agent.providers import ModelRegistry
from services.agent.reminders import (
    Reminder,
    build_reminder_text,
    render_fault_tokens,
    script_fault_part,
)
from services.agent.skills import (
    available_model_skills,
    build_skills,
    load_skill_catalog,
    render_skill_catalog,
    tool_guidance,
)
from services.agent.steering import SteerInbox
from services.agent.tools import TOOL_REGISTRY, AgentDeps, ToolManager
from services.agent.wiki import UnavailableWikiGateway
from services.agent.workspace import (
    WORKSPACE_TOOL_NAMES,
    WorkspaceFileConflict,
    WorkspacePermissionDenied,
    WorkspaceRuntime,
)
from services.agent.workspace_manager import WorkspaceManager
from services.permissions import PermissionService

logger = get_logger(__name__)

PlayerKey = tuple[UUID, str]
ModelFactory = Callable[[ProviderConfig], Model]

# Connection ids are never reused, so remembering every closed one would grow
# without bound over a long-running world with frequent reconnects. Only recent
# closures are needed to reject a submit that races teardown.
_CLOSED_CONNECTION_MEMORY = 256
_HISTORY_TURNS_FOR_DDUI = 20
_SESSION_ACTIONS = frozenset({"list", "new", "clear", "resume", "history"})
#: 审计里保存的注入文本预览上限；完整文本只存在于本次请求。
_REMINDER_PREVIEW_CHARS = 200
#: 主动诊断的固定补充指令：只解释、不执行，也不要求玩家重复输入。
_DIAGNOSIS_INSTRUCTIONS = (
    "本轮由宿主自动发起，玩家没有输入新的消息。上面是原脚本运行故障的诊断数据："
    "请直接告知发布者故障位置、已停止的任务范围和下一步排查建议。"
    "不要声称已修改脚本或世界，不要重放原操作，也不要要求玩家重新描述问题。"
)


async def _wait_for_write(task: asyncio.Task[None]) -> asyncio.CancelledError | None:
    """线程写入无法撤销。延后传播取消，由调用方读取 task.result() 并结算。"""
    cancellation = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            cancellation = exc
        except Exception:
            # 写入异常留给调用方处理，不能覆盖已收到的取消。
            break
    return cancellation


class AgentApplication:
    """Agent 的应用层。"""

    def __init__(
        self,
        settings: Settings,
        snapshots: SnapshotGateway,
        *,
        model_factory: ModelFactory | None = None,
        world: WorldGateway | None = None,
        wiki: WikiGateway | None = None,
        dynamic_code: DynamicCodeGateway | None = None,
        permissions: PermissionService | None = None,
    ) -> None:
        self._settings = settings
        self._permissions = permissions if permissions is not None else PermissionService(settings)
        self._snapshots = snapshots
        self._world = world if world is not None else WorldBinding()
        self._wiki = wiki if wiki is not None else UnavailableWikiGateway()
        self._dynamic_code = (
            dynamic_code if dynamic_code is not None else DynamicCodeBinding()
        )
        self._store = ConversationStore(settings.storage.conversations_dir)
        self._progress = ProgressStore(
            Path(settings.storage.conversations_dir) / "progress.sqlite3"
        )
        self._world_ids: dict[UUID, str] = {}
        self._world_lookups: dict[UUID, asyncio.Task[str | None]] = {}
        self._model_factory = model_factory
        self._registry = None if model_factory is not None else ModelRegistry(settings)
        # 启动时解析一次工具集合；未知工具名在这里（监听之前）失败。
        self._tools = ToolManager.from_settings(settings.agent)
        # 压缩 provider 指向不存在的实例时在监听之前失败。
        compaction_provider = settings.agent.compaction.provider
        if compaction_provider is not None:
            try:
                settings.providers.get(compaction_provider)
            except KeyError as exc:
                raise ValueError(
                    f"agent.compaction.provider {compaction_provider!r} 不存在：{exc}"
                ) from exc
        # 启动时加载一次；Agent 构造与上下文裁剪必须使用同一份文本。
        instructions = load_system_prompt(settings.agent.system_prompt_file)
        self._instructions = instructions
        # 未绑定世界的轮次不注册任何工作区工具。
        self._chat_tools = replace(
            self._tools,
            enabled=tuple(t for t in self._tools.enabled if t.name not in WORKSPACE_TOOL_NAMES),
        )
        self._workspaces = (
            WorkspaceManager(settings, self._build_agent)
            if settings.agent.workspace.enabled else None
        )
        self._mcp = McpRuntime()
        self._agent = self._build_agent()
        # 诊断只使用固定指令与空工具：不能借故障获得写入能力、重放或连续修复。
        self._diagnosis_instructions = (
            f"{instructions}\n\n{_DIAGNOSIS_INSTRUCTIONS}"
            if instructions
            else _DIAGNOSIS_INSTRUCTIONS
        )
        self._diagnosis_agent = build_agent(
            settings,
            instructions=self._diagnosis_instructions,
            tools=ToolManager(enabled=(), disabled=(), hidden_note_names=frozenset()),
        )
        # Private diagnostic text is not an observability transcript. Only our
        # bounded, redacted lifecycle events below describe this extra request.
        self._diagnosis_agent.instrument = False
        self._skill_names: tuple[str, ...] = ()
        self._skill_catalog: SkillCatalog | None = None

        self._locks: dict[PlayerKey, asyncio.Lock] = {}
        self._admission: dict[PlayerKey, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._session_locks: dict[PlayerKey, asyncio.Lock] = {}
        self._active: dict[PlayerKey, str] = {}
        self._generations: dict[PlayerKey, int] = defaultdict(int)
        self._pending: dict[PlayerKey, int] = defaultdict(int)
        self._tasks: dict[PlayerKey, set[asyncio.Task[None]]] = defaultdict(set)
        self._stoppable_tasks: set[asyncio.Task[None]] = set()
        self._connection_tasks: dict[UUID, set[asyncio.Task[None]]] = defaultdict(set)
        self._cancelled_connections: set[UUID] = set()
        self._cancelled_order: deque[UUID] = deque()
        self._stop_waiters: set[asyncio.Task[None]] = set()
        self._notice_tasks: set[asyncio.Task[None]] = set()
        self._finished_runs: set[str] = set()
        # 每玩家上一轮终态：只在同连接内有效，断线重连后随运行时一起丢弃。
        self._last_outcome: dict[PlayerKey, LastOutcome] = {}
        # 每个活跃 run 的中途消息入口；run 结束（或取消）时注销。
        self._steer_inboxes: dict[PlayerKey, SteerInbox] = {}
        self._active_responses: dict[PlayerKey, str] = {}
        # 脚本故障主动诊断：每玩家至多一项在跑，冷却期内到达的故障合并。
        self._fault_tasks: dict[PlayerKey, asyncio.Task[None]] = {}
        # 运行/排队期间到达的故障信号：轮次收尾后再复核，不打断当前请求。
        self._fault_deferred: dict[PlayerKey, bool] = {}  # value: explicit resume still needs recovery
        self._fault_cooldown: dict[PlayerKey, float] = {}
        self._fault_access: Callable[[UUID, str, str], bool] | None = None
        # 诊断沿用玩家当前选中的实例；未选择时用默认实例。
        self._fault_provider = settings.providers.default
        self._fault_provider_for: (
            Callable[[UUID, str], str | None] | None
        ) = None
        self._fault_sink: Callable[[UUID, str, str], EventSink] | None = None
        self._shutdown = False

    # -- 生命周期 ---------------------------------------------------------
    async def start(self) -> None:
        await asyncio.to_thread(self._store.ensure_root)
        if self._workspaces is not None:
            await asyncio.to_thread(self._workspaces.ensure_roots)
        # Skill 解析失败（缺 description、YAML 非法、目录缺失）属于部署错误，在监听
        # 之前直接向上抛；MCP 探测失败只跳过对应 server，不阻塞聊天。
        skills = build_skills()
        catalog = await load_skill_catalog(skills)
        self._skill_names = tuple(skill.name for skill in catalog.skills)
        self._skill_catalog = catalog
        self._mcp = await start_mcp(
            self._settings.agent.mcp,
            local_tool_names={spec.name for spec in TOOL_REGISTRY},
        )
        self._agent = self._build_agent()

    def _build_agent(self, workspace: WorkspaceRuntime | None = None) -> Agent[AgentDeps, str]:
        return build_agent(
            self._settings,
            instructions=self._instructions,
            tools=self._tools if workspace else self._chat_tools,
            toolsets=self._mcp.toolsets,
            capabilities=[
                ProgressCapability(),
                *(workspace.capabilities() if workspace else ()),
            ],
        )

    def mcp_status(self) -> tuple[McpServerStatus, ...]:
        return tuple(self._mcp.statuses)

    def skill_names(self) -> tuple[str, ...]:
        return self._skill_names

    async def shutdown(self) -> None:
        self._shutdown = True
        tasks: list[asyncio.Task[Any]] = [task for bucket in self._tasks.values() for task in bucket]
        tasks.extend(self._world_lookups.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._workspaces is not None:
            await self._workspaces.clear()
        self._world_ids.clear()
        self._tasks.clear()
        self._connection_tasks.clear()
        for task in list(self._fault_tasks.values()):
            task.cancel()
        self._fault_tasks.clear()
        for task in list(self._notice_tasks):
            task.cancel()
        if self._notice_tasks:
            await asyncio.gather(*self._notice_tasks, return_exceptions=True)
        self._notice_tasks.clear()
        if self._registry is not None:
            await self._registry.shutdown()
        close_wiki = getattr(self._wiki, "aclose", None)
        if close_wiki is not None:
            await close_wiki()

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
        is_public: bool = False,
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

        resolved_provider = provider_name or self._settings.default_provider
        try:
            config = self._settings.provider(resolved_provider)
        except KeyError:
            return SubmitResult.rejected("UNKNOWN_PROVIDER")

        if resolved_provider != self._settings.default_provider and not self._permissions.allows(
            player, self.world_id_nowait(connection_id), "mcai.model"
        ):
            self._refresh_selection(connection_id, player)
            return SubmitResult.rejected(ModelPermissionDenied.code)

        player_key: PlayerKey = (connection_id, player)
        steer_inbox = self._steer_inboxes.get(player_key)
        buffered = len(steer_inbox) if steer_inbox is not None else 0
        if self._pending[player_key] + buffered >= self._settings.agent.max_pending_per_player:
            return SubmitResult.busy()

        # 玩家输入优先：正在跑的主动诊断让位，让这条消息不必等待诊断结束。
        self._cancel_fault_task(player_key)

        if (
            self._settings.agent.mid_turn.mode == "steer"
            and steer_inbox is not None
            and steer_inbox.accepting
            and steer_inbox.provider_name == resolved_provider
            # 可见范围变化时独立排队，避免私聊补充被注入公开回答。
            and steer_inbox.is_public == is_public
        ):
            if not steer_inbox.push(prompt):
                return SubmitResult.busy()
            self._notify_steered(player_key, sink)
            return SubmitResult.steered()

        # 客户端传入的 conversation_id 只对直接调用者生效；gateway 会先
        # ``ensure_session`` 再把宿主的 active 会话传进来。
        conversation = (
            (conversation_id or "").strip()
            or self._active.get(player_key)
            or self._new_conversation_id()
        )
        if conversation != self._active.get(player_key):
            self._last_outcome.pop(player_key, None)
        self._active[player_key] = conversation
        return self._enqueue(
            player_key, conversation, prompt, sink, config, resolved_provider,
            is_public=is_public,
            wait_for_handoff=steer_inbox.handoff if steer_inbox is not None and buffered else None,
        )

    def _refresh_selection(self, connection_id: UUID, player: str) -> None:
        # Gateway 持有个人选择；读取时清理已失效的选择，不修改排队请求的实例名。
        if self._fault_provider_for is not None:
            self._fault_provider_for(connection_id, player)

    def _enqueue(
        self, player_key: PlayerKey, conversation: str, prompt: str, sink: EventSink,
        config: ProviderConfig, resolved_provider: str,
        *, is_public: bool, wait_for_handoff: asyncio.Event | None = None, residual: bool = False,
    ) -> SubmitResult:
        """已受理的玩家输入或未送达的补充，作为独立的可停止请求排队。"""
        connection_id, player = player_key
        response_id = uuid4().hex
        generation = self._generations[player_key]
        self._pending[player_key] += 1

        # 受理即写一条 running 请求，让本地审计平台实时看到排队/运行中的请求。
        record_request_start(
            request_id=response_id,
            player=player,
            conversation=conversation,
            provider=resolved_provider,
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
                residual=residual,
                is_public=is_public,
                wait_for_handoff=wait_for_handoff,
                generation=generation,
                response_id=response_id,
            )
        )
        self._tasks[player_key].add(task)
        self._stoppable_tasks.add(task)
        self._connection_tasks[connection_id].add(task)
        task.add_done_callback(
            lambda finished: self._forget_task(
                player_key, connection_id, finished, response_id
            )
        )
        return SubmitResult.ok(response_id)

    def _cancel_fault_task(self, player_key: PlayerKey) -> None:
        task = self._fault_tasks.get(player_key)
        if task is not None and not task.done():
            self._fault_deferred.setdefault(player_key, False)
            task.cancel()

    def _notify_steered(self, player_key: PlayerKey, sink: EventSink) -> None:
        """steer 受理后的灰色提示；同步受理路径不能等待 sink，交给后台任务。"""

        if not self._settings.agent.mid_turn.notify_in_game:
            return
        notice = Notice(
            player_name=player_key[1],
            conversation_id=self._active.get(player_key, ""),
            response_id=self._active_responses.get(player_key, ""),
            text="已加入当前回合，模型会在下一步看到这条消息",
        )
        task = asyncio.get_running_loop().create_task(self._emit(sink, notice))
        self._notice_tasks.add(task)
        task.add_done_callback(self._notice_tasks.discard)

    async def _run(
        self,
        *,
        connection_id: UUID,
        player_name: str,
        conversation_id: str,
        text: str,
        sink: EventSink,
        config: ProviderConfig,
        provider_name: str,
        residual: bool,
        is_public: bool,
        wait_for_handoff: asyncio.Event | None,
        generation: int,
        response_id: str,
    ) -> None:
        player_key: PlayerKey = (connection_id, player_name)
        audit_finished = False
        terminal_sent = False
        failure_event: RunFailed | None = None
        # 本轮进入历史后才算成功；在此之前的所有退出路径都记成非 ok 终态。
        recorded_outcome = False
        succeeded = False

        # ---- 内部函数 ----

        def _record_outcome(outcome: LastOutcome, *, persisted: bool = False) -> None:
            """写下本轮的上一轮终态：成功清空，失败/取消/超时留待下一轮注入。"""

            nonlocal recorded_outcome
            recorded_outcome = True
            if (
                self._is_stale(player_key, generation)
                or self._active.get(player_key) != conversation
                or conversation != conversation_id
            ):
                return
            delivered = tuple(steer_inbox.delivered) if steer_inbox is not None else ()
            self._last_outcome[player_key] = (
                outcome if persisted else outcome.with_request(previous, text, delivered)
            )

        captured: list[ModelMessage] | None = None

        async def save_interruption(outcome: LastOutcome) -> None:
            if captured is None:
                _record_outcome(outcome)
                return
            # 即使断线或切换会话，也只写最初绑定的对话。先完成写入再交出玩家锁。
            cancellation: asyncio.CancelledError | None = None
            try:
                user = interrupted_prompt(text)
                messages = interrupted_history(captured, response_id, user, outcome.code or "LLM_ERROR")
                write = asyncio.to_thread(
                    self._store.append_turn, player_name, conversation, run_id=response_id,
                    user=user, assistant="", usage=None, messages=messages,
                    reminders=reminder_items, status=outcome.kind, code=outcome.code,
                )
                append_task = asyncio.create_task(write)
                cancellation = await _wait_for_write(append_task)
                append_task.result()
            except Exception as exc:
                logger.warning("interrupted_history_failed", response_id=response_id,
                               error_type=type(exc).__name__)
                _record_outcome(outcome)
            else:
                _record_outcome(outcome, persisted=True)
            if cancellation is not None:
                raise cancellation

        async def record_interruption(
            exc_type: type[BaseException] | None, exc: BaseException | None,
            traceback: TracebackType | None,
        ) -> None:
            # 在交接、释放玩家锁之前记录异常。未取得锁就取消的排队消息不覆盖活跃轮次。
            if recorded_outcome:
                return
            if isinstance(exc, asyncio.CancelledError):
                await save_interruption(LastOutcome.cancelled())
            else:
                message = sanitize_error(exc) if exc else "本轮运行异常中断"
                await save_interruption(LastOutcome.from_error("LLM_ERROR", message))

        def finish(**kwargs: Any) -> None:
            # 记终态的同时登记：``_forget_task`` 靠它判断「这一轮是否已经有终态」。
            # 用「已记录」而不是「已开始」判定，才能同时覆盖从未开始就被取消、
            # 以及取消处理里再被取消（终态没来得及写）两种情况。
            self._finished_runs.add(response_id)
            record_request_finished(**kwargs)

        # 已写入 JSONL、但尚未记录终态/发出终止事件的轮次；取消时需要回滚。
        turn_run_id: str | None = None
        conversation = conversation_id
        streamed: list[str] = []
        # 本轮的 steer 入口；注册前到达的消息走普通 queue。
        steer_inbox: SteerInbox | None = None
        inbox = None
        release_reason = "LLM_ERROR"
        run_deps: AgentDeps | None = None
        progress: ProgressRun | None = None
        announced: set[str] = set()

        async def notify_execution(stage: str) -> None:
            messages = {
                "scheduled": "已登记游戏回调。",
                "failed": "脚本执行失败。",
            }
            if stage in announced or self._is_stale(player_key, generation):
                return
            announced.add(stage)
            await self._emit(sink, Notice(
                player_name=player_name, conversation_id=conversation,
                response_id=response_id, text=messages[stage],
            ))

        async def capture_sink(event: Any) -> None:
            if isinstance(event, TextDelta) and event.text:
                streamed.append(event.text)
            await self._emit(sink, event)

        progress_note: str | None = None

        async def finish_player_turn() -> None:
            nonlocal progress_note
            current_task = asyncio.current_task()
            if current_task is not None:
                self._stoppable_tasks.discard(current_task)
            if self._steer_inboxes.get(player_key) is steer_inbox:
                self._steer_inboxes.pop(player_key, None)
            if self._active_responses.get(player_key) == response_id:
                self._active_responses.pop(player_key, None)
            # 在第一次 await 前交接，#stop 始终能找到原轮或续跑请求。
            if steer_inbox is not None:
                try:
                    if (
                        steer_inbox
                        and current_task is not None
                        and not current_task.cancelling()
                        and not self._shutdown
                        and not self._is_stale(player_key, generation)
                    ):
                        reset = getattr(sink, "reset", None)
                        if callable(reset):
                            reset()
                        self._enqueue(
                            player_key, conversation, "\n".join(steer_inbox.drain()),
                            sink, config, provider_name, is_public=is_public, residual=True,
                        )
                finally:
                    # 续跑任务先排玩家锁；尚未启动的独立请求也必须等到它排好。
                    asyncio.get_running_loop().call_soon(steer_inbox.handoff.set)
            if run_deps and (draft := run_deps.workspace_draft) and draft.pending:
                logger.warning(
                    "workspace_draft_retained", response_id=response_id,
                    player_name=player_name, recovery=str(draft.directory),
                )
            if progress is not None:
                try:
                    saved = steer_inbox is None or await steer_inbox.flush()
                    progress_note = await progress.finish(success=succeeded)
                    if not saved:
                        logger.warning("steer_checkpoint_failed", response_id=response_id)
                        progress_note = "进度保存失败。"
                except Exception as exc:
                    progress_note = "进度保存失败。"
                    logger.warning("checkpoint_finish_failed", error_type=type(exc).__name__)

        try:
            # 独立提交按到达顺序进入玩家锁。即使模型已取走补充，后到请求也不能
            # 越过正在等交接的队首。续跑直接排玩家锁，不等待自己的交接。
            if not residual:
                async with self._admission[player_key]:
                    if wait_for_handoff is not None:
                        await wait_for_handoff.wait()
            # 下一轮会接管进度记录，必须先在玩家锁内完成本地交接。游戏清理留在锁外。
            async with self._lock_for(player_key), AsyncExitStack() as handoff:
                handoff.push_async_callback(finish_player_turn)
                if self._is_stale(player_key, generation):
                    finish(
                        request_id=response_id,
                        success=False,
                        code="CANCELLED",
                        message="已停止。",
                    )
                    return

                previous = (
                    self._last_outcome.pop(player_key, None)
                    if self._active.get(player_key) == conversation_id else None
                )
                handoff.push_async_exit(record_interruption)
                # 会话文件可能尚未落盘（submit 只分配了 id），运行前确保 meta 头存在。
                conversation = await self.ensure_session(
                    connection_id, player_name
                )
                stored_history = await asyncio.to_thread(
                    self._store.load, player_name, conversation
                )
                world_id = await self._resolve_world(connection_id)

                def current() -> frozenset[str]:
                    return self._permissions.capabilities(player_name, world_id)

                initial = current()

                def capabilities() -> frozenset[str]:
                    return initial & current()

                def model_allowed() -> bool:
                    return provider_name == self._settings.default_provider or "mcai.model" in capabilities()

                if not model_allowed():
                    self._refresh_selection(connection_id, player_name)
                    code, message = ModelPermissionDenied.code, ModelPermissionDenied.message
                    finish(request_id=response_id, success=False, code=code, message=message)
                    audit_finished = recorded_outcome = terminal_sent = True
                    await self._emit(sink, RunFailed(player_name, conversation, response_id, code, message))
                    return

                binding = None
                if world_id and "mcai.workspace" in initial and self._workspaces is not None:
                    binding = await self._workspaces.bind(world_id)
                    log = logger.info if binding else logger.warning
                    log("workspace_bound" if binding else "workspace_bind_failed",
                        connection_id=str(connection_id), world_id=world_id)
                workspace = binding.runtime if binding else None
                tools = self._tools if binding else self._chat_tools
                available_tools = frozenset(spec.name for spec in tools.enabled)
                catalog = self._skill_catalog
                run_skills = available_model_skills(
                    catalog, available_tools=available_tools, capabilities=capabilities(),
                ) if catalog else {}

                def extra_instructions() -> str:
                    nodes = capabilities()
                    skills = available_model_skills(
                        catalog, available_tools=available_tools, capabilities=nodes,
                    ) if catalog else {}
                    sections = (
                        tools.disabled_prompt_note(nodes),
                        tool_guidance(available_tools, nodes, workspace=bool(binding)),
                        render_skill_catalog(catalog, skills) if catalog else "",
                    )
                    return "\n\n".join(filter(None, sections))

                extra = extra_instructions()
                run_instructions = f"{self._instructions}\n\n{extra}" if extra else self._instructions
                history = prepare_history(stored_history, skills=run_skills, nodes=capabilities())
                model = self._model_for(config, provider_name)
                model_settings = self._model_settings(provider_name)

                compaction = self._settings.agent.compaction
                # 脚本故障诊断有独立的结构化预留，先于任何历史裁剪占位。
                fault_reserve = self._fault_reserve(bool(world_id) and "mcai.script" in capabilities())
                needs_budget_check = False
                if compaction.enabled:
                    # 摘要式压缩：超阈值时把最旧整轮折叠成摘要，并按 keep_tokens 保留
                    # 尾部原文。失败、超时或写入冲突时，组装提醒后再按硬预算裁剪。
                    history, needs_budget_check = await self._maybe_compact_history(
                        history=history,
                        stored_history=stored_history,
                        skills=run_skills,
                        model=model,
                        model_settings=model_settings,
                        config=config,
                        provider_label=provider_name,
                        conversation=conversation,
                        response_id=response_id,
                        sink=sink,
                        player_name=player_name,
                        fault_reserve=fault_reserve,
                        instructions=run_instructions,
                        model_allowed=model_allowed,
                        capabilities=capabilities,
                    )

                # 提醒在压缩之后组装：压缩阈值口径不含提醒文本；提醒只通过
                # reserve_text 参与裁剪的硬预算，也不会被当成历史轮次。
                agent_cfg = self._settings.agent
                durable_reminders = await asyncio.to_thread(
                    self._store.latest_durable_reminders,
                    player_name,
                    conversation,
                )
                reminder_items: list[Reminder] = [*durable_reminders]
                progress = await self._progress.bind(
                    world_id=world_id, player_name=player_name,
                    conversation_id=conversation, prompt=text, capabilities=current,
                    initial_capabilities=initial,
                    enabled_tools=available_tools | ({"workspace_files"} if binding else set()),
                    allow_commands=agent_cfg.dynamic_js.enabled and agent_cfg.dynamic_js.allow_commands,
                )
                # 上一轮失败/取消/超时：注入一次 volatile 提醒，取走即消费，不在下一轮重放。
                error_feedback = feedback_reminder(
                    previous,
                    max_tokens=agent_cfg.reminder_max_tokens,
                )
                if error_feedback is not None:
                    reminder_items.append(error_feedback)
                reminder_text = build_reminder_text(
                    reminder_items, max_tokens=agent_cfg.reminder_max_tokens
                )
                # 审计预览不复制玩家摘录；请求实录保留模型实际收到的内容。
                preview = reminder_text or ""
                if error_feedback is not None:
                    preview = preview.replace(error_feedback.text, error_feedback.text.splitlines()[0])
                record_step_event(
                    response_id,
                    "step.reminder",
                    {
                        "keys": [item.key for item in reminder_items],
                        "chars": len(reminder_text) if reminder_text else 0,
                        "injected": reminder_text is not None,
                        "preview": preview[:_REMINDER_PREVIEW_CHARS],
                    },
                )
                if previous is not None and previous.kind != "ok":
                    record_step_event(
                        response_id,
                        "step.error_feedback",
                        {
                            "kind": previous.kind,
                            "code": previous.code,
                            "message": (previous.message or "")[:_REMINDER_PREVIEW_CHARS],
                            "injected": error_feedback is not None,
                        },
                    )

                if needs_budget_check:
                    # 只裁剪请求副本（计入提醒文本），下一轮仍从全量历史尝试压缩。
                    history = trim_history(
                        history,
                        context_window=config.context_window,
                        output_reserve=agent_cfg.output_reserve_for(config.context_window),
                        instructions=run_instructions,
                        reserve_text=reminder_text or "",
                        reserve_tokens=fault_reserve,
                    )

                steer_inbox = SteerInbox(
                    capacity=self._settings.agent.max_pending_per_player,
                    provider_name=provider_name,
                    is_public=is_public,
                    checkpoint=progress.steer,
                    allowed=model_allowed,
                )
                self._steer_inboxes[player_key] = steer_inbox
                self._active_responses[player_key] = response_id

                if world_id and "mcai.script" in capabilities() and agent_cfg.dynamic_js.enabled:
                    inbox = await self._dynamic_code.script_inbox(
                        connection_id, world_id, player_name, response_id,
                        fault_reserve,
                        conversation_id=conversation,
                    )
                if inbox is not None:
                    inbox.require(lambda: model_allowed() and self._trusted(player_key, conversation)
                                  and self._world_ids.get(connection_id) == world_id)
                run_deps = AgentDeps(
                    conversation_id=conversation,
                    connection_id=connection_id,
                    player_name=player_name,
                    request_id=response_id,
                    snapshots=self._snapshots,
                    world=self._world,
                    wiki=self._wiki,
                    dynamic_js=self._dynamic_code,
                    command_denylist=tuple(
                        self._settings.agent.command_denylist
                    ),
                    reminder_text=reminder_text,
                    script_inbox=inbox,
                    steering=steer_inbox,
                    progress=progress,
                    notify_execution=notify_execution,
                    capabilities=capabilities,
                    enabled_tools=available_tools,
                    workspace_runtime=workspace,
                    export_service=binding.exporter if binding else None,
                    workspace_persist_allowed=tools.workspace_persist_allowed,
                    workspace_list_allowed="list_js_deployments" in available_tools,
                    skills=run_skills,
                )
                if workspace:
                    run_deps.workspace_draft = workspace.new_draft(allows=run_deps.allows)
                captured = handoff.enter_context(capture_run_messages())
                outcome: RunOutcome = await run_agent(
                    binding.agent if binding else self._agent,
                    instructions=self._instructions,
                    extra_instructions=extra_instructions,
                    model=model,
                    model_settings=model_settings,
                    prompt=text,
                    history=history,
                    deps=run_deps,
                    settings=self._settings,
                    sink=capture_sink,
                    player_name=player_name,
                    conversation_id=conversation,
                    response_id=response_id,
                    provider_name=provider_name,
                    # 步骤级审计：审计关闭时是 None，Agent 事件循环直接跳过。
                    audit=step_event_recorder(response_id),
                    workspace=run_deps.workspace_draft,
                )

                # 落盘和发送终态期间不再接收补充；未送达消息仍占容量，直到锁内交接。
                steer_inbox.accepting = False
                if not model_allowed():
                    self._refresh_selection(connection_id, player_name)

                draft = run_deps.workspace_draft
                if outcome.success and draft and draft.pending and not self._is_stale(player_key, generation):
                    try:
                        await draft.publish()
                    except WorkspaceFileConflict as exc:
                        outcome = RunOutcome.failed(
                            exc.reason, f"文件已变更，整组未发布：{exc.path}。草稿 {draft.directory.name}",
                            outcome.text,
                        )
                    except WorkspacePermissionDenied as exc:
                        outcome = RunOutcome.failed(exc.reason, f"{exc}。草稿 {draft.directory.name}", outcome.text)
                    except OSError:
                        outcome = RunOutcome.failed(
                            "WORKSPACE_IO_ERROR", f"工作区发布失败。草稿 {draft.directory.name}", outcome.text,
                        )
                    else:
                        record_step_event(response_id, "step.workspace_published", {"status": "published"})
                release_reason = "turn_completed" if outcome.success else outcome.error_code or "LLM_ERROR"

                # 失败/超时/使用量超限：立即记录失败终态，部分输出进入审计。
                if not outcome.success:
                    finish(
                        request_id=response_id,
                        success=False,
                        text=outcome.partial_text,
                        code=outcome.error_code,
                        message=outcome.error_message,
                    )
                    audit_finished = True
                    failure_event = RunFailed(
                        player_name=player_name,
                        conversation_id=conversation,
                        response_id=response_id,
                        code=outcome.error_code or "LLM_ERROR",
                        message=outcome.error_message or "模型调用失败",
                    )
                    await save_interruption(
                        LastOutcome.from_error(
                            outcome.error_code, outcome.error_message
                        )
                    )
                    if not self._is_stale(player_key, generation):
                        await self._emit(sink, failure_event)
                        terminal_sent = True
                    return

                # 成功文本在写盘成功前不算完成：切换会话/取消后不得落盘。
                if self._is_stale(player_key, generation):
                    finish(
                        request_id=response_id,
                        success=False,
                        text=outcome.text,
                        code="CANCELLED",
                        message="已停止。",
                    )
                    audit_finished = True
                    await save_interruption(LastOutcome.cancelled())
                    return

                # 成功答复与运行轨迹一起提交。
                committed, append_error = await self._commit_turn(
                    player_name=player_name,
                    conversation_id=conversation,
                    run_id=response_id,
                    user=text,
                    assistant=outcome.text,
                    usage=outcome.usage,
                    messages=outcome.messages,
                    reminders=reminder_items,
                )
                if not committed:
                    # 落盘失败时审计不能被留成 ``ok``：本轮没有进入会话历史。
                    finish(
                        request_id=response_id,
                        success=False,
                        text=outcome.text,
                        code="SESSION_ERROR",
                        message=append_error or "无法保存对话记录",
                    )
                    audit_finished = True
                    _record_outcome(
                        LastOutcome.from_error(
                            "SESSION_ERROR", append_error or "无法保存对话记录"
                        )
                    )
                    if not self._is_stale(player_key, generation):
                        terminal_sent = True
                        await self._emit(
                            sink,
                            RunFailed(
                                player_name=player_name,
                                conversation_id=conversation,
                                response_id=response_id,
                                code="SESSION_ERROR",
                                message="对话保存失败。",
                            ),
                        )
                    return

                turn_run_id = response_id

                # 写盘后才发现会话已切换/取消：回滚该轮，审计与磁盘保持一致。
                if self._is_stale(player_key, generation):
                    await self._rollback_turn(
                        player_name, conversation, response_id
                    )
                    turn_run_id = None
                    finish(
                        request_id=response_id,
                        success=False,
                        text=outcome.text,
                        code="CANCELLED",
                        message="已停止。",
                    )
                    audit_finished = True
                    await save_interruption(LastOutcome.cancelled())
                    return

                # JSONL 已提交后才把审计标成成功，成功只记录这一次。
                finish(
                    request_id=response_id,
                    success=True,
                    text=outcome.text,
                    usage=outcome.usage,
                )
                audit_finished = True
                _record_outcome(LastOutcome.ok())
                succeeded = True
                turn_run_id = None
                await self._emit(
                    sink,
                    RunCompleted(
                        player_name=player_name,
                        conversation_id=conversation,
                        response_id=response_id,
                        text=outcome.text,
                        usage=dict(outcome.usage),
                    ),
                )
                # 标记放在 emit 之后：stop 落在「审计已 ok、事件还没发出去」的窗口时，
                # 取消处理仍会补一个终态，玩家不会被晾在没有收尾的流里。
                terminal_sent = True
        except asyncio.CancelledError:
            release_reason = "cancelled"
            # 写入已提交但终态尚未记录：回滚该轮，避免取消的轮次留在 JSONL。
            if turn_run_id is not None:
                await self._rollback_turn(
                    player_name, conversation, turn_run_id
                )
            if not audit_finished:
                finish(
                    request_id=response_id,
                    success=False,
                    text="".join(streamed),
                    code="CANCELLED",
                    message="已停止。",
                )
            if not terminal_sent and not self._is_stale(player_key, generation):
                terminal_sent = True
                await self._emit(
                    sink,
                    failure_event or RunFailed(
                        player_name=player_name,
                        conversation_id=self._active.get(
                            player_key, conversation
                        ),
                        response_id=response_id,
                        code="CANCELLED",
                        message="已停止。",
                    ),
                )
            raise
        except Exception as exc:  # noqa: BLE001 - 转为脱敏终态
            if turn_run_id is not None:
                await self._rollback_turn(
                    player_name, conversation, turn_run_id
                )
            if not audit_finished:
                finish(
                    request_id=response_id,
                    success=False,
                    text="".join(streamed),
                    code="LLM_ERROR",
                    message=sanitize_error(exc),
                )
            if not terminal_sent and not self._is_stale(player_key, generation):
                terminal_sent = True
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
            if inbox is not None:
                inbox.release(release_reason)
            if progress_note and not self._is_stale(player_key, generation):
                await self._emit(sink, Notice(
                    player_name=player_name, conversation_id=conversation,
                    response_id=response_id, text=progress_note,
                ))
            try:
                cleanup = await asyncio.wait_for(
                    self._dynamic_code.cleanup(player_name, response_id),
                    timeout=2.0,
                )
                record_step_event(
                    response_id,
                    "step.dynamic_js_cleanup",
                    cleanup.as_tool_result(),
                )
            except Exception:  # noqa: BLE001 - cleanup is best effort at a terminal boundary
                logger.warning(
                    "dynamic_js_cleanup_failed",
                    player_name=player_name,
                    request_id=response_id,
                    exc_info=True,
                )
            self._pending[player_key] = max(0, self._pending.get(player_key, 1) - 1)
            if (
                player_key in self._fault_deferred
                and self._pending[player_key] == 0
            ):
                # 最后一问的请求已发出后到达的故障：本轮已无法自然注入，
                # 收尾后交给一次有界诊断（每个原发布请求最多一次）。
                recover = self._fault_deferred.pop(player_key)
                if not self._is_stale(player_key, generation):
                    self._schedule_fault_check(connection_id, player_name, recover=recover)

    async def _maybe_compact_history(
        self,
        *,
        history: list[ModelMessage],
        model: Model,
        model_settings: ModelSettings | None,
        config: ProviderConfig,
        provider_label: str,
        conversation: str,
        response_id: str,
        sink: EventSink,
        player_name: str,
        stored_history: list[ModelMessage],
        skills: dict[str, str],
        fault_reserve: int = 0,
        instructions: str | None = None,
        model_allowed: Callable[[], bool] | None = None,
        capabilities: Callable[[], frozenset[str]] = frozenset,
    ) -> tuple[list[ModelMessage], bool]:
        """启用压缩时的历史准备：超阈值才摘要，失败/超时降级，取消原样传播。

        并发写入使原历史失效时跳过摘要，返回 ``(按本轮权限处理的新历史, True)``。
        成功时落一条 ``summary`` 行（``turn`` 行不改）并返回
        ``(压缩后的历史, False)``；失败/超时返回 ``(原历史, True)``，由调用方在提醒组装
        之后按硬预算做一次内存内紧急裁剪；没有可折叠内容时返回 ``(原历史, False)``，
        不提示也不记失败审计，只补一条带 ``skipped`` 的 ``compaction_finished`` 让轨迹
        正常收尾。
        """

        agent_cfg = self._settings.agent
        compaction = agent_cfg.compaction
        plan = compaction_plan(
            history,
            config=compaction,
            context_window=config.context_window,
            output_reserve=agent_cfg.output_reserve_for(config.context_window),
            instructions=instructions if instructions is not None else self._instructions,
            reserve_tokens=fault_reserve,
        )
        if plan is None:
            # 未超阈值、没有可用预算，或尾部已覆盖全部历史：历史原样送入模型。
            return history, False

        # 轮次口径：只数含 ``UserPromptPart`` 的请求，避免把前一条摘要消息
        # （它不是用户轮次）也算进去，导致审计里的 from_turns 比实际多 1。
        from_turns = count_user_turns(history)
        (
            summary_model,
            summary_settings,
            summary_provider,
            summary_model_name,
        ) = self._compaction_model(model, model_settings, provider_label, config)
        previous_covered = await asyncio.to_thread(
            self._store.latest_summary_covered_turns, player_name, conversation
        )

        t0 = time.time()
        record_step_event(
            response_id,
            "step.compaction_started",
            {
                "t0": t0,
                "threshold": plan.threshold,
                "keep_tokens": plan.keep_tokens,
                "from_turns": from_turns,
                "provider": summary_provider,
                "model": summary_model_name,
            },
        )
        if compaction.notify_in_game:
            await self._emit(
                sink,
                Notice(
                    player_name=player_name,
                    conversation_id=conversation,
                    response_id=response_id,
                    text="会话已自动开始压缩",
                ),
            )

        # 固定的内部摘要实例不受玩家选模权限控制。
        guard = model_allowed if summary_model is None and model_allowed else lambda: True
        if not guard():
            return history, True
        async with model_access(guard):
            outcome = await maybe_compact(
                history,
                plan=plan,
                model=model,
                model_settings=model_settings,
                config=compaction,
                conversation_id=conversation,
                summary_model=summary_model,
                summary_settings=summary_settings,
                previous_covered_turns=previous_covered,
            )
        t1 = time.time()

        current = None
        if outcome.status == "summarized":
            # 用脱敏前的原历史核对并发修改，绝对边界仍由 store 从落盘 turn 流推导。
            current = await asyncio.to_thread(
                self._store.append_summary,
                player_name,
                conversation,
                run_id=response_id,
                expected_history=stored_history,
                messages=outcome.history[: len(outcome.history) - outcome.kept_messages],
                kept_messages=outcome.kept_messages,
                covered_turns=outcome.covered_turns,
                provider=summary_provider,
                model=summary_model_name,
                usage=outcome.usage,
            )
            if current is not None:
                # 另一连接已更新会话。丢弃旧摘要，新历史仍须按本轮可见范围处理。
                history = prepare_history(current, skills=skills, nodes=capabilities())

        if outcome.status == "summarized" and current is None:
            kept_turns = (
                count_user_turns(outcome.history[-outcome.kept_messages :])
                if outcome.kept_messages
                else 0
            )
            record_step_event(
                response_id,
                "step.compaction_finished",
                {
                    "t0": t0,
                    "t1": t1,
                    "duration_ms": max(0.0, (t1 - t0) * 1_000),
                    "threshold": plan.threshold,
                    "kept_turns": kept_turns,
                    "summary_chars": len(outcome.summary_text),
                    "summary": outcome.summary_text,
                    "kept_messages": outcome.kept_messages,
                    "covered_turns": outcome.covered_turns,
                    "usage": outcome.usage,
                    "ok": True,
                },
            )
            return outcome.history, False

        if outcome.status == "skipped" or current is not None:
            # 无可折叠内容或摘要过期均以 skipped 收尾。只有重读的新历史还需核对预算。
            record_step_event(
                response_id,
                "step.compaction_finished",
                {
                    "t0": t0,
                    "t1": t1,
                    "duration_ms": max(0.0, (t1 - t0) * 1_000),
                    "threshold": plan.threshold,
                    "keep_tokens": plan.keep_tokens,
                    "from_turns": from_turns,
                    "skipped": True,
                    "ok": True,
                },
            )
            return history, current is not None

        # 失败 / 超时（取消不走到这里）：审计 + 游戏内提示，由调用方做紧急裁剪。
        record_step_event(
            response_id,
            "step.compaction_failed",
            {
                "t0": t0,
                "t1": t1,
                "duration_ms": max(0.0, (t1 - t0) * 1_000),
                "threshold": plan.threshold,
                "code": outcome.code or "LLM_ERROR",
                "message": outcome.message or "压缩失败",
                "fallback": "emergency_trim",
            },
        )
        if compaction.notify_in_game:
            await self._emit(
                sink,
                Notice(
                    player_name=player_name,
                    conversation_id=conversation,
                    response_id=response_id,
                    text="会话压缩失败，本轮已回退为紧急裁剪",
                ),
            )
        return history, True

    def _compaction_model(
        self,
        model: Model,
        model_settings: ModelSettings | None,
        provider_label: str,
        config: ProviderConfig,
    ) -> tuple[Model | None, ModelSettings | None, str, str]:
        """摘要模型：``compaction.provider`` 非空时用该实例，否则沿用本轮 model。

        返回值最后一项是实际摘要模型的名称，供审计与 summary 行记录；它必须跟随
        摘要 provider，而不是本轮聊天 provider。
        """

        provider = self._settings.agent.compaction.provider
        if provider is None:
            return None, None, provider_label, config.model
        summary_config = self._settings.provider(provider)
        summary_model = self._model_for(summary_config, provider)
        summary_settings = self._model_settings(provider)
        return summary_model, summary_settings, provider, summary_config.model

    async def _commit_turn(
        self,
        *,
        player_name: str,
        conversation_id: str,
        run_id: str,
        user: str,
        assistant: str,
        usage: dict[str, int] | None,
        messages: list[ModelMessage],
        reminders: list[Reminder] | None = None,
    ) -> tuple[bool, str | None]:
        """Append one successful turn; cancellation-safe.

        ``asyncio.to_thread`` cannot interrupt a running write, so on
        cancellation we wait for the worker to finish and roll the turn back
        before re-raising.  Returns ``(committed, error_message)``; failures are
        reported instead of raised so the caller can record an explicit
        ``SESSION_ERROR`` terminal state.
        """

        append_task = asyncio.create_task(
            asyncio.to_thread(
                self._store.append_turn,
                player_name,
                conversation_id,
                run_id=run_id,
                user=user,
                assistant=assistant,
                usage=usage,
                messages=messages,
                reminders=reminders,
            )
        )
        cancellation = await _wait_for_write(append_task)
        try:
            append_task.result()
        except Exception as exc:  # 即使写入失败，取消时仍需回滚可能已写入的记录。
            if cancellation is None:
                return False, sanitize_error(exc)
        if cancellation is not None:
            rollback = asyncio.create_task(
                self._rollback_turn(player_name, conversation_id, run_id)
            )
            await _wait_for_write(rollback)
            rollback.result()
            raise cancellation
        return True, None

    async def _rollback_turn(
        self, player_name: str, conversation_id: str, run_id: str
    ) -> None:
        """Remove a turn that must not survive (cancelled/stale); no-op if absent."""

        try:
            await asyncio.to_thread(
                self._store.remove_turn, player_name, conversation_id, run_id
            )
        except Exception:  # noqa: BLE001 - rollback is best effort
            logger.warning(
                "conversation_turn_rollback_failed",
                player_name=player_name,
                conversation_id=conversation_id,
                run_id=run_id,
            )

    # -- 会话 -------------------------------------------------------------
    async def ensure_session(self, connection_id: UUID, player_name: str) -> str:
        """Return the connection's active conversation, creating it if needed."""

        player = (player_name or "").strip()
        if not player:
            raise ValueError("player_name is required")
        player_key: PlayerKey = (connection_id, player)
        async with self._session_lock_for(player_key):
            existing = self._active.get(player_key)
            if existing:
                if await asyncio.to_thread(self._store.conversation_exists, player, existing):
                    return existing
                info = await asyncio.to_thread(
                    self._store.create_conversation, player, existing
                )
            else:
                info = await asyncio.to_thread(
                    self._store.create_conversation, player
                )
            conversation = str(info["conversation_id"])
            self._active[player_key] = conversation
            return conversation

    async def resolve_numeric(
        self, player_name: str, numeric_id: int | str
    ) -> str | None:
        player = (player_name or "").strip()
        try:
            number = int(numeric_id)
        except (TypeError, ValueError):
            return None
        if number <= 0:
            return None
        return await asyncio.to_thread(
            self._store.resolve_numeric, player, number
        )

    async def session(
        self,
        *,
        connection_id: UUID,
        player_name: str,
        action: str,
        conversation_id: str | None = None,
        session_id: str | None = None,
    ) -> SessionResult:
        del session_id  # 仅保留旧调用签名；保存/恢复会话已移除
        action = (action or "").strip().lower()
        player = (player_name or "").strip()
        if not player:
            return self._session_error(action, "INVALID_PLAYER", "player_name is required")
        if self._shutdown:
            return self._session_error(
                action, "SHUTTING_DOWN", "application is shutting down"
            )
        if action not in _SESSION_ACTIONS:
            return self._session_error(
                action,
                "INVALID_ACTION",
                f"unsupported session action: {action or '<empty>'}",
            )

        player_key: PlayerKey = (connection_id, player)
        try:
            if action == "list":
                active = self.active_conversation(connection_id, player)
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

            if action in {"new", "clear"}:
                # 切换前先在原会话收尾。
                await self.cancel_player(connection_id, player)
                async with self._session_lock_for(player_key):
                    info = await asyncio.to_thread(
                        self._store.create_conversation, player
                    )
                    conversation = str(info["conversation_id"])
                    self._active[player_key] = conversation
                return SessionResult(
                    ok=True,
                    action=action,
                    data={
                        "conversation_id": conversation,
                        "numeric_id": info.get("numeric_id"),
                        "title": info.get("title") or "",
                    },
                )

            if action == "resume":
                token = (conversation_id or "").strip()
                if not token:
                    return self._session_error(
                        action,
                        "MISSING_CONVERSATION_ID",
                        "conversation_id is required",
                    )
                resolved = await self._resolve_conversation(player, token)
                if resolved is None:
                    return self._session_error(
                        action,
                        "NOT_FOUND",
                        "对话不存在，请用 #list 查看",
                    )
                await self.cancel_player(connection_id, player)
                self._active[player_key] = resolved
                # 恢复到原对话后才补查断线期间保留的待送达故障。
                self._schedule_fault_check(connection_id, player, recover=True)
                meta = await asyncio.to_thread(
                    self._store.get_meta, player, resolved
                )
                data: dict[str, object] = {"conversation_id": resolved}
                if meta is not None:
                    data["numeric_id"] = meta.get("numeric_id")
                    data["title"] = meta.get("title") or ""
                return SessionResult(ok=True, action=action, data=data)

            if action == "history":
                requested = (conversation_id or "").strip()
                conversation = requested or self.active_conversation(connection_id, player) or ""
                if not conversation:
                    return SessionResult(
                        ok=True,
                        action=action,
                        data={
                            "conversation_id": "",
                            "numeric_id": None,
                            "title": "",
                            "messages": [],
                        },
                    )
                if not await asyncio.to_thread(
                    self._store.conversation_exists, player, conversation
                ):
                    return self._session_error(
                        action,
                        "NOT_FOUND",
                        "对话不存在，请用 #list 查看",
                    )
                meta = await asyncio.to_thread(
                    self._store.get_meta, player, conversation
                )
                turns = await asyncio.to_thread(
                    self._store.recent_turns,
                    player,
                    conversation,
                    _HISTORY_TURNS_FOR_DDUI,
                )
                messages: list[dict[str, object]] = []
                for turn in turns:
                    user = str(turn.get("user") or "")
                    assistant = str(turn.get("assistant") or "")
                    timestamp = turn.get("timestamp")
                    if user:
                        messages.append(
                            {"role": "user", "content": user, "created_at": timestamp}
                        )
                    if assistant:
                        messages.append(
                            {
                                "role": "assistant",
                                "content": assistant,
                                "created_at": timestamp,
                            }
                        )
                return SessionResult(
                    ok=True,
                    action=action,
                    data={
                        "conversation_id": conversation,
                        "numeric_id": None if meta is None else meta.get("numeric_id"),
                        "title": "" if meta is None else meta.get("title") or "",
                        "messages": messages,
                    },
                )
        except Exception as exc:  # noqa: BLE001 - 不泄露文件路径或正文
            return self._session_error(action, "SESSION_ERROR", sanitize_error(exc))

        return self._session_error(
            action, "INVALID_ACTION", f"unsupported session action: {action or '<empty>'}"
        )

    # -- 取消 -------------------------------------------------------------
    async def cancel_connection(self, connection_id: UUID) -> None:
        self._remember_cancelled_connection(connection_id)
        world_id = self._world_ids.pop(connection_id, None)
        self._dynamic_code.disconnect(connection_id)
        player_keys = self._player_keys_for_connection(connection_id)
        for key in player_keys:
            self._generations[key] += 1

        tasks: list[asyncio.Task[Any]] = list(self._connection_tasks.get(connection_id, ()))
        if lookup := self._world_lookups.get(connection_id):
            tasks.append(lookup)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        for key in player_keys:
            self._purge_player(key)
        if self._workspaces and world_id and world_id not in self._world_ids.values():
            self._workspaces.discard(world_id)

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

    def request_stop(self, connection_id: UUID, player_name: str) -> bool:
        """取消该玩家在本连接上排队/运行中的轮次，立即返回是否确有轮次。

        与 ``cancel_player`` 的区别：

        * 不递增 generation，被取消的轮次仍会向自己的 sink 发
          ``RunFailed(CANCELLED)``，文本流能正常收尾，玩家也能看到提示；
        * 不清理 active 会话与锁——``stop`` 不是会话切换，当前对话必须保留；
        * 不等待任务结束（钩子内禁止等待 Agent 任务），收尾交给后台任务。

        只影响 ``(connection_id, player_name)``：同连接其他玩家与其他连接都不受影响。
        """

        player = (player_name or "").strip()
        if not player:
            return False
        player_key: PlayerKey = (connection_id, player)
        tasks = [
            task
            for task in self._tasks.get(player_key, ())
            if not task.done() and task in self._stoppable_tasks
        ]
        # 主动诊断不是玩家发起的轮次：``#stop`` 取消它，并丢弃合并标记，
        # 避免停止之后又被同一批故障重新唤醒。
        fault_task = self._fault_tasks.get(player_key)
        self._fault_deferred.pop(player_key, False)
        stopped_fault = fault_task is not None and fault_task.cancel()
        if not tasks:
            return stopped_fault
        # cancel() 到下一次让出事件循环才生效；同步关掉入口并释放未送达补充的名额。
        steer_inbox = self._steer_inboxes.get(player_key)
        if steer_inbox is not None:
            steer_inbox.accepting = False
            steer_inbox.drain()
        for task in tasks:
            self._stoppable_tasks.discard(task)
            task.cancel()
        waiter = asyncio.get_running_loop().create_task(
            self._await_stopped(player_key, tasks)
        )
        # 事件循环只持有弱引用，必须自己留住这个后台任务。
        self._stop_waiters.add(waiter)
        waiter.add_done_callback(self._stop_waiters.discard)
        return True

    async def _await_stopped(
        self, player_key: PlayerKey, tasks: list[asyncio.Task[None]]
    ) -> None:
        """后台等待 ``request_stop`` 取消的任务收尾；不改变任何终态。"""

        await asyncio.gather(*tasks, return_exceptions=True)
        # 还没开始执行就被取消的任务不会跑到 ``finally``，排队计数按存活任务
        # 重算，否则该玩家之后会一直被判定为 BUSY。
        alive = [
            task for task in self._tasks.get(player_key, ()) if not task.done()
        ]
        self._pending[player_key] = len(alive)

    # -- 查询 -------------------------------------------------------------
    def active_conversation(
        self, connection_id: UUID, player_name: str
    ) -> str | None:
        return self._active.get((connection_id, player_name))

    # -- 脚本故障主动诊断 -------------------------------------------------
    def bind_fault_support(
        self,
        *,
        access: Callable[[UUID, str, str], bool],
        sink: Callable[[UUID, str, str], EventSink],
        provider: Callable[[UUID, str], str | None] | None = None,
    ) -> None:
        """Gateway 复核连接、认证、管理员与原会话，故障诊断始终私聊交付。"""

        self._fault_access = access
        self._fault_sink = sink
        self._fault_provider_for = provider

    def notify_script_fault(self, connection_id: UUID, player_name: str) -> None:
        """网关确认新故障后的轻量信号；不等待模型，也不阻塞钩子。

        实时通知、回执前缓冲的确认和重连补查都走这一个入口；它只判断是否值得
        唤醒，归属复核留给诊断任务自己。
        """

        self._schedule_fault_check(connection_id, player_name)

    def world_id_nowait(self, connection_id: UUID) -> str | None:
        """连接就绪时预取；网关只读已确认的身份，不在消息钩子里等待桥回包。"""
        world_id = self._world_ids.get(connection_id)
        if self._shutdown or connection_id in self._cancelled_connections:
            return None
        if world_id:
            return world_id
        if connection_id not in self._world_lookups:
            task = asyncio.create_task(self._fetch_world(connection_id))
            self._world_lookups[connection_id] = task
            task.add_done_callback(lambda _: self._world_lookups.pop(connection_id, None))
        return None

    async def _resolve_world(self, connection_id: UUID) -> str | None:
        world_id = self.world_id_nowait(connection_id)
        lookup = self._world_lookups.get(connection_id)
        if not world_id and lookup is not None:
            # 多名玩家共享查询，停止一人的轮次不取消其他人的查询。
            return await asyncio.shield(lookup)
        return world_id

    async def _fetch_world(self, connection_id: UUID) -> str | None:
        resolve = getattr(self._snapshots, "world_identity", None)
        if resolve is None:
            return None
        try:
            world_id: str | None = await resolve(connection_id)
        except Exception as exc:
            logger.warning("script_world_identity_unavailable", error_type=type(exc).__name__)
            return None
        if (self._shutdown or connection_id in self._cancelled_connections
                or self._world_lookups.get(connection_id) is not asyncio.current_task()):
            return None
        if world_id:
            self._world_ids[connection_id] = world_id
        return world_id

    def _fault_reserve(self, script_allowed: bool) -> int:
        """故障诊断占用的结构性预留；与主动开关独立，未启用动态 JS 或无脚本权限时为 0。"""

        config = self._settings.agent.dynamic_js
        if not script_allowed or not config.enabled:
            return 0
        return config.fault_feedback.reserve_tokens

    def _schedule_fault_check(self, connection_id: UUID, player_name: str, *, recover: bool = False) -> None:
        if self._shutdown or connection_id in self._cancelled_connections:
            return
        player = (player_name or "").strip()
        if not player:
            return
        player_key: PlayerKey = (connection_id, player)
        if not self._settings.agent.dynamic_js.fault_feedback.enabled:
            return
        if player_key in self._fault_tasks or self._pending.get(player_key, 0):
            # 同一玩家同时至多一项；运行期间到达的故障由它在收尾后再核对一次。
            self._fault_deferred[player_key] = recover or self._fault_deferred.get(player_key, False)
            return
        conversation = self._active.get(player_key)
        if not conversation:
            # 没有活跃会话（例如刚重连）时不主动选旧对话：等 resume 后再检查。
            return
        if not recover and not self._dynamic_code.fault_diagnosis_due(connection_id, player, conversation):
            return
        task = asyncio.get_running_loop().create_task(
            self.check_script_faults(connection_id, player, recover=recover),
            name=f"script-fault:{connection_id}:{player}",
        )
        self._fault_tasks[player_key] = task
        self._stoppable_tasks.add(task)
        self._connection_tasks[connection_id].add(task)
        task.add_done_callback(
            lambda finished: self._forget_fault_task(player_key, connection_id, finished)
        )

    def _forget_fault_task(
        self, player_key: PlayerKey, connection_id: UUID, task: asyncio.Task[None]
    ) -> None:
        current = self._fault_tasks.get(player_key) is task
        if current:
            self._fault_tasks.pop(player_key, None)
        self._stoppable_tasks.discard(task)
        bucket = self._connection_tasks.get(connection_id)
        if bucket is not None:
            bucket.discard(task)
            if not bucket:
                self._connection_tasks.pop(connection_id, None)
        if not task.cancelled() and (exc := task.exception()) is not None:
            logger.warning(
                "script_fault_check_failed",
                connection_id=str(connection_id),
                player_name=player_key[1],
                error_type=type(exc).__name__,
            )
        if current and player_key in self._fault_deferred and not self._pending.get(player_key, 0):
            recover = self._fault_deferred.pop(player_key)
            # 诊断期间又有故障到达：再核对一次；诊断额度已用尽时不会重复调用。
            self._schedule_fault_check(connection_id, player_key[1], recover=recover)

    async def check_script_faults(
        self, connection_id: UUID, player_name: str, *, conversation_id: str = "", recover: bool = False
    ) -> None:
        """玩家输入优先：队列空且冷却结束后，为待处理故障发一次受限诊断。"""

        player_key: PlayerKey = (connection_id, (player_name or "").strip())
        config = self._settings.agent.dynamic_js
        feedback = config.fault_feedback
        if not config.enabled or not feedback.enabled:
            return
        if conversation_id and self._active.get(player_key) != conversation_id:
            # 恢复到原对话后显式补查：只在该会话确实是当前活动会话时进行。
            return
        conversation = self._active.get(player_key)
        if not conversation:
            return
        if recover:
            world_id = await self._resolve_world(connection_id)
            if not world_id or not self._trusted(player_key, conversation):
                return
            await self._dynamic_code.reconcile_faults(connection_id, world_id, player_name, conversation)
        if not self._trusted(player_key, conversation):
            return
        if self._pending.get(player_key, 0) > 0:
            self._fault_deferred.setdefault(player_key, False)
            # 玩家还有排队/运行中的轮次：自然请求会消费故障，不另起诊断。
            return
        if not self._dynamic_code.fault_diagnosis_due(connection_id, player_name, conversation):
            return
        cooldown_until = self._fault_cooldown.get(player_key, 0.0)
        now = time.monotonic()
        if now < cooldown_until:
            # 冷却期合并：到期后再确认是否仍有待处理项。
            await asyncio.sleep(min(cooldown_until - now, feedback.cooldown_seconds))
            if not self._trusted(player_key, conversation):
                return
            if self._pending.get(player_key, 0) > 0:
                # 冷却期间玩家先说话了：由那一轮收尾后再核对，别让故障悬空。
                self._fault_deferred.setdefault(player_key, False)
                return
        await self._run_fault_diagnosis(connection_id, player_name, conversation)

    def _trusted(self, player_key: PlayerKey, conversation: str) -> bool:
        """诊断前复核：连接仍开放、会话未切换、权限仍有效。"""

        connection_id, player_name = player_key
        if self._shutdown or connection_id in self._cancelled_connections:
            return False
        if self._active.get(player_key) != conversation:
            return False
        world_id = self._world_ids.get(connection_id)
        if not world_id or not self._permissions.allows(player_name, world_id, "mcai.script"):
            return False
        access = self._fault_access
        if access is None or self._fault_sink is None:
            return False
        try:
            return bool(access(connection_id, player_name, conversation))
        except Exception as exc:  # noqa: BLE001 - 复核失败按不可信处理
            logger.warning(
                "script_fault_access_failed",
                connection_id=str(connection_id),
                error_type=type(exc).__name__,
            )
            return False

    async def _run_fault_diagnosis(
        self, connection_id: UUID, player_name: str, conversation: str
    ) -> None:
        """一次有界诊断：无工具、无历史写入、每个原发布请求最多一次。

        诊断任务不计入 ``_pending``：它让位给玩家输入，不自成队列负担。
        """

        player_key: PlayerKey = (connection_id, player_name)
        generation = self._generations[player_key]
        world_id = self._world_ids.get(connection_id)
        budget = self._settings.agent.dynamic_js.fault_feedback.reserve_tokens
        async with self._lock_for(player_key):
            # 等锁期间玩家可能已经提交新一轮：自然请求优先，本次直接让位。
            if (
                self._is_stale(player_key, generation)
                or self._pending.get(player_key, 0) > 0
                or not self._trusted(player_key, conversation)
            ):
                return
            if not world_id or world_id != self._world_ids.get(connection_id):
                return
            initial = self._permissions.capabilities(player_name, world_id)
            response_id = uuid4().hex
            inbox = await self._dynamic_code.start_fault_diagnosis(
                connection_id, world_id, player_name, conversation, response_id, budget
            )
            if inbox is None:
                # 额度已用尽，或本轮补查后其实没有故障；不记冷却。
                return
            self._fault_cooldown[player_key] = (
                time.monotonic()
                + self._settings.agent.dynamic_js.fault_feedback.cooldown_seconds
            )
            inbox.require(lambda: not self._is_stale(player_key, generation)
                          and self._trusted(player_key, conversation)
                          and self._world_ids.get(connection_id) == world_id)
            selected = (
                self._fault_provider_for(connection_id, player_name)
                if self._fault_provider_for is not None
                else None
            )
            provider_name = selected or self._fault_provider

            def diagnosis_allowed() -> bool:
                return inbox.still_owned() and (
                    provider_name == self._settings.default_provider or (
                        "mcai.model" in initial and self._permissions.allows(player_name, world_id, "mcai.model")
                    )
                )

            if not diagnosis_allowed():
                inbox.release("ownership_changed")
                return
            provider_config = self._settings.provider(provider_name)
            if inbox.more_diagnoses():
                self._fault_deferred.setdefault(player_key, False)
            content = inbox.select(available=token_budget(
                context_window=provider_config.context_window,
                output_reserve=self._settings.agent.output_reserve_for(provider_config.context_window),
                instructions=self._diagnosis_instructions,
            ) - 4)
            if not content:
                # 没有可容纳的故障：不发空请求，额度已在账本里用掉。
                inbox.release("budget")
                record_step_event(
                    response_id, "step.script_followup",
                    {"status": "skipped", "reason": "budget"},
                )
                return
            record_request_start(
                request_id=response_id,
                player=player_name,
                conversation=conversation,
                provider=provider_name,
                model=provider_config.model,
                prompt="[script_fault]",
            )
            feedback_ids = [
                str(getattr(f, "payload", {}).get("feedback_id", ""))
                for f in inbox.selected
            ]
            record_step_event(
                response_id,
                "step.script_followup",
                {
                    "status": "started",
                    "feedback_ids": feedback_ids,
                    "chars": len(content),
                    "tokens": render_fault_tokens(content),
                },
            )
            sink = self._fault_sink
            assert sink is not None  # ``_trusted`` 已确认存在
            outcome: RunOutcome | None = None
            try:
                deps = AgentDeps(
                    connection_id=connection_id,
                    player_name=player_name,
                    request_id=response_id,
                    snapshots=self._snapshots,
                    world=self._world,
                    wiki=self._wiki,
                    dynamic_js=self._dynamic_code,
                    command_denylist=tuple(self._settings.agent.command_denylist),
                    capabilities=lambda: initial & self._permissions.capabilities(player_name, world_id),
                    enabled_tools=frozenset(),
                )
                outcome = await run_agent(
                    self._diagnosis_agent,
                    instructions=self._diagnosis_instructions,
                    model=self._model_for(provider_config, provider_name),
                    model_settings=self._model_settings(provider_name),
                    prompt=None,
                    history=[ModelRequest(parts=[script_fault_part(content)])],
                    deps=deps,
                    settings=self._settings,
                    sink=None,
                    player_name=player_name,
                    conversation_id=conversation,
                    response_id=response_id,
                    provider_name=provider_name,
                    request_limit=1,
                    model_allowed=diagnosis_allowed,
                )
            except asyncio.CancelledError:
                inbox.release("cancelled")
                record_request_finished(
                    request_id=response_id, success=False, code="CANCELLED",
                    message="已停止。",
                )
                record_step_event(
                    response_id, "step.script_followup", {"status": "cancelled"}
                )
                raise
            except Exception as exc:  # noqa: BLE001 - 诊断失败不改原会话
                inbox.release("error")
                record_request_finished(
                    request_id=response_id, success=False, code="LLM_ERROR",
                    message="脚本故障诊断失败",
                )
                record_step_event(
                    response_id, "step.script_followup",
                    {"status": "failed", "reason": type(exc).__name__},
                )
                return
            if outcome.success:
                may_send = diagnosis_allowed() and bool(outcome.text)
                if may_send:
                    inbox.delivered(content)
                else:
                    inbox.release("ownership_changed")
                record_request_finished(request_id=response_id, success=True, usage=outcome.usage)
                fields = {"feedback_ids": feedback_ids, "origin_request_id": inbox.origin_request}
                record_step_event(response_id, "step.script_followup", {"status": "model_consumed" if may_send else "ownership_changed", **fields})
                status = "notification_skipped"
                try:
                    if may_send:
                        private = sink(connection_id, player_name, conversation)
                        await private(RunCompleted(player_name, conversation, response_id, outcome.text, outcome.usage))
                        status = "notification_submitted"
                except asyncio.CancelledError:
                    status = "notification_interrupted"
                    raise
                except Exception:
                    status = "notification_failed"
                finally:
                    record_step_event(response_id, "step.script_followup", {"status": status, **fields})
                return
            inbox.release(outcome.error_code or "LLM_ERROR")
            record_request_finished(
                request_id=response_id,
                success=False,
                code=outcome.error_code,
            )
            record_step_event(
                response_id, "step.script_followup",
                {
                    "status": "failed",
                    "code": outcome.error_code,
                    "feedback_ids": feedback_ids,
                },
            )

    # -- 内部 -------------------------------------------------------------
    def _lock_for(self, player_key: PlayerKey) -> asyncio.Lock:
        lock = self._locks.get(player_key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[player_key] = lock
        return lock

    def _session_lock_for(self, player_key: PlayerKey) -> asyncio.Lock:
        lock = self._session_locks.get(player_key)
        if lock is None:
            lock = asyncio.Lock()
            self._session_locks[player_key] = lock
        return lock

    @staticmethod
    def _new_conversation_id() -> str:
        return f"c-{uuid4().hex[:8]}"

    async def _resolve_conversation(
        self, player_name: str, token: str
    ) -> str | None:
        if await asyncio.to_thread(
            self._store.conversation_exists, player_name, token
        ):
            return token
        return await self.resolve_numeric(player_name, token)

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

    async def _emit(self, sink: EventSink, event: Any) -> None:
        try:
            await sink(event)
        except Exception:  # noqa: BLE001 - 呈现失败不改变运行终态
            return

    def _player_keys_for_connection(self, connection_id: UUID) -> list[PlayerKey]:
        keys: set[PlayerKey] = set()
        for mapping in (
            self._active,
            self._generations,
            self._pending,
            self._tasks,
            self._locks,
            self._admission,
            self._session_locks,
            self._last_outcome,
            self._steer_inboxes,
        ):
            for key in mapping:
                if key[0] == connection_id:
                    keys.add(key)
        return list(keys)

    def _purge_player(self, player_key: PlayerKey) -> None:
        self._active.pop(player_key, None)
        self._locks.pop(player_key, None)
        self._admission.pop(player_key, None)
        self._session_locks.pop(player_key, None)
        self._generations.pop(player_key, None)
        self._pending.pop(player_key, None)
        for task in self._tasks.pop(player_key, ()):
            self._stoppable_tasks.discard(task)
        # 运行时随连接/会话重置：上一轮错误提醒不跨重连保留（见 .trellis/spec/backend/context.md）。
        self._last_outcome.pop(player_key, None)
        self._steer_inboxes.pop(player_key, None)
        self._active_responses.pop(player_key, None)
        self._fault_cooldown.pop(player_key, None)
        self._fault_deferred.pop(player_key, False)
        fault_task = self._fault_tasks.pop(player_key, None)
        if fault_task is not None:
            self._stoppable_tasks.discard(fault_task)
            fault_task.cancel()

    def _forget_task(
        self,
        player_key: PlayerKey,
        connection_id: UUID,
        task: asyncio.Task[None],
        response_id: str,
    ) -> None:
        self._stoppable_tasks.discard(task)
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
        # 任务结束时还没有任何终态，审计会永远停在 running。两种情况都会走到这里：
        # 排队中（一次事件循环都没跑）就被取消——协程体一行都不会执行；以及取消
        # 处理里又被取消（第二次 ``cancel()`` 打在 ``except`` 的 await 上），终态
        # 没来得及写。所有取消路径（stop / cancel_player / cancel_connection /
        # shutdown）都经过这里，所以终态统一在这里补。
        if response_id not in self._finished_runs:
            record_request_finished(
                request_id=response_id,
                success=False,
                code="CANCELLED",
                message="已停止。",
            )
        self._finished_runs.discard(response_id)

    @staticmethod
    def _session_error(action: str, code: str, message: str) -> SessionResult:
        return SessionResult(
            ok=False, action=action, error_code=code, error_message=message
        )


__all__ = ["AgentApplication", "ModelFactory"]
