"""Offline tests for the MCBEWS/2 host gateway.

The SDK transport is not exercised here.  These tests cover the host-owned
pieces: session store, connection event bus, Agent -> gateway text delivery,
business capabilities, command handlers and snapshot outcome mapping.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from mcbe_ws_sdk import (
    CapabilityContext,
    ConnectionState,
    InvalidCapabilityResultError,
    NegotiationError,
    RemoteCallError,
    RequestClosedError,
    RequestTimeoutError,
    StreamError,
    V2Bridge,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.settings import Settings
from services.agent.contracts import SnapshotBinding, SnapshotStatus
from services.agent.events import (
    RunCompleted,
    RunFailed,
    SessionResult,
    SubmitResult,
    TextDelta,
    ToolStatus,
)
from services.gateway.agent_gateway import V2SnapshotGateway
from services.gateway.business import HostBusiness
from services.gateway.command_handlers import HostCommandHandlers
from services.gateway.delivery import TextDelivery
from services.gateway.events import ConnectionEventBus, EventBusRegistry
from services.gateway.hook import HostConnectionHook
from services.gateway.server import HostGatewayServer
from services.gateway.session_store import HostSessionStore
from services.gateway.settings_map import build_gateway_settings

# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class FakeJWT:
    def __init__(self, password: str = "secret") -> None:
        self.password = password

    def verify_password(self, provided: str) -> bool:
        return provided == self.password


class FakeAgentApp:
    def __init__(
        self,
        *,
        accepted: bool = True,
        reason: str = "ACCEPTED",
        session_result: SessionResult | None = None,
    ) -> None:
        self.accepted = accepted
        self.reason = reason
        self.session_result = session_result
        self.submits: list[dict[str, Any]] = []
        self.session_calls: list[dict[str, Any]] = []
        self.cancelled: list[UUID] = []
        self.started = False
        self.shutdown_called = False

    def submit(self, **kwargs: Any) -> SubmitResult:
        self.submits.append(kwargs)
        if not self.accepted:
            return SubmitResult(accepted=False, reason=self.reason)
        return SubmitResult.ok("resp-1")

    async def session(self, **kwargs: Any) -> SessionResult:
        self.session_calls.append(kwargs)
        if self.session_result is not None:
            return self.session_result
        return SessionResult(ok=True, action=kwargs["action"], data={})

    async def cancel_connection(self, connection_id: UUID) -> None:
        self.cancelled.append(connection_id)

    async def cancel_player(self, connection_id: UUID, player_name: str) -> None:
        return None

    def active_conversation(self, connection_id: UUID, player_name: str) -> str:
        return "default"

    async def start(self) -> None:
        self.started = True

    async def shutdown(self) -> None:
        self.shutdown_called = True


class FakeSnapshots:
    def __init__(self) -> None:
        self.notified: list[UUID] = []

    async def notify_addon_ready(self, connection_id: UUID) -> None:
        self.notified.append(connection_id)


class FakeBridge:
    """Minimal ``V2Bridge`` surface used by ``get_player_snapshot``."""

    def __init__(self, *, result: Any = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.requests: list[tuple[Any, str, dict[str, Any]]] = []
        self.notified: list[tuple[Any, str, dict[str, Any]]] = []

    async def request(
        self, connection_id: UUID, method: str, params: dict[str, Any]
    ) -> Any:
        self.requests.append((connection_id, method, params))
        if self.error is not None:
            raise self.error
        return self.result

    async def notify(
        self, connection_id: UUID, method: str, params: dict[str, Any]
    ) -> None:
        self.notified.append((connection_id, method, params))


SNAPSHOT_PAYLOAD = {
    "players": [
        {
            "name": "Alice",
            "health": 20,
            "tags": [],
            "location": {"x": 1, "y": 64, "z": -3},
            "dimension": "overworld",
            "gameMode": "survival",
        }
    ]
}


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


def _flow(settings: Settings):
    return build_gateway_settings(settings).flow


def _handlers(
    settings: Settings,
    sessions: HostSessionStore,
    buses: EventBusRegistry,
    agent_app: FakeAgentApp,
    *,
    jwt: FakeJWT | None = None,
) -> HostCommandHandlers:
    return HostCommandHandlers(
        settings=settings,
        jwt_handler=jwt or FakeJWT(),  # type: ignore[arg-type]
        sessions=sessions,
        buses=buses,
        agent_app=agent_app,
        flow=_flow(settings),
    )


# ---------------------------------------------------------------------------
# Session store
# ---------------------------------------------------------------------------


def test_session_store_isolates_players():
    store = HostSessionStore()
    cid = uuid4()
    runtime = store.create(cid)
    alice = runtime.player("Alice")
    bob = runtime.player("Bob")
    alice.context_enabled = False
    alice.current_provider = "backup"
    assert bob.context_enabled is True
    assert bob.current_provider is None
    assert store.get(cid) is runtime
    assert store.remove(cid) is runtime
    assert store.get(cid) is None


def test_session_store_seeds_authentication_from_dev_mode():
    cid = uuid4()
    assert HostSessionStore(dev_mode=True).create(cid).authenticated is True
    assert HostSessionStore(dev_mode=False).create(cid).authenticated is False


# ---------------------------------------------------------------------------
# Event bus
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_event_bus_drops_oldest_and_closes():
    bus = ConnectionEventBus(maxsize=1)
    received: list[dict[str, object]] = []

    async def consume() -> None:
        async for item in bus.subscribe():
            received.append(item)

    task = asyncio.create_task(consume())
    await asyncio.sleep(0)

    bus.publish({"type": "a"})
    bus.publish({"type": "b"})
    bus.publish({"type": "c"})
    for _ in range(4):
        await asyncio.sleep(0)

    bus.close()
    await asyncio.wait_for(task, timeout=1)

    assert received == [{"type": "c"}]
    assert bus.closed is True


@pytest.mark.asyncio
async def test_event_bus_fans_out_to_multiple_subscribers():
    bus = ConnectionEventBus(maxsize=4)
    first: list[dict[str, object]] = []
    second: list[dict[str, object]] = []

    async def consume(sink: list[dict[str, object]]) -> None:
        async for item in bus.subscribe():
            sink.append(item)

    t1 = asyncio.create_task(consume(first))
    t2 = asyncio.create_task(consume(second))
    await asyncio.sleep(0)
    bus.publish({"type": "notice", "message": "hi"})
    await asyncio.sleep(0)
    bus.close()
    await asyncio.wait_for(asyncio.gather(t1, t2), timeout=1)

    assert first == [{"type": "notice", "message": "hi"}]
    assert second == first


# ---------------------------------------------------------------------------
# Text delivery
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_text_delivery_orders_events_and_settles_usage_once():
    bus = ConnectionEventBus(maxsize=16)
    items: list[dict[str, object]] = []

    async def consume() -> None:
        async for item in bus.subscribe():
            items.append(item)

    task = asyncio.create_task(consume())
    await asyncio.sleep(0)

    told: list[str] = []

    async def tellraw(text: str, color: str = "") -> None:
        told.append(text)

    delivery = TextDelivery(
        player_name="Alice", conversation_id="c1", bus=bus, tellraw=tellraw
    )
    await delivery(TextDelta("Alice", "c1", "r1", "你好。"))
    await delivery(TextDelta("Alice", "c1", "r1", "再见"))
    await delivery(
        RunCompleted("Alice", "c1", "r1", "你好。再见", {"input_tokens": 3, "output_tokens": 5})
    )
    await asyncio.sleep(0)
    bus.close()
    await asyncio.wait_for(task, timeout=1)

    assert [item["type"] for item in items] == ["text.delta", "text.delta", "text.done"]
    assert items[-1]["text"] == "你好。再见"
    assert items[-1]["usage"] == {"i": 3, "o": 5}
    # Sentence boundary flushes the first delta; completion flushes the rest.
    assert told == ["你好。", "再见"]


@pytest.mark.asyncio
async def test_text_delivery_reports_tool_and_failure():
    bus = ConnectionEventBus(maxsize=16)
    items: list[dict[str, object]] = []

    async def consume() -> None:
        async for item in bus.subscribe():
            items.append(item)

    task = asyncio.create_task(consume())
    await asyncio.sleep(0)

    told: list[str] = []

    async def tellraw(text: str, color: str = "") -> None:
        told.append(text)

    delivery = TextDelivery(
        player_name="Alice", conversation_id="c1", bus=bus, tellraw=tellraw
    )
    await delivery(ToolStatus("Alice", "c1", "r1", "get_player_snapshot", "started"))
    await delivery(RunFailed("Alice", "c1", "r1", "TIMEOUT", "请求超时"))
    await asyncio.sleep(0)
    bus.close()
    await asyncio.wait_for(task, timeout=1)

    assert [item["type"] for item in items] == ["tool.status", "text.failed"]
    assert items[0]["state"] == "started"
    assert items[1]["code"] == "TIMEOUT"
    assert any("正在读取" in text for text in told)
    assert any("请求超时" in text for text in told)


@pytest.mark.asyncio
async def test_text_delivery_completion_without_deltas_reaches_chat():
    bus = ConnectionEventBus(maxsize=16)
    items: list[dict[str, object]] = []

    async def consume() -> None:
        async for item in bus.subscribe():
            items.append(item)

    task = asyncio.create_task(consume())
    await asyncio.sleep(0)

    told: list[str] = []

    async def tellraw(text: str, color: str = "") -> None:
        told.append(text)

    delivery = TextDelivery(
        player_name="Alice", conversation_id="c1", bus=bus, tellraw=tellraw
    )
    # A non-streaming model may surface the answer only on the final result.
    await delivery(RunCompleted("Alice", "c1", "r1", "最终回答", {"i": 1, "o": 2}))
    await asyncio.sleep(0)
    bus.close()
    await asyncio.wait_for(task, timeout=1)

    assert items[-1]["type"] == "text.done"
    assert items[-1]["text"] == "最终回答"
    assert told == ["最终回答"]


@pytest.mark.asyncio
async def test_text_delivery_uses_configured_answer_and_error_colors():
    sent: list[tuple[str, str]] = []

    async def tellraw(text: str, color: str = "") -> None:
        sent.append((text, color))

    streaming = TextDelivery(
        player_name="Alice",
        conversation_id="c1",
        tellraw=tellraw,
        agent_color="§a",
        error_color="§e",
    )
    await streaming(TextDelta("Alice", "c1", "r1", "你好。"))
    await streaming(RunFailed("Alice", "c1", "r1", "TIMEOUT", "请求超时"))

    final_only = TextDelivery(
        player_name="Alice",
        conversation_id="c1",
        tellraw=tellraw,
        agent_color="§a",
    )
    await final_only(RunCompleted("Alice", "c1", "r2", "最终回答", {"i": 1, "o": 2}))

    assert sent == [
        ("你好。", "§a"),
        ("请求超时（TIMEOUT）", "§e"),
        ("最终回答", "§a"),
    ]


# ---------------------------------------------------------------------------
# Snapshot gateway mapping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_snapshot_gateway_maps_success_and_failures():
    cid = uuid4()

    ok = FakeBridge(result={"result": {"ok": True, "payload": SNAPSHOT_PAYLOAD}})
    outcome = await V2SnapshotGateway(ok).fetch_player_snapshot(cid, "Alice")
    assert outcome.status is SnapshotStatus.OK
    assert outcome.data is not None
    assert outcome.data["players"][0]["name"] == "Alice"
    assert ok.requests[0][1] == "get_player_snapshot"
    assert ok.requests[0][2] == {"target": "Alice"}

    addon_failure = FakeBridge(
        result={"result": {"ok": False, "error": {"code": "NO_PLAYER", "message": "x"}}}
    )
    outcome = await V2SnapshotGateway(addon_failure).fetch_player_snapshot(cid, "Alice")
    assert outcome.status is SnapshotStatus.FAILED

    timeout = FakeBridge(error=RequestTimeoutError("r", 5))
    outcome = await V2SnapshotGateway(timeout).fetch_player_snapshot(cid, "Alice")
    assert outcome.status is SnapshotStatus.UNKNOWN

    closed = FakeBridge(error=RequestClosedError("r"))
    outcome = await V2SnapshotGateway(closed).fetch_player_snapshot(cid, "Alice")
    assert outcome.status is SnapshotStatus.UNAVAILABLE

    not_ready = FakeBridge(error=NegotiationError("SESSION_INVALID"))
    outcome = await V2SnapshotGateway(not_ready).fetch_player_snapshot(cid, "Alice")
    assert outcome.status is SnapshotStatus.UNAVAILABLE

    unsupported = FakeBridge(
        error=RemoteCallError("r", code="UNSUPPORTED_METHOD", message="no")
    )
    outcome = await V2SnapshotGateway(unsupported).fetch_player_snapshot(cid, "Alice")
    assert outcome.status is SnapshotStatus.UNAVAILABLE

    malformed = FakeBridge(result={"result": {"ok": True, "payload": {"players": "nope"}}})
    outcome = await V2SnapshotGateway(malformed).fetch_player_snapshot(cid, "Alice")
    assert outcome.status is SnapshotStatus.FAILED


@pytest.mark.asyncio
async def test_snapshot_gateway_never_requests_all_players_for_blank_target():
    bridge = FakeBridge(result={"result": {"ok": True, "payload": SNAPSHOT_PAYLOAD}})

    outcome = await V2SnapshotGateway(bridge).fetch_player_snapshot(uuid4(), "   ")

    assert outcome.status is SnapshotStatus.NOT_EXECUTED
    # The addon treats an empty target as "@a"; the host must never send it.
    assert bridge.requests == []


@pytest.mark.asyncio
async def test_snapshot_gateway_marks_rejected_requests_as_not_executed():
    cid = uuid4()

    invalid = FakeBridge(
        error=RemoteCallError("r", code="INVALID_PARAMS", message="target must be a string")
    )
    outcome = await V2SnapshotGateway(invalid).fetch_player_snapshot(cid, "Alice")
    assert outcome.status is SnapshotStatus.NOT_EXECUTED

    addon_rejection = FakeBridge(
        result={
            "result": {
                "ok": False,
                "error": {"code": "INVALID_REQUEST", "message": "bad target"},
            }
        }
    )
    outcome = await V2SnapshotGateway(addon_rejection).fetch_player_snapshot(cid, "Alice")
    assert outcome.status is SnapshotStatus.NOT_EXECUTED

    # A genuine execution failure is still FAILED, not NOT_EXECUTED.
    handler_failure = FakeBridge(
        error=RemoteCallError("r", code="HANDLER_FAILED", message="world unavailable")
    )
    outcome = await V2SnapshotGateway(handler_failure).fetch_player_snapshot(cid, "Alice")
    assert outcome.status is SnapshotStatus.FAILED


@pytest.mark.asyncio
async def test_snapshot_gateway_never_raises_on_unexpected_error():
    class Exploding(FakeBridge):
        async def request(self, connection_id, method, params):
            raise RuntimeError("boom")

    outcome = await V2SnapshotGateway(Exploding()).fetch_player_snapshot(uuid4(), "Alice")
    assert outcome.status is SnapshotStatus.FAILED


# ---------------------------------------------------------------------------
# Business capabilities
# ---------------------------------------------------------------------------


def _business(
    settings: Settings,
    sessions: HostSessionStore,
    buses: EventBusRegistry,
    agent_app: FakeAgentApp,
) -> tuple[V2Bridge, HostBusiness]:
    v2 = V2Bridge()
    business = HostBusiness(
        registry=v2.registry,
        streams=v2.streams,
        manager=None,
        sessions=sessions,
        buses=buses,
        agent_app=agent_app,
        settings=settings,
        flow=_flow(settings),
    )
    business.register()
    return v2, business


@pytest.mark.asyncio
async def test_chat_submit_capability_accepts_and_reports_busy():
    settings = Settings(dev_mode=False)
    sessions = HostSessionStore()
    buses = EventBusRegistry()
    cid = uuid4()
    sessions.create(cid).authenticated = True

    app = FakeAgentApp()
    v2, _business_obj = _business(settings, sessions, buses, app)
    context = CapabilityContext(connection_id=str(cid))

    result = await v2.registry.dispatch(
        "host.chat.submit",
        {"player_name": "Alice", "message": "你好"},
        context=context,
    )
    assert result["ok"] is True
    assert result["accepted"] is True
    assert result["response_id"] == "resp-1"
    assert app.submits[0]["player_name"] == "Alice"
    assert app.submits[0]["conversation_id"] == "default"
    assert app.submits[0]["text"] == "你好"

    app.accepted = False
    app.reason = "BUSY"
    result = await v2.registry.dispatch(
        "host.chat.submit",
        {"player_name": "Alice", "message": "again"},
        context=context,
    )
    assert result["ok"] is True
    assert result["accepted"] is False
    assert result["reason"] == "BUSY"


@pytest.mark.asyncio
async def test_chat_submit_requires_authentication_and_valid_params():
    settings = Settings(dev_mode=False)
    sessions = HostSessionStore()
    buses = EventBusRegistry()
    cid = uuid4()
    sessions.create(cid)
    app = FakeAgentApp()
    v2, _ = _business(settings, sessions, buses, app)
    context = CapabilityContext(connection_id=str(cid))

    unauthorized = await v2.registry.dispatch(
        "host.chat.submit",
        {"player_name": "Alice", "message": "hi"},
        context=context,
    )
    assert unauthorized["ok"] is False
    assert unauthorized["error"]["code"] == "UNAUTHORIZED"

    missing = await v2.registry.dispatch(
        "host.chat.submit",
        {"player_name": "Alice"},
        context=context,
    )
    assert missing["ok"] is False
    assert missing["error"]["code"] == "INVALID_PARAMS"
    assert app.submits == []


@pytest.mark.asyncio
async def test_session_request_lists_conversations():
    settings = Settings(dev_mode=True)
    sessions = HostSessionStore(dev_mode=True)
    buses = EventBusRegistry()
    cid = uuid4()
    sessions.create(cid)
    app = FakeAgentApp(
        session_result=SessionResult(
            ok=True,
            action="list",
            data={"conversations": [{"conversation_id": "c1", "title": "测试", "active": True}]},
        )
    )
    v2, _ = _business(settings, sessions, buses, app)

    result = await v2.registry.dispatch(
        "host.session.request",
        {"player_name": "Alice", "action": "list"},
        context=CapabilityContext(connection_id=str(cid)),
    )
    assert result["ok"] is True
    assert result["action"] == "list"
    assert result["data"]["conversations"][0]["conversation_id"] == "c1"
    assert app.session_calls[0]["action"] == "list"


@pytest.mark.asyncio
async def test_session_request_new_updates_active_conversation():
    settings = Settings(dev_mode=True)
    sessions = HostSessionStore(dev_mode=True)
    buses = EventBusRegistry()
    cid = uuid4()
    sessions.create(cid)
    app = FakeAgentApp(
        session_result=SessionResult(
            ok=True, action="new", data={"conversation_id": "c-1234"}
        )
    )
    v2, _ = _business(settings, sessions, buses, app)

    bus = buses.get_or_create(cid)
    items: list[dict[str, object]] = []

    async def consume() -> None:
        async for item in bus.subscribe():
            items.append(item)

    task = asyncio.create_task(consume())
    await asyncio.sleep(0)

    result = await v2.registry.dispatch(
        "host.session.request",
        {"player_name": "Alice", "action": "new"},
        context=CapabilityContext(connection_id=str(cid)),
    )
    await asyncio.sleep(0)
    bus.close()
    await asyncio.wait_for(task, timeout=1)

    assert result["ok"] is True
    runtime = sessions.get(cid)
    assert runtime is not None
    assert runtime.player("Alice").active_conversation_id == "c-1234"
    assert items[0]["type"] == "session.changed"
    assert items[0]["conversation_id"] == "c-1234"


@pytest.mark.asyncio
async def test_session_request_propagates_failure():
    settings = Settings(dev_mode=True)
    sessions = HostSessionStore(dev_mode=True)
    cid = uuid4()
    sessions.create(cid)
    app = FakeAgentApp(
        session_result=SessionResult(
            ok=False, action="switch", error_code="NOT_FOUND", error_message="没有该对话"
        )
    )
    v2, _ = _business(settings, sessions, EventBusRegistry(), app)

    result = await v2.registry.dispatch(
        "host.session.request",
        {"player_name": "Alice", "action": "switch", "conversation_id": "missing"},
        context=CapabilityContext(connection_id=str(cid)),
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "NOT_FOUND"


# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_login_success_and_failure():
    settings = Settings(dev_mode=False)
    sessions = HostSessionStore()
    buses = EventBusRegistry()
    cid = uuid4()
    sessions.create(cid)
    sent: list[str] = []
    state = _state(cid, sent)
    handlers = _handlers(settings, sessions, buses, FakeAgentApp(), jwt=FakeJWT("pw"))

    await handlers.handle_login(state, "pw", player_name="Alice")
    assert sessions.get(cid).authenticated is True
    assert any("登录成功" in line for line in _command_lines(sent))

    other = uuid4()
    sessions.create(other)
    sent.clear()
    state = _state(other, sent)
    await handlers.handle_login(state, "bad", player_name="Bob")
    assert sessions.get(other).authenticated is False
    assert any("密码错误" in line for line in _command_lines(sent))


@pytest.mark.asyncio
async def test_chat_command_submits_and_reports_busy():
    settings = Settings(dev_mode=True)
    sessions = HostSessionStore(dev_mode=True)
    buses = EventBusRegistry()
    cid = uuid4()
    sessions.create(cid)
    sent: list[str] = []
    state = _state(cid, sent)

    app = FakeAgentApp()
    handlers = _handlers(settings, sessions, buses, app)

    await handlers.handle_chat(state, "你好", player_name="Alice")
    assert app.submits[0]["text"] == "你好"
    assert app.submits[0]["player_name"] == "Alice"
    assert _command_lines(sent) == []

    app.accepted = False
    app.reason = "BUSY"
    await handlers.handle_chat(state, "again", player_name="Alice")
    assert any("稍候" in line for line in _command_lines(sent))


@pytest.mark.asyncio
async def test_login_gate_blocks_commands_when_not_authenticated():
    settings = Settings(dev_mode=False)
    sessions = HostSessionStore()
    buses = EventBusRegistry()
    cid = uuid4()
    sessions.create(cid)
    sent: list[str] = []
    state = _state(cid, sent)
    app = FakeAgentApp()
    handlers = _handlers(settings, sessions, buses, app)

    await handlers.handle_command(state, "chat", "你好", player_name="Alice")
    assert app.submits == []
    assert any("请先登录" in line for line in _command_lines(sent))


@pytest.mark.asyncio
async def test_removed_old_command_reports_explicitly():
    settings = Settings(dev_mode=True)
    sessions = HostSessionStore(dev_mode=True)
    buses = EventBusRegistry()
    cid = uuid4()
    sessions.create(cid)
    sent: list[str] = []
    state = _state(cid, sent)
    handlers = _handlers(settings, sessions, buses, FakeAgentApp())

    await handlers.handle_command(state, "template", "default", player_name="Alice")
    lines = _command_lines(sent)
    assert any("移除" in line for line in lines)
    assert any("template" in line for line in lines)


@pytest.mark.asyncio
async def test_continuous_mode_and_switch_model_are_per_player():
    settings = Settings(dev_mode=True)
    sessions = HostSessionStore(dev_mode=True)
    buses = EventBusRegistry()
    cid = uuid4()
    sessions.create(cid)
    sent: list[str] = []
    state = _state(cid, sent)
    handlers = _handlers(settings, sessions, buses, FakeAgentApp())

    await handlers.handle_command(state, "continuous_mode", "开启", player_name="Alice")
    runtime = sessions.get(cid)
    assert runtime is not None
    assert runtime.player("Alice").continuous_mode is True
    assert runtime.player("Bob").continuous_mode is False

    await handlers.handle_command(state, "switch_model", "list", player_name="Alice")
    assert any("main" in line for line in _command_lines(sent))

    invalid = uuid4()
    sessions.create(invalid)
    sent.clear()
    invalid_state = _state(invalid, sent)
    await handlers.handle_command(invalid_state, "switch_model", "nope", player_name="Alice")
    assert any("未知的模型实例" in line for line in _command_lines(sent))


# ---------------------------------------------------------------------------
# Hook teardown
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_disconnect_cancels_agent_and_clears_state():
    settings = Settings(dev_mode=True)
    sessions = HostSessionStore(dev_mode=True)
    buses = EventBusRegistry()
    cid = uuid4()
    sessions.create(cid)
    buses.get_or_create(cid)
    app = FakeAgentApp()
    handlers = _handlers(settings, sessions, buses, app)
    hook = HostConnectionHook(
        settings=settings,
        sessions=sessions,
        buses=buses,
        handlers=handlers,
        agent_app=app,
        snapshots=FakeSnapshots(),  # type: ignore[arg-type]
        flow=_flow(settings),
    )

    await hook.on_disconnected(ConnectionState(id=cid))

    assert app.cancelled == [cid]
    assert sessions.get(cid) is None
    assert buses.get(cid) is None


@pytest.mark.asyncio
async def test_connected_creates_state_and_notifies_addon():
    settings = Settings(dev_mode=True)
    sessions = HostSessionStore(dev_mode=True)
    buses = EventBusRegistry()
    cid = uuid4()
    sent: list[str] = []
    state = _state(cid, sent)
    app = FakeAgentApp()
    handlers = _handlers(settings, sessions, buses, app)
    snapshots = FakeSnapshots()
    hook = HostConnectionHook(
        settings=settings,
        sessions=sessions,
        buses=buses,
        handlers=handlers,
        agent_app=app,
        snapshots=snapshots,  # type: ignore[arg-type]
        flow=_flow(settings),
    )

    await hook.on_connected(state)

    assert sessions.get(cid) is not None
    assert buses.get(cid) is not None
    assert snapshots.notified == [cid]
    assert any("成功连接" in line for line in _command_lines(sent))


# ---------------------------------------------------------------------------
# Server assembly
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_host_gateway_server_binds_snapshot_gateway():
    settings = Settings(dev_mode=True)
    binding = SnapshotBinding()
    gateway_server = HostGatewayServer(settings, FakeJWT(), FakeAgentApp(), binding)

    assert gateway_server.snapshot_gateway is gateway_server.snapshots

    outcome = await binding.fetch_player_snapshot(uuid4(), "Alice")
    assert outcome.status is SnapshotStatus.UNAVAILABLE
    # The bound gateway reports the SDK/unavailable path; the unbound binding
    # would report "世界能力尚未就绪" instead.
    assert "世界快照能力当前不可用" in outcome.message


# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------


def test_stream_error_type_is_available():
    """Guard against accidental SDK surface drift in this test module."""

    assert StreamError("TIMEOUT").code == "TIMEOUT"
    assert isinstance(InvalidCapabilityResultError("x"), Exception)
