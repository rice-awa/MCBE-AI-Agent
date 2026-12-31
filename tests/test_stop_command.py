"""游戏内 ``stop`` 命令的离线测试（FunctionModel，不联网）。

覆盖三块：

* 入口：仅整词 ``#stop`` 可以停止，普通聊天和参数错误不影响正在运行的请求；
* 命令处理器：未认证被拒、没有运行中轮次给 info、有运行中轮次给成功提示，
  且只作用于发起者自己；
* 真实 ``AgentApplication``：取消后审计落 ``error_code=CANCELLED``、保留已流出的
  部分文本、保留中断轨迹、保留 active 会话与排队名额，其他玩家不受影响。
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from mcbe_ws_sdk import ConnectionState
from mcbe_ws_sdk.protocol.minecraft import PlayerMessageEvent
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, FunctionModel

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import observability
from config.settings import Settings
from services.agent.application import AgentApplication
from services.agent.contracts import PlayerSnapshotOutcome, SnapshotStatus
from services.agent.events import RunCompleted, RunFailed, TextDelta
from services.agent.history import ConversationStore
from services.gateway.command_handlers import HostCommandHandlers
from services.gateway.events import EventBusRegistry
from services.gateway.hook import HostConnectionHook
from services.gateway.session_store import HostSessionStore
from services.gateway.settings_map import build_gateway_settings
from tools.audit.store import AuditStore

# ---------------------------------------------------------------------------
# 测试替身
# ---------------------------------------------------------------------------


class FakeSnapshotGateway:
    async def fetch_player_snapshot(
        self, connection_id: UUID, player_name: str
    ) -> PlayerSnapshotOutcome:
        return PlayerSnapshotOutcome(
            status=SnapshotStatus.OK,
            target=player_name,
            data={"position": "1, 64, 2"},
            message="",
        )


class Collector:
    """记录一次运行收到的全部事件。"""

    def __init__(self) -> None:
        self.events: list[Any] = []
        self.terminal_count = 0
        self.condition = asyncio.Condition()

    async def __call__(self, event: Any) -> None:
        async with self.condition:
            self.events.append(event)
            if isinstance(event, (RunCompleted, RunFailed)):
                self.terminal_count += 1
            self.condition.notify_all()

    async def wait_terminal(self, count: int, timeout: float = 5.0) -> None:
        async def _wait() -> None:
            async with self.condition:
                await self.condition.wait_for(
                    lambda: self.terminal_count >= count
                )

        await asyncio.wait_for(_wait(), timeout)

    def terminals(self) -> list[Any]:
        return [
            event
            for event in self.events
            if isinstance(event, (RunCompleted, RunFailed))
        ]


class FakeJWT:
    """按玩家保存令牌的最小 JWT 替身。"""

    def __init__(self) -> None:
        self.tokens: dict[str, str] = {}

    def verify_password(self, provided: str) -> bool:
        return provided == "secret"

    def issue(self, player_name: str) -> str:
        token = f"token-{player_name}"
        self.tokens[player_name] = token
        return token

    def verify(self, player_name: str, token: str) -> bool:
        return self.tokens.get(player_name) == token

    def remember(self, player_name: str, token: str) -> bool:
        self.tokens[player_name] = token
        return True

    def restore(self, player_name: str) -> str | None:
        return self.tokens.get(player_name)

    def refresh(self, player_name: str) -> str | None:
        return self.tokens.get(player_name)


class FakeStopApp:
    """只实现 ``request_stop`` 的 Agent 应用替身。"""

    def __init__(self, running: set[str] | None = None) -> None:
        self.running = set(running or ())
        self.stop_calls: list[tuple[UUID, str]] = []

    def request_stop(self, connection_id: UUID, player_name: str) -> bool:
        self.stop_calls.append((connection_id, player_name))
        if player_name in self.running:
            self.running.discard(player_name)
            return True
        return False


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _model_factory(stream_function: Any) -> Callable[[Any], FunctionModel]:
    def factory(config: Any) -> FunctionModel:
        return FunctionModel(
            stream_function=stream_function, model_name=config.model
        )

    return factory


def _settings(tmp_path: Path, **agent_overrides: Any) -> Settings:
    data: dict[str, Any] = {
        "providers": {
            "default": "main",
            "main": {
                "protocol": "openai-chat-completions",
                "model": "test-model",
            },
        },
        "storage": {"conversations_dir": str(tmp_path / "conversations")},
    }
    if agent_overrides:
        data["agent"] = agent_overrides
    return Settings.model_validate(data)


def _state(cid: UUID, sent: list[str]) -> ConnectionState:
    async def send(payload: str) -> None:
        sent.append(payload)

    return ConnectionState(id=cid, send_payload=send, send_bulk=send)


def _command_lines(sent: list[str]) -> list[str]:
    lines: list[str] = []
    for payload in sent:
        try:
            lines.append(str(json.loads(payload)["body"]["commandLine"]))
        except (KeyError, TypeError, ValueError):
            continue
    return lines


async def _dispatch(
    message: str,
    *,
    app: FakeStopApp | AgentApplication,
    cid: UUID | None = None,
    settings: Settings,
    sender: str = "Alice",
    jwt: FakeJWT | None = None,
) -> tuple[list[str], UUID]:
    """像 SDK 那样把一条消息送进连接钩子。"""

    sessions = HostSessionStore(dev_mode=settings.dev_mode)
    buses = EventBusRegistry()
    cid = cid or uuid4()
    sessions.create(cid)
    sent: list[str] = []
    state = _state(cid, sent)
    handlers = HostCommandHandlers(
        settings=settings,
        jwt_handler=jwt or FakeJWT(),  # type: ignore[arg-type]
        sessions=sessions,
        buses=buses,
        agent_app=app,
        flow=build_gateway_settings(settings).flow,
    )
    hook = HostConnectionHook(
        settings=settings,
        sessions=sessions,
        buses=buses,
        handlers=handlers,
        agent_app=app,
        snapshots=None,  # type: ignore[arg-type]
        flow=build_gateway_settings(settings).flow,
    )
    registry = handlers.commands.registry
    event = PlayerMessageEvent(sender=sender, message=message)
    await hook.on_player_message(state, event, registry.resolve_parsed(message))
    return sent, cid


async def _wait_until(predicate: Any, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition was not met in time")
        await asyncio.sleep(0.01)


async def _never_called(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
    """本测试不真正跑模型；模型工厂只是构造参数。"""
    yield ""

# ---------------------------------------------------------------------------
# 命令处理器
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stop_requires_authentication() -> None:
    app = FakeStopApp(running={"Alice"})
    sent, _ = await _dispatch(
        "#stop", app=app, settings=Settings(), jwt=FakeJWT()
    )

    assert any("请先登录" in line for line in _command_lines(sent))
    assert app.stop_calls == []


@pytest.mark.asyncio
async def test_stop_without_running_turn_replies_info() -> None:
    jwt = FakeJWT()
    jwt.tokens["Alice"] = "token-Alice"
    app = FakeStopApp()
    sent, cid = await _dispatch(
        "#stop", app=app, settings=Settings(), jwt=jwt
    )

    lines = _command_lines(sent)
    assert any("当前没有正在运行的请求" in line for line in lines)
    assert not any("已停止。" in line for line in lines)
    assert app.stop_calls == [(cid, "Alice")]


@pytest.mark.asyncio
async def test_stop_cancels_running_turn_with_success_reply() -> None:
    jwt = FakeJWT()
    jwt.tokens["Alice"] = "token-Alice"
    app = FakeStopApp(running={"Alice"})
    sent, cid = await _dispatch(
        "#stop", app=app, settings=Settings(), jwt=jwt
    )

    lines = _command_lines(sent)
    assert any("已停止。" in line for line in lines)
    assert app.stop_calls == [(cid, "Alice")]

    # 重复调用幂等：第二次没有运行中的轮次，只给 info。
    sent_again, _ = await _dispatch(
        "#stop", app=app, settings=Settings(), jwt=jwt
    )
    assert any("当前没有正在运行的请求" in line for line in _command_lines(sent_again))


@pytest.mark.asyncio
async def test_stop_only_touches_the_requesting_player() -> None:
    jwt = FakeJWT()
    jwt.tokens["Alice"] = "token-Alice"
    jwt.tokens["Bob"] = "token-Bob"
    app = FakeStopApp(running={"Alice"})

    sent_bob, cid = await _dispatch(
        "#stop", app=app, settings=Settings(), sender="Bob", jwt=jwt
    )
    assert any("当前没有正在运行的请求" in line for line in _command_lines(sent_bob))
    assert app.stop_calls == [(cid, "Bob")]

    sent_alice, _ = await _dispatch(
        "#stop", app=app, settings=Settings(), sender="Alice", jwt=jwt, cid=cid
    )
    assert any("已停止。" in line for line in _command_lines(sent_alice))
    assert app.stop_calls[-1] == (cid, "Alice")


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["stop", "stop it", "停止", "#停止", "#stopwatch"])
async def test_plain_stop_chat_is_not_a_command(message: str) -> None:
    jwt = FakeJWT()
    jwt.tokens["Alice"] = "token-Alice"
    app = FakeStopApp(running={"Alice"})
    sent, _ = await _dispatch(
        message, app=app, settings=Settings(), jwt=jwt
    )

    assert app.stop_calls == []
    assert _command_lines(sent) == []


@pytest.mark.asyncio
async def test_stop_rejects_arguments_without_cancelling() -> None:
    app = FakeStopApp(running={"Alice"})
    sent, _ = await _dispatch("#stop Bob", app=app, settings=Settings(dev_mode=True))
    assert app.stop_calls == []
    assert any("#stop" in line for line in _command_lines(sent))


# ---------------------------------------------------------------------------
# 真实 AgentApplication：取消语义与审计
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stop_cancels_running_turn_and_audits_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        started.set()
        await asyncio.sleep(30)
        yield "never"

    settings = _settings(tmp_path)
    app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    finished: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "services.agent.application.record_request_finished",
        lambda **kwargs: finished.append(kwargs),
    )

    cid = uuid4()
    collector = Collector()
    submitted = app.submit(
        connection_id=cid,
        player_name="Alice",
        conversation_id=None,
        text="长任务",
        sink=collector,
    )
    assert submitted.response_id
    await asyncio.wait_for(started.wait(), 5)

    # 取消是同步触发的：返回时任务还没开始收尾，没有等待 Agent 任务结束。
    assert app.request_stop(cid, "Alice") is True
    assert collector.terminals() == []

    await collector.wait_terminal(1)
    terminal = collector.terminals()[0]
    assert isinstance(terminal, RunFailed)
    assert terminal.code == "CANCELLED" and terminal.message == "已停止。"

    assert finished, "取消必须留下审计终态"
    assert finished[-1]["success"] is False
    assert finished[-1]["code"] == "CANCELLED"

    # 取消的轮次保留中断轨迹。
    store = ConversationStore(settings.storage.conversations_dir)
    assert [entry["message_count"] for entry in store.list("Alice")] == [1]

    # 幂等：没有运行中的轮次时返回 False。
    assert app.request_stop(cid, "Alice") is False
    await app.shutdown()


@pytest.mark.asyncio
async def test_stop_keeps_streamed_partial_text_in_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        yield "已经流出的部分"
        await asyncio.sleep(30)
        yield "never"

    settings = _settings(tmp_path)
    app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    finished: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "services.agent.application.record_request_finished",
        lambda **kwargs: finished.append(kwargs),
    )

    cid = uuid4()
    collector = Collector()
    app.submit(
        connection_id=cid,
        player_name="Alice",
        conversation_id=None,
        text="长任务",
        sink=collector,
    )
    await _wait_until(
        lambda: any(isinstance(event, TextDelta) for event in collector.events)
    )

    assert app.request_stop(cid, "Alice") is True
    await collector.wait_terminal(1)

    assert finished[-1]["code"] == "CANCELLED"
    assert "已经流出的部分" in finished[-1]["text"]
    await app.shutdown()


@pytest.mark.asyncio
async def test_stop_writes_cancelled_into_the_audit_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        yield "部分输出"
        await asyncio.sleep(30)
        yield "never"

    settings = _settings(tmp_path)
    app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    audit = AuditStore(tmp_path / "audit.db")
    monkeypatch.setattr(observability, "_audit_store", audit)

    cid = uuid4()
    collector = Collector()
    submitted = app.submit(
        connection_id=cid,
        player_name="Alice",
        conversation_id=None,
        text="长任务",
        sink=collector,
    )
    assert submitted.response_id
    await _wait_until(
        lambda: any(isinstance(event, TextDelta) for event in collector.events)
    )

    assert app.request_stop(cid, "Alice") is True
    await collector.wait_terminal(1)

    row = audit.get_request(submitted.response_id)
    assert row is not None
    assert row["status"] == "error"
    assert row["error_code"] == "CANCELLED"
    assert row["error_message"] == "已停止。"
    assert "部分输出" in (row["output_text"] or "")

    audit.close()
    await app.shutdown()


@pytest.mark.asyncio
async def test_stop_only_cancels_the_requesting_player(tmp_path: Path) -> None:
    alice_started = asyncio.Event()
    calls = {"n": 0}

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        calls["n"] += 1
        if calls["n"] == 1:
            alice_started.set()
            await asyncio.sleep(30)
            yield "never"
        yield "快答案"

    settings = _settings(tmp_path)
    app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    cid = uuid4()
    alice = Collector()
    bob = Collector()
    app.submit(
        connection_id=cid,
        player_name="Alice",
        conversation_id=None,
        text="慢",
        sink=alice,
    )
    await asyncio.wait_for(alice_started.wait(), 5)
    app.submit(
        connection_id=cid,
        player_name="Bob",
        conversation_id=None,
        text="快",
        sink=bob,
    )
    await bob.wait_terminal(1)
    assert isinstance(bob.terminals()[0], RunCompleted)

    # Bob 已经答完，Alice 仍在运行：stop 只作用于发起者。
    assert app.request_stop(cid, "Bob") is False
    assert app.request_stop(cid, "Alice") is True
    await alice.wait_terminal(1)
    assert alice.terminals()[0].code == "CANCELLED"

    store = ConversationStore(settings.storage.conversations_dir)
    assert [entry["message_count"] for entry in store.list("Alice")] == [1]
    assert any(entry["message_count"] == 1 for entry in store.list("Bob"))
    await app.shutdown()


@pytest.mark.asyncio
async def test_stop_preserves_active_conversation_and_pending_slot(
    tmp_path: Path,
) -> None:
    entered = asyncio.Event()
    state = {"block": False}

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        if state["block"]:
            entered.set()
            await asyncio.sleep(30)
        yield "答案"

    settings = _settings(tmp_path)
    app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    cid = uuid4()

    first = Collector()
    app.submit(
        connection_id=cid,
        player_name="Alice",
        conversation_id=None,
        text="第一轮",
        sink=first,
    )
    await first.wait_terminal(1)
    conversation = app.active_conversation(cid, "Alice")
    assert conversation

    state["block"] = True
    second = Collector()
    app.submit(
        connection_id=cid,
        player_name="Alice",
        conversation_id=conversation,
        text="第二轮",
        sink=second,
    )
    await asyncio.wait_for(entered.wait(), 5)
    assert app.request_stop(cid, "Alice") is True
    await second.wait_terminal(1)

    # stop 不是会话切换：active 会话与已写入的第一轮都必须保留。
    assert app.active_conversation(cid, "Alice") == conversation

    state["block"] = False
    third = Collector()
    accepted = app.submit(
        connection_id=cid,
        player_name="Alice",
        conversation_id=conversation,
        text="第三轮",
        sink=third,
    )
    assert accepted.accepted is True
    await third.wait_terminal(1)

    store = ConversationStore(settings.storage.conversations_dir)
    entries = store.list("Alice")
    assert [entry["message_count"] for entry in entries] == [3]
    await app.shutdown()


@pytest.mark.asyncio
async def test_stop_audits_queued_turn_that_never_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        started.set()
        await asyncio.sleep(30)
        yield "never"

    # 这条测试覆盖排队（未开始）的独立轮次；steer 模式会把它注入当前 run。
    settings = _settings(tmp_path, mid_turn={"mode": "queue"})
    app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    audit = AuditStore(tmp_path / "audit.db")
    monkeypatch.setattr(observability, "_audit_store", audit)

    cid = uuid4()
    app.submit(
        connection_id=cid,
        player_name="Alice",
        conversation_id=None,
        text="运行中",
        sink=Collector(),
    )
    await asyncio.wait_for(started.wait(), 5)
    queued = app.submit(
        connection_id=cid,
        player_name="Alice",
        conversation_id=None,
        text="排队中",
        sink=Collector(),
    )
    assert queued.accepted and queued.response_id

    jwt = FakeJWT()
    jwt.tokens["Alice"] = "token-Alice"
    await _dispatch("#stop", app=app, cid=cid, settings=settings, jwt=jwt)
    await _wait_until(
        lambda: (audit.get_request(queued.response_id) or {}).get("status")
        != "running"
    )

    # 排队中的轮次从未进入 ``_run``：审计不能永远停在 running。
    row = audit.get_request(queued.response_id)
    assert row is not None
    assert row["status"] == "error"
    assert row["error_code"] == "CANCELLED"
    assert row["error_message"] == "已停止。"

    audit.close()
    await app.shutdown()


@pytest.mark.asyncio
async def test_stop_releases_pending_slot_for_unstarted_turn(
    tmp_path: Path,
) -> None:
    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        await asyncio.sleep(30)
        yield "never"

    settings = _settings(tmp_path)
    app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    cid = uuid4()
    app.submit(
        connection_id=cid,
        player_name="Alice",
        conversation_id=None,
        text="排队",
        sink=Collector(),
    )

    # 任务还没开始执行就被取消：它不会跑到 ``finally``，排队名额必须由
    # 后台收尾任务重算，否则该玩家之后会一直被判定为 BUSY。
    assert app.request_stop(cid, "Alice") is True
    await asyncio.sleep(0.05)
    assert app._pending[(cid, "Alice")] == 0

    again = app.submit(
        connection_id=cid,
        player_name="Alice",
        conversation_id=None,
        text="再来一次",
        sink=Collector(),
    )
    assert again.accepted is True
    await app.shutdown()


@pytest.mark.asyncio
async def test_stop_then_disconnect_never_reports_another_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        started.set()
        await asyncio.sleep(30)
        yield "never"

    settings = _settings(tmp_path)
    app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    finished: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "services.agent.application.record_request_finished",
        lambda **kwargs: finished.append(kwargs),
    )

    cid = uuid4()
    collector = Collector()
    app.submit(
        connection_id=cid,
        player_name="Alice",
        conversation_id=None,
        text="长任务",
        sink=collector,
    )
    await asyncio.wait_for(started.wait(), 5)

    assert app.request_stop(cid, "Alice") is True
    await collector.wait_terminal(1)
    # 先让取消收尾，再断线：断线不得把这次取消改写成别的错误。
    await asyncio.wait_for(app.cancel_connection(cid), 5)

    assert [record["code"] for record in finished] == ["CANCELLED"]
    assert all(record["success"] is False for record in finished)
    await app.shutdown()


@pytest.mark.asyncio
async def test_forget_task_records_terminal_when_run_never_recorded_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """取消处理里再被取消（终态没来得及写）时，done-callback 仍要补终态。"""

    settings = _settings(tmp_path)
    app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(_never_called)
    )
    finished: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "services.agent.application.record_request_finished",
        lambda **kwargs: finished.append(kwargs),
    )

    cid = uuid4()
    player_key = (cid, "Alice")
    task = asyncio.get_running_loop().create_task(asyncio.sleep(30))
    app._tasks[player_key].add(task)
    app._connection_tasks[cid].add(task)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # 任务「已经开始过」但没有终态：不能因为它进过 _run 就跳过。
    app._forget_task(player_key, cid, task, "resp-double-cancel")

    assert [entry["code"] for entry in finished] == ["CANCELLED"]
    assert finished[0]["request_id"] == "resp-double-cancel"
    assert finished[0]["message"] == "已停止。"
    # 登记随任务一起清掉，不会给后续轮次留残留。
    assert "resp-double-cancel" not in app._finished_runs
    await app.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("model_failed", [True, False], ids=["failure", "success"])
async def test_double_cancel_during_turn_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, model_failed: bool
) -> None:
    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        yield "部分输出"
        if model_failed:
            raise RuntimeError("模型失败")

    app = AgentApplication(
        _settings(tmp_path), FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    loop = asyncio.get_running_loop()
    writing = asyncio.Event()
    release = threading.Event()
    append = app._store.append_turn
    attempts: list[str] = []
    order: list[str] = []
    rollback = app._rollback_turn

    async def tracked_rollback(player: str, conversation: str, run_id: str) -> None:
        order.append("rollback")
        await rollback(player, conversation, run_id)

    def blocked_append(*args: Any, **kwargs: Any) -> None:
        attempts.append(kwargs.get("status", "ok"))
        loop.call_soon_threadsafe(writing.set)
        assert release.wait(5)
        append(*args, **kwargs)
        order.append(kwargs.get("status", "ok"))

    monkeypatch.setattr(app._store, "append_turn", blocked_append)
    monkeypatch.setattr(app, "_rollback_turn", tracked_rollback)
    cid = uuid4()
    key = (cid, "Alice")
    collector = Collector()
    finished: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "services.agent.application.record_request_finished",
        lambda **kwargs: finished.append(kwargs),
    )
    submitted = app.submit(
        connection_id=cid, player_name="Alice", conversation_id=None,
        text="写入期间停止", sink=collector,
    )
    try:
        await asyncio.wait_for(writing.wait(), 5)
        conversation = app.active_conversation(*key)
        assert conversation
        (task,) = app._tasks[key]
        assert app.request_stop(*key)
        await asyncio.sleep(0)
        task.cancel()  # 模拟断线再次取消正在收尾的轮次。
        await asyncio.sleep(0)
        await asyncio.sleep(0)  # 让等待写入的父任务也有机会处理第二次取消。
        assert app._locks[key].locked()
        assert order == []
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        status, code = ("failed", "LLM_ERROR") if model_failed else ("cancelled", "CANCELLED")
        assert attempts == (["failed"] if model_failed else ["ok", "cancelled"])
        assert order == (["failed"] if model_failed else ["ok", "rollback", "cancelled"])
        assert [record["code"] for record in finished] == [code]
        assert [event.code for event in collector.terminals()] == [code]
        turns = app._store.recent_turns("Alice", conversation, 10)
        assert [(t["run_id"], t["status"], t["code"]) for t in turns] == [
            (submitted.response_id, status, code)
        ]
    finally:
        release.set()
        await app.shutdown()
