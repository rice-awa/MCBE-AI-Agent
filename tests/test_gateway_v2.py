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
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import jwt as pyjwt
import pytest
from mcbe_ws_sdk import (
    CapabilityContext,
    ConnectionState,
    InvalidCapabilityResultError,
    NegotiationError,
    RemoteCallError,
    RequestClosedError,
    RequestTimeoutError,
    SendQueueFullError,
    StreamError,
    V2Bridge,
)
from mcbe_ws_sdk.protocol.minecraft import PlayerMessageEvent
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.settings import CommandNode, MinecraftConfig, Settings
from services.agent.contracts import (
    CommandExecutor,
    CommandStatus,
    SnapshotBinding,
    SnapshotStatus,
    WorldBinding,
)
from services.agent.events import (
    Notice,
    RunCompleted,
    RunFailed,
    SessionResult,
    SubmitResult,
    TextDelta,
    ThinkingDelta,
    ToolStatus,
)
from services.auth.jwt_handler import JWTHandler
from services.gateway.agent_gateway import V2SnapshotGateway, V2WorldGateway
from services.gateway.business import HostBusiness
from services.gateway.command_handlers import HostCommandHandlers, render_command_help
from services.gateway.delivery import TextDelivery
from services.gateway.events import ConnectionEventBus, EventBusRegistry
from services.gateway.hook import (
    HostConnectionHook,
    chat_prefixes,
    find_mention,
    strip_chat_prefix,
    strip_mention,
)
from services.gateway.server import HostGatewayServer
from services.gateway.session_store import HostSessionStore
from services.gateway.settings_map import (
    build_command_registry,
    build_gateway_settings,
    compile_command_tree,
)

# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class FakeJWT:
    """In-memory stand-in for ``JWTHandler`` with the per-player API."""

    def __init__(self, password: str = "secret") -> None:
        self.password = password
        self.tokens: dict[str, str] = {}
        self.issued: list[str] = []
        self.refreshed: list[str] = []
        self.renewed: list[str] = []
        self.renew_due = False

    def verify_password(self, provided: str) -> bool:
        return provided == self.password

    def issue(self, player_name: str) -> str:
        self.issued.append(player_name)
        token = f"token-{player_name}-{len(self.issued)}"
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
        token = self.tokens.get(player_name)
        if token is None:
            return None
        self.refreshed.append(player_name)
        renewed = f"{token}-r"
        self.tokens[player_name] = renewed
        return renewed

    def renew_if_due(self, player_name: str, *, min_remaining: float) -> bool:
        if not self.renew_due:
            return False
        self.renewed.append(player_name)
        self.tokens[player_name] = self.issue(player_name)
        return True

    def forget(self, player_name: str) -> None:
        self.tokens.pop(player_name, None)

    def cleanup_expired(self) -> int:
        return 0


class FailingRememberJWT(FakeJWT):
    """Fake whose token cannot be persisted even though login authenticates."""

    def remember(self, player_name: str, token: str) -> bool:
        return False


class FakeAgentApp:
    def __init__(
        self,
        *,
        accepted: bool = True,
        reason: str = "ACCEPTED",
        session_result: SessionResult | None = None,
        ensure_conversation: str = "c-ensure",
    ) -> None:
        self.accepted = accepted
        self.reason = reason
        self.session_result = session_result
        self.ensure_conversation = ensure_conversation
        self.submits: list[dict[str, Any]] = []
        self.session_calls: list[dict[str, Any]] = []
        self.ensured: list[tuple[UUID, str]] = []
        self.cancelled: list[UUID] = []
        self.started = False
        self.shutdown_called = False

    def submit(self, **kwargs: Any) -> SubmitResult:
        self.submits.append(kwargs)
        if not self.accepted:
            return SubmitResult(accepted=False, reason=self.reason)
        return SubmitResult.ok("resp-1")

    async def ensure_session(self, connection_id: UUID, player_name: str) -> str:
        self.ensured.append((connection_id, player_name))
        return self.ensure_conversation

    async def session(self, **kwargs: Any) -> SessionResult:
        self.session_calls.append(kwargs)
        if self.session_result is not None:
            return self.session_result
        return SessionResult(ok=True, action=kwargs["action"], data={})

    async def cancel_connection(self, connection_id: UUID) -> None:
        self.cancelled.append(connection_id)

    async def cancel_player(self, connection_id: UUID, player_name: str) -> None:
        return None

    def active_conversation(
        self, connection_id: UUID, player_name: str
    ) -> str | None:
        return self.ensure_conversation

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
    jwt: FakeJWT | JWTHandler | None = None,
) -> HostCommandHandlers:
    return HostCommandHandlers(
        settings=settings,
        jwt_handler=jwt or FakeJWT(),  # type: ignore[arg-type]
        sessions=sessions,
        buses=buses,
        agent_app=agent_app,
        flow=_flow(settings),
    )


def _hook(
    settings: Settings,
    sessions: HostSessionStore,
    buses: EventBusRegistry,
    handlers: HostCommandHandlers,
    agent_app: FakeAgentApp,
) -> HostConnectionHook:
    return HostConnectionHook(
        settings=settings,
        sessions=sessions,
        buses=buses,
        handlers=handlers,
        agent_app=agent_app,
        snapshots=FakeSnapshots(),  # type: ignore[arg-type]
        flow=_flow(settings),
    )


async def _dispatch(
    settings: Settings,
    agent_app: FakeAgentApp,
    message: str,
    *,
    sender: str = "Alice",
    sessions: HostSessionStore | None = None,
    jwt: FakeJWT | JWTHandler | None = None,
) -> tuple[list[str], HostCommandHandlers, HostSessionStore, UUID]:
    """Route one inbound message through the hook like the SDK would."""

    if sessions is None:
        sessions = HostSessionStore(dev_mode=settings.dev_mode)
    buses = EventBusRegistry()
    cid = uuid4()
    sessions.create(cid)
    sent: list[str] = []
    state = _state(cid, sent)
    handlers = _handlers(settings, sessions, buses, agent_app, jwt=jwt)
    hook = _hook(settings, sessions, buses, handlers, agent_app)
    registry = build_command_registry(settings)
    event = PlayerMessageEvent(sender=sender, message=message)
    await hook.on_player_message(state, event, registry.resolve_parsed(message))
    return sent, handlers, sessions, cid


# ---------------------------------------------------------------------------
# Session store
# ---------------------------------------------------------------------------


def test_session_store_isolates_players():
    store = HostSessionStore()
    cid = uuid4()
    runtime = store.create(cid)
    alice = runtime.player("Alice")
    bob = runtime.player("Bob")
    alice.current_provider = "backup"
    alice.active_conversation_id = "c-1"
    assert bob.current_provider is None
    assert bob.active_conversation_id is None
    assert store.get(cid) is runtime
    assert store.remove(cid) is runtime
    assert store.get(cid) is None


def test_session_store_seeds_authentication_per_player_from_dev_mode():
    cid = uuid4()
    dev = HostSessionStore(dev_mode=True)
    assert dev.player(cid, "Alice").authenticated is True
    assert dev.player(cid, "Bob").authenticated is True

    normal = HostSessionStore(dev_mode=False)
    assert normal.player(cid, "Alice").authenticated is False
    assert normal.player(cid, "Bob").authenticated is False


def test_connection_runtime_has_no_connection_level_authentication():
    runtime = HostSessionStore(dev_mode=True).create(uuid4())
    assert not hasattr(runtime, "authenticated")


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

    told: list[tuple[str, str]] = []

    async def tellraw(text: str, color: str = "") -> None:
        told.append((text, color))

    delivery = TextDelivery(
        player_name="Alice", conversation_id="c1", bus=bus, tellraw=tellraw
    )
    await delivery(
        ToolStatus(
            "Alice",
            "c1",
            "r1",
            "run_command",
            "started",
            '{"command": "say hi"}',
        )
    )
    await delivery(RunFailed("Alice", "c1", "r1", "TIMEOUT", "请求超时"))
    await asyncio.sleep(0)
    bus.close()
    await asyncio.wait_for(task, timeout=1)

    assert [item["type"] for item in items] == ["tool.status", "text.failed"]
    assert items[0]["state"] == "started"
    assert items[0]["detail"] == '{"command": "say hi"}'
    assert items[1]["code"] == "TIMEOUT"
    assert told == [
        ('🔧 run_command {"command": "say hi"}', "§e"),
        ("请求超时（TIMEOUT）", "§c"),
    ]


@pytest.mark.asyncio
async def test_text_delivery_notice_is_tellraw_only():
    """压缩提示只发灰色 tellraw，不进入答案流 / DDUI 事件（R3）。"""

    bus = ConnectionEventBus(maxsize=16)
    items: list[dict[str, object]] = []

    async def consume() -> None:
        async for item in bus.subscribe():
            items.append(item)

    task = asyncio.create_task(consume())
    await asyncio.sleep(0)

    told: list[tuple[str, str]] = []

    async def tellraw(text: str, color: str = "") -> None:
        told.append((text, color))

    delivery = TextDelivery(
        player_name="Alice", conversation_id="c1", bus=bus, tellraw=tellraw
    )
    await delivery(Notice("Alice", "c1", "r1", "会话已自动开始压缩"))
    await delivery(TextDelta("Alice", "c1", "r1", "你好。"))
    await delivery(RunCompleted("Alice", "c1", "r1", "你好。", {"i": 1, "o": 1}))
    await asyncio.sleep(0)
    bus.close()
    await asyncio.wait_for(task, timeout=1)

    # 提示不产生 DDUI 事件，也不混进 ``text.done`` 的答案正文。
    assert [item["type"] for item in items] == ["text.delta", "text.done"]
    assert items[-1]["text"] == "你好。"
    assert told == [("会话已自动开始压缩", "§7"), ("你好。", "§a")]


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
async def test_text_delivery_reset_keeps_non_streaming_follow_up_visible() -> None:
    told: list[str] = []

    async def tellraw(text: str, color: str) -> None:
        told.append(text)

    delivery = TextDelivery(player_name="Alice", conversation_id="c1", tellraw=tellraw)
    await delivery(TextDelta("Alice", "c1", "r1", "第一轮。"))
    await delivery(RunCompleted("Alice", "c1", "r1", "第一轮。", {}))
    delivery.reset()
    await delivery(TextDelta("Alice", "c1", "r2", ""))
    await delivery(RunCompleted("Alice", "c1", "r2", "补充答复。", {}))
    assert told == ["第一轮。", "补充答复。"]


@pytest.mark.asyncio
async def test_text_delivery_streams_thinking_without_bus_items():
    bus = ConnectionEventBus(maxsize=16)
    items: list[dict[str, object]] = []

    async def consume() -> None:
        async for item in bus.subscribe():
            items.append(item)

    task = asyncio.create_task(consume())
    await asyncio.sleep(0)

    sent: list[tuple[str, str]] = []

    async def tellraw(text: str, color: str = "") -> None:
        sent.append((text, color))

    delivery = TextDelivery(
        player_name="Alice", conversation_id="c1", bus=bus, tellraw=tellraw
    )
    await delivery(ThinkingDelta("Alice", "c1", "r1", "先想。"))
    await delivery(ThinkingDelta("Alice", "c1", "r1", "再想"))
    await delivery(
        RunCompleted("Alice", "c1", "r1", "答案。", {"input_tokens": 1, "output_tokens": 2})
    )
    await asyncio.sleep(0)
    bus.close()
    await asyncio.wait_for(task, timeout=1)

    assert [item["type"] for item in items] == ["text.done"]
    assert sent == [
        ("|thinking-start|", "§3"),
        ("先想。", "§7"),
        ("再想", "§7"),
        ("|thinking-end|", "§3"),
        ("答案。", "§a"),
    ]


@pytest.mark.asyncio
async def test_text_delivery_flushes_thinking_before_failure():
    sent: list[tuple[str, str]] = []

    async def tellraw(text: str, color: str = "") -> None:
        sent.append((text, color))

    delivery = TextDelivery(
        player_name="Alice", conversation_id="c1", tellraw=tellraw
    )
    await delivery(ThinkingDelta("Alice", "c1", "r1", "没想完"))
    await delivery(RunFailed("Alice", "c1", "r1", "TIMEOUT", "请求超时"))

    assert sent == [
        ("|thinking-start|", "§3"),
        ("没想完", "§7"),
        ("|thinking-end|", "§3"),
        ("请求超时（TIMEOUT）", "§c"),
    ]


@pytest.mark.asyncio
async def test_text_delivery_closes_thinking_block_before_answer():
    sent: list[tuple[str, str]] = []

    async def tellraw(text: str, color: str = "") -> None:
        sent.append((text, color))

    delivery = TextDelivery(
        player_name="Alice", conversation_id="c1", tellraw=tellraw
    )
    await delivery(ThinkingDelta("Alice", "c1", "r1", "先想。"))
    await delivery(TextDelta("Alice", "c1", "r1", "你好。"))
    await delivery(RunCompleted("Alice", "c1", "r1", "你好。", {}))

    assert sent == [
        ("|thinking-start|", "§3"),
        ("先想。", "§7"),
        ("|thinking-end|", "§3"),
        ("你好。", "§a"),
    ]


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
async def test_world_identity_diagnostics_track_source_and_stage():
    from structlog.testing import capture_logs

    cid = uuid4()
    world = str(uuid4())
    created = FakeBridge(
        result={"result": {"ok": True, "world_id": world, "source": "created"}}
    )
    with capture_logs() as logs:
        assert await V2SnapshotGateway(created).world_identity(cid) == world
    resolved = [log for log in logs if log["event"] == "world_identity_resolved"]
    assert resolved and resolved[0]["connection_id"] == str(cid)
    assert resolved[0]["world_id"] == world
    assert resolved[0]["source"] == "created"

    unavailable = FakeBridge(
        result={
            "result": {
                "ok": False,
                "reason": "WORLD_ID_UNAVAILABLE",
                "stage": "readback_mismatch",
            }
        }
    )
    with capture_logs() as logs:
        assert await V2SnapshotGateway(unavailable).world_identity(cid) is None
    failed = [log for log in logs if log["event"] == "world_identity_unavailable"]
    assert failed and failed[0]["connection_id"] == str(cid)
    assert failed[0]["stage"] == "readback_mismatch"

    invalid = FakeBridge(
        result={"result": {"ok": True, "world_id": "not-a-uuid"}}
    )
    with capture_logs() as logs:
        assert await V2SnapshotGateway(invalid).world_identity(cid) is None
    rejected = [log for log in logs if log["event"] == "world_identity_invalid"]
    assert rejected and rejected[0]["stage"] == "host_validation"
    assert "not-a-uuid" not in str(logs)

    timeout = FakeBridge(error=RequestTimeoutError("r", 5))
    with capture_logs() as logs:
        assert await V2SnapshotGateway(timeout).world_identity(cid) is None
    failed = [log for log in logs if log["event"] == "world_identity_unavailable"]
    assert failed and failed[0]["stage"] == "request_failed"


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


class FakeCommandManager:
    """Minimal ``ConnectionManager`` surface for the native command channel."""

    def __init__(self, state: Any = None) -> None:
        self.state = state

    def get_connection(self, connection_id: UUID) -> Any:
        return self.state


class FakeCommandClient:
    def __init__(self, *, response: Any = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.commands: list[str] = []

    async def run(self, command: str) -> Any:
        self.commands.append(command)
        if self.error is not None:
            raise self.error
        return self.response


@pytest.mark.asyncio
async def test_world_gateway_maps_read_queries_and_failures():
    cid = uuid4()
    bridge = FakeBridge(result={"result": {"ok": True, "payload": {"hit": False}}})
    gateway = V2WorldGateway(bridge, FakeCommandManager())

    outcome = await gateway.fetch_look_block(
        cid,
        "Alice",
        max_distance=8,
        include_liquid_blocks=True,
        include_passable_blocks=False,
    )
    assert outcome.status is SnapshotStatus.OK
    assert outcome.target == "Alice"
    assert bridge.requests[0] == (
        cid,
        "get_look_block",
        {
            "target": "Alice",
            "max_distance": 8,
            "include_liquid_blocks": True,
            "include_passable_blocks": False,
        },
    )

    await gateway.fetch_inventory(cid, "Alice")
    assert bridge.requests[1][1:] == ("get_inventory_snapshot", {"target": "Alice"})

    timeout = V2WorldGateway(
        FakeBridge(error=RequestTimeoutError("r", 5)), FakeCommandManager()
    )
    assert (
        await timeout.find_entities(
            cid, "Alice", entity_type="minecraft:zombie", radius=16
        )
    ).status is SnapshotStatus.UNKNOWN

    unsupported = V2WorldGateway(
        FakeBridge(error=RemoteCallError("r", code="UNSUPPORTED_METHOD")),
        FakeCommandManager(),
    )
    assert (
        await unsupported.fetch_inventory(cid, "Alice")
    ).status is SnapshotStatus.UNAVAILABLE

    invalid = V2WorldGateway(
        FakeBridge(error=RemoteCallError("r", code="INVALID_PARAMS", message="bad")),
        FakeCommandManager(),
    )
    invalid_outcome = await invalid.fetch_inventory(cid, "Alice")
    assert invalid_outcome.status is SnapshotStatus.NOT_EXECUTED
    assert invalid_outcome.message == "bad"

    blank_bridge = FakeBridge(result={"result": {"ok": True, "payload": {}}})
    blank = await V2WorldGateway(blank_bridge, FakeCommandManager()).fetch_inventory(
        cid, "   "
    )
    assert blank.status is SnapshotStatus.NOT_EXECUTED
    assert blank_bridge.requests == []


@pytest.mark.asyncio
async def test_world_gateway_addon_command_channel():
    cid = uuid4()
    bridge = FakeBridge(
        result={"result": {"ok": True, "payload": {"output": "完成", "successCount": 2}}}
    )
    gateway = V2WorldGateway(bridge, FakeCommandManager())

    outcome = await gateway.run_command(
        cid, "Alice", command="say hi", executor=CommandExecutor.ADDON
    )
    assert outcome.status is CommandStatus.OK
    assert outcome.output == "完成"
    assert outcome.success_count == 2
    assert bridge.requests[0] == (
        cid,
        "run_world_command",
        {"command": "say hi", "player": "Alice"},
    )

    rejected = V2WorldGateway(
        FakeBridge(
            result={
                "result": {
                    "ok": False,
                    "payload": {"output": "未找到在线玩家：Alice", "successCount": 0},
                }
            }
        ),
        FakeCommandManager(),
    )
    rejected_outcome = await rejected.run_command(
        cid, "Alice", command="say hi", executor=CommandExecutor.ADDON
    )
    assert rejected_outcome.status is CommandStatus.FAILED
    assert "未找到在线玩家" in rejected_outcome.message

    invalid = V2WorldGateway(
        FakeBridge(
            result={"result": {"ok": False, "error": {"code": "INVALID_PARAMS", "message": "bad"}}}
        ),
        FakeCommandManager(),
    )
    invalid_outcome = await invalid.run_command(
        cid, "Alice", command="say hi", executor=CommandExecutor.ADDON
    )
    assert invalid_outcome.status is CommandStatus.NOT_EXECUTED
    assert invalid_outcome.message == "bad"


@pytest.mark.asyncio
@pytest.mark.parametrize("executor", [CommandExecutor.ADDON, CommandExecutor.SERVER])
@pytest.mark.parametrize("closed", [True, False])
async def test_world_gateway_unconfirmed_command_response(executor, closed):
    failure = RequestClosedError("r") if closed else None
    client = FakeCommandClient(response=SimpleNamespace(body={}), error=failure)
    gateway = V2WorldGateway(
        FakeBridge(result={"result": {"ok": False}}, error=failure),
        FakeCommandManager(state=SimpleNamespace(command_client=client)),
    )
    outcome = await gateway.run_command(uuid4(), "Alice", command="say hi", executor=executor)
    assert outcome.status is CommandStatus.UNKNOWN


@pytest.mark.asyncio
async def test_world_gateway_native_command_channel():
    cid = uuid4()

    class Response:
        body = {"statusCode": 0, "statusMessage": "done", "successCount": 1}

    client = FakeCommandClient(response=Response())
    gateway = V2WorldGateway(
        FakeBridge(), FakeCommandManager(state=SimpleNamespace(command_client=client))
    )
    outcome = await gateway.run_command(
        cid, "Alice", command="time set day", executor=CommandExecutor.SERVER
    )
    assert outcome.status is CommandStatus.OK
    assert outcome.output == "done"
    assert outcome.success_count == 1
    assert client.commands == ["time set day"]

    class FailedResponse:
        body = {"statusCode": 1, "statusMessage": "syntax error"}

    failed = V2WorldGateway(
        FakeBridge(),
        FakeCommandManager(
            state=SimpleNamespace(command_client=FakeCommandClient(response=FailedResponse()))
        ),
    )
    failed_outcome = await failed.run_command(
        cid, "Alice", command="bad", executor=CommandExecutor.SERVER
    )
    assert failed_outcome.status is CommandStatus.FAILED
    assert failed_outcome.message == "syntax error"

    missing = await V2WorldGateway(FakeBridge(), FakeCommandManager()).run_command(
        cid, "Alice", command="say hi", executor=CommandExecutor.SERVER
    )
    assert missing.status is CommandStatus.UNAVAILABLE

    timed_out = V2WorldGateway(
        FakeBridge(),
        FakeCommandManager(
            state=SimpleNamespace(
                command_client=FakeCommandClient(error=RequestTimeoutError("r", 5))
            )
        ),
    )
    timeout_outcome = await timed_out.run_command(
        cid, "Alice", command="say hi", executor=CommandExecutor.SERVER
    )
    assert timeout_outcome.status is CommandStatus.UNKNOWN

    rejected = V2WorldGateway(
        FakeBridge(),
        FakeCommandManager(
            state=SimpleNamespace(
                command_client=FakeCommandClient(error=SendQueueFullError("queue full"))
            )
        ),
    )
    rejected_outcome = await rejected.run_command(
        cid, "Alice", command="say hi", executor=CommandExecutor.SERVER
    )
    assert rejected_outcome.status is CommandStatus.NOT_EXECUTED


# ---------------------------------------------------------------------------
# Business capabilities
# ---------------------------------------------------------------------------


def _business(
    settings: Settings,
    sessions: HostSessionStore,
    buses: EventBusRegistry,
    agent_app: FakeAgentApp,
    *,
    jwt: FakeJWT | JWTHandler | None = None,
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
        jwt_handler=jwt or FakeJWT(),  # type: ignore[arg-type]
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
    sessions.create(cid)
    sessions.player(cid, "Alice").authenticated = True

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
    assert app.submits[0]["conversation_id"] == "c-ensure"
    assert app.submits[0]["text"] == "你好"
    assert app.ensured == [(cid, "Alice")]
    assert sessions.player(cid, "Alice").active_conversation_id == "c-ensure"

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
async def test_events_stream_keeps_an_idle_connection_alive(monkeypatch):
    settings = Settings(dev_mode=True)
    sessions = HostSessionStore(dev_mode=True)
    buses = EventBusRegistry()
    cid = uuid4()
    sessions.create(cid)
    bus = buses.get_or_create(cid)
    v2, _ = _business(settings, sessions, buses, FakeAgentApp())

    monkeypatch.setattr("services.gateway.business._EVENTS_KEEPALIVE_SECONDS", 0.01)
    handler = v2.streams.get("host.events")
    assert handler is not None
    stream = handler("host.events", {}, CapabilityContext(connection_id=str(cid)))

    # MCBEWS/2 fails a stream that waits 30 s for its next item; the idle
    # connection feed must emit keepalives instead of dying.
    assert await asyncio.wait_for(anext(stream), timeout=1) == {"type": "heartbeat"}

    bus.publish({"type": "notice", "message": "hello"})
    for _ in range(10):
        item = await asyncio.wait_for(anext(stream), timeout=1)
        if item.get("type") == "notice":
            assert item["message"] == "hello"
            break
        assert item == {"type": "heartbeat"}
    else:  # pragma: no cover - the notice must arrive between keepalives
        pytest.fail("business event never reached the stream")

    await stream.aclose()


@pytest.mark.asyncio
async def test_session_request_propagates_failure():
    settings = Settings(dev_mode=True)
    sessions = HostSessionStore(dev_mode=True)
    cid = uuid4()
    sessions.create(cid)
    app = FakeAgentApp(
        session_result=SessionResult(
            ok=False, action="resume", error_code="NOT_FOUND", error_message="没有该对话"
        )
    )
    v2, _ = _business(settings, sessions, EventBusRegistry(), app)

    result = await v2.registry.dispatch(
        "host.session.request",
        {"player_name": "Alice", "action": "resume", "conversation_id": "missing"},
        context=CapabilityContext(connection_id=str(cid)),
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "NOT_FOUND"


@pytest.mark.asyncio
async def test_session_request_history_returns_messages_without_changing_active():
    settings = Settings(dev_mode=True)
    sessions = HostSessionStore(dev_mode=True)
    buses = EventBusRegistry()
    cid = uuid4()
    sessions.create(cid)
    sessions.player(cid, "Alice").active_conversation_id = "c-active"
    app = FakeAgentApp(
        session_result=SessionResult(
            ok=True,
            action="history",
            data={
                "conversation_id": "c-1",
                "numeric_id": 1,
                "title": "你好",
                "messages": [
                    {"role": "user", "content": "你好", "created_at": "t1"},
                    {"role": "assistant", "content": "你好！", "created_at": "t1"},
                ],
            },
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
        {"player_name": "Alice", "action": "history", "conversation_id": "c-1"},
        context=CapabilityContext(connection_id=str(cid)),
    )
    await asyncio.sleep(0)
    bus.close()
    await asyncio.wait_for(task, timeout=1)

    assert result["ok"] is True
    assert result["data"]["messages"][0]["role"] == "user"
    assert app.session_calls[0]["action"] == "history"
    assert app.session_calls[0]["conversation_id"] == "c-1"
    # history is a read: it must not mutate the active session or emit an event
    # that would make the DDUI re-sync in a loop.
    assert sessions.player(cid, "Alice").active_conversation_id == "c-active"
    assert items == []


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
    jwt = FakeJWT("pw")
    handlers = _handlers(settings, sessions, buses, FakeAgentApp(), jwt=jwt)

    await handlers.handle_login(state, "pw", player_name="Alice")
    assert sessions.player(cid, "Alice").authenticated is True
    assert jwt.tokens["Alice"]
    assert any("登录成功" in line for line in _command_lines(sent))

    other = uuid4()
    sessions.create(other)
    sent.clear()
    state = _state(other, sent)
    await handlers.handle_login(state, "bad", player_name="Bob")
    assert sessions.player(other, "Bob").authenticated is False
    assert "Bob" not in jwt.tokens
    assert any("密码错误" in line for line in _command_lines(sent))


@pytest.mark.asyncio
async def test_login_warns_when_token_cannot_be_persisted():
    settings = Settings(dev_mode=False)
    sessions = HostSessionStore()
    buses = EventBusRegistry()
    cid = uuid4()
    sessions.create(cid)
    sent: list[str] = []
    state = _state(cid, sent)
    handlers = _handlers(
        settings, sessions, buses, FakeAgentApp(), jwt=FailingRememberJWT("pw")
    )

    await handlers.handle_login(state, "pw", player_name="Alice")

    # Authentication for this connection still succeeds...
    assert sessions.player(cid, "Alice").authenticated is True
    assert handlers.check_auth(state, "Alice") is True
    # ...but the player is told the persisted login is unavailable.
    lines = _command_lines(sent)
    assert any("无法保存" in line and "#登录" in line for line in lines)


@pytest.mark.asyncio
async def test_login_is_per_player_on_the_same_connection():
    settings = Settings(dev_mode=False)
    sessions = HostSessionStore()
    buses = EventBusRegistry()
    cid = uuid4()
    sessions.create(cid)
    sent: list[str] = []
    state = _state(cid, sent)
    handlers = _handlers(settings, sessions, buses, FakeAgentApp(), jwt=FakeJWT("pw"))

    await handlers.handle_login(state, "pw", player_name="Alice")

    assert handlers.check_auth(state, "Alice") is True
    assert handlers.check_auth(state, "Bob") is False
    assert sessions.player(cid, "Bob").authenticated is False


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
async def test_unsupported_command_type_is_rejected_not_registered():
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
    assert any("不支持" in line for line in lines)
    assert any("template" in line for line in lines)


@pytest.mark.asyncio
async def test_in_game_conversation_change_publishes_session_changed():
    settings = Settings(dev_mode=True)
    sessions = HostSessionStore(dev_mode=True)
    buses = EventBusRegistry()
    cid = uuid4()
    sessions.create(cid)
    sent: list[str] = []
    state = _state(cid, sent)
    app = FakeAgentApp(
        session_result=SessionResult(
            ok=True,
            action="new",
            data={"conversation_id": "c-2", "numeric_id": 2, "title": "新对话"},
        )
    )
    handlers = _handlers(settings, sessions, buses, app)

    bus = buses.get_or_create(cid)
    items: list[dict[str, object]] = []

    async def consume() -> None:
        async for item in bus.subscribe():
            items.append(item)

    task = asyncio.create_task(consume())
    await asyncio.sleep(0)

    await handlers.handle_conversation(
        state, "new", player_name="Alice", action="new"
    )
    await asyncio.sleep(0)
    bus.close()
    await asyncio.wait_for(task, timeout=1)

    assert items[0]["type"] == "session.changed"
    assert items[0]["player_name"] == "Alice"
    assert items[0]["conversation_id"] == "c-2"
    assert items[0]["numeric_id"] == 2
    assert items[0]["title"] == "新对话"
    assert items[0]["data"]["conversation_id"] == "c-2"  # type: ignore[index]
    assert sessions.player(cid, "Alice").active_conversation_id == "c-2"
    assert any("#2" in line for line in _command_lines(sent))


@pytest.mark.asyncio
async def test_switch_model_is_per_player():
    settings = Settings(dev_mode=True)
    sessions = HostSessionStore(dev_mode=True)
    buses = EventBusRegistry()
    cid = uuid4()
    sessions.create(cid)
    sent: list[str] = []
    state = _state(cid, sent)
    handlers = _handlers(settings, sessions, buses, FakeAgentApp())

    await handlers.handle_command(state, "switch_model", "list", player_name="Alice")
    assert any("main" in line for line in _command_lines(sent))

    invalid = uuid4()
    sessions.create(invalid)
    sent.clear()
    invalid_state = _state(invalid, sent)
    await handlers.handle_command(invalid_state, "switch_model", "nope", player_name="Alice")
    assert any("未知的模型实例" in line for line in _command_lines(sent))


# ---------------------------------------------------------------------------
# Command tree compilation
# ---------------------------------------------------------------------------


def _default_tree():
    return Settings().minecraft.command_tree


def test_command_tree_combines_every_alias_path():
    compiled = compile_command_tree(_default_tree())

    assert compiled["AI"]["type"] == "chat"
    assert compiled["Assistant"]["type"] == "chat"
    assert compiled["AI 聊天"]["type"] == "chat"
    assert compiled["Assistant chat"]["type"] == "chat"
    assert compiled["AI 对话"]["type"] == "conversation"
    assert compiled["AI 对话 new"]["type"] == "conversation.new"
    assert compiled["Assistant conversation 新建"]["type"] == "conversation.new"
    assert compiled["AI conv 切换"]["type"] == "conversation.resume"
    assert compiled["AI 会话 列表"]["type"] == "conversation.list"
    assert compiled["#登录"]["type"] == "login"
    assert compiled["切换模型"]["type"] == "switch_model"
    assert compiled["帮助"]["type"] == "help"


def test_command_tree_orders_deep_and_long_prefixes_first():
    keys = list(compile_command_tree(_default_tree()))

    assert keys.index("AI 对话 new") < keys.index("AI 对话")
    assert keys.index("AI 对话") < keys.index("AI")
    # Same depth: the node whose longest combination is longer goes first
    # ("Assistant conversation" > "Assistant chat").
    assert keys.index("AI 对话") < keys.index("AI 聊天")


def test_command_tree_rejects_duplicate_prefixes():
    tree = {
        "first": CommandNode(aliases=["AI"], type="chat"),
        "second": CommandNode(aliases=["AI"], type="help"),
    }
    with pytest.raises(ValueError, match="duplicate command prefix: AI"):
        compile_command_tree(tree)


def test_command_tree_skips_unsupported_types_but_keeps_supported_children():
    unsupported = {"legacy": CommandNode(aliases=["模板"], type="template")}
    assert compile_command_tree(unsupported) == {}

    mixed = {
        "legacy": CommandNode(
            aliases=["旧"],
            type="run_command",
            children={
                "kept": CommandNode(aliases=["帮助"], type="help"),
            },
        )
    }
    compiled = compile_command_tree(mixed)
    assert compiled == {
        "旧 帮助": {
            "type": "help",
            "aliases": [],
            "description": "",
            "usage": None,
        }
    }


def test_default_registry_resolves_commands_by_specificity():
    settings = Settings()
    registry = build_command_registry(settings)

    assert registry.resolve_parsed("AI 你好").type == "chat"
    assert registry.resolve_parsed("AI 你好").content == "你好"
    assert registry.resolve_parsed("AI 聊天 你好").type == "chat"
    assert registry.resolve_parsed("AI 聊天 你好").content == "你好"
    assert registry.resolve_parsed("AI 对话 list").type == "conversation.list"
    assert registry.resolve_parsed("AI 对话 list").content == ""
    assert registry.resolve_parsed("AI 对话 new").type == "conversation.new"
    assert registry.resolve_parsed("Assistant conv list").type == "conversation.list"
    assert registry.resolve_parsed("AI 对话 resume 2").type == "conversation.resume"
    assert registry.resolve_parsed("AI 对话 resume 2").content == "2"
    assert registry.resolve_parsed("AI 对话").type == "conversation"
    assert registry.resolve_parsed("AI你好") is None


def test_command_node_rejects_multi_token_alias():
    with pytest.raises(ValidationError):
        CommandNode(aliases=["AI 聊天"], type="chat")


def test_command_node_requires_type_or_children():
    with pytest.raises(ValidationError):
        CommandNode(aliases=["空节点"])


def test_command_node_rejects_unknown_fields():
    with pytest.raises(ValidationError):
        CommandNode(aliases=["AI"], type="chat", unknown=True)


def test_default_settings_expose_command_tree_and_mentions():
    minecraft = Settings().minecraft

    assert set(minecraft.command_tree) == {
        "login",
        "ai",
        "model",
        "stop",
        "broadcast",
        "help",
    }
    assert minecraft.chat_mentions == ["@ai", "＠ai"]
    assert minecraft.command_tree["ai"].aliases == ["AI", "Assistant"]


def test_minecraft_config_rejects_legacy_flat_commands():
    with pytest.raises(ValidationError):
        MinecraftConfig.model_validate({"commands": {"#登录": "login"}})


# ---------------------------------------------------------------------------
# Help rendering
# ---------------------------------------------------------------------------


def test_help_lists_canonical_command_paths():
    lines = render_command_help(Settings().minecraft.command_tree)

    assert lines == [
        "可用命令:",
        "• #登录 <密码> - 登录服务器",
        "• AI <内容> / AI 聊天 <内容> - 与 AI 对话",
        "• AI 对话 <new|clear|resume|list> - 管理对话",
        "• 切换模型 <实例名|list> - 切换 provider 实例",
        "• #stop - 停止当前正在运行的请求",
        "• #广播 <状态|全服 on|off|玩家 <名字> on|off|列表|重置> - （管理员）管理 AI 消息广播",
        "• 帮助 - 显示帮助",
    ]


@pytest.mark.asyncio
async def test_handle_help_sends_canonical_list():
    settings = Settings(dev_mode=True)
    sessions = HostSessionStore(dev_mode=True)
    buses = EventBusRegistry()
    cid = uuid4()
    sessions.create(cid)
    sent: list[str] = []
    state = _state(cid, sent)
    handlers = _handlers(settings, sessions, buses, FakeAgentApp())

    await handlers.handle_help(state, player_name="Alice")

    output = "\n".join(_command_lines(sent))
    assert "可用命令:" in output
    assert "AI 对话 <new|clear|resume|list>" in output
    assert "AGENT" not in output


# ---------------------------------------------------------------------------
# Chat trigger helpers
# ---------------------------------------------------------------------------


def test_chat_prefixes_are_longest_first():
    prefixes = chat_prefixes(Settings())

    assert prefixes[0] == "Assistant chat"
    assert "AI" in prefixes
    assert "AI 聊天" in prefixes
    assert len(prefixes) == len(set(prefixes))


def test_find_mention_is_case_and_width_insensitive():
    mentions = ["@ai", "＠ai"]

    assert find_mention("@AI hi", mentions) == (0, "@ai")
    assert find_mention("@Ai hi", mentions) == (0, "@ai")
    assert find_mention("hi ＠ai", mentions) == (3, "＠ai")
    assert find_mention("hi @ai there @ai", mentions) == (3, "@ai")
    assert find_mention("hi", mentions) is None


def test_strip_helpers_clean_mention_and_longest_prefix():
    mentions = ["@ai", "＠ai"]
    prefixes = chat_prefixes(Settings())

    index, marker = find_mention("AI @ai 你好", mentions)
    without_mention = strip_mention("AI @ai 你好", index, marker)
    assert without_mention.split() == ["AI", "你好"]
    assert strip_chat_prefix(without_mention, prefixes) == "你好"
    assert strip_chat_prefix("AI 你好", prefixes) == "你好"
    assert strip_chat_prefix("AI 聊天 你好", prefixes) == "你好"
    assert strip_chat_prefix("Assistant chat 你好", prefixes) == "你好"
    assert strip_chat_prefix("AI 对话 list", prefixes) == "对话 list"
    assert strip_chat_prefix("你好", prefixes) == "你好"


# ---------------------------------------------------------------------------
# Hook dispatch
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message",
    [
        "AI 你好",
        "AI 聊天 你好",
        "Assistant chat 你好",
        "@ai 你好",
        "@AI 你好",
        "@Ai 你好",
        "＠ai 你好",
        "你好 @ai",
        "AI @ai 你好",
    ],
)
async def test_chat_trigger_forms_submit_same_content(message):
    settings = Settings(dev_mode=True)
    app = FakeAgentApp()

    sent, _handlers_obj, _sessions, _cid = await _dispatch(settings, app, message)

    assert [submit["text"] for submit in app.submits] == ["你好"]
    assert _command_lines(sent) == []


@pytest.mark.asyncio
async def test_conversation_commands_route_through_the_registry():
    settings = Settings(dev_mode=True)
    app = FakeAgentApp()

    sent, _handlers_obj, _sessions, _cid = await _dispatch(
        settings, app, "AI 对话 list"
    )

    assert app.submits == []
    assert [call["action"] for call in app.session_calls] == ["list"]
    # The fake session store returns no conversations, so the host replies with
    # an empty-list message rather than submitting to the Agent.
    assert any("暂无对话" in line for line in _command_lines(sent))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "action", "conversation_id"),
    [
        ("AI 对话 new", "new", None),
        ("AI 对话 clear", "clear", None),
        ("AI 对话 list", "list", None),
        ("AI 对话 resume 2", "resume", "2"),
        ("AI 对话 恢复 3", "resume", "3"),
        ("AI 对话 切换 4", "resume", "4"),
        ("AI 对话 switch 5", "resume", "5"),
        ("AI 会话 列表", "list", None),
        ("Assistant conv resume 6", "resume", "6"),
    ],
)
async def test_conversation_surface_routes_actions(
    message, action, conversation_id
):
    settings = Settings(dev_mode=True)
    app = FakeAgentApp()

    await _dispatch(settings, app, message)

    assert [call["action"] for call in app.session_calls] == [action]
    assert app.session_calls[0]["conversation_id"] == conversation_id
    assert app.submits == []


@pytest.mark.asyncio
async def test_bare_conversation_command_replies_usage():
    settings = Settings(dev_mode=True)
    app = FakeAgentApp()

    sent, _handlers_obj, _sessions, _cid = await _dispatch(
        settings, app, "AI 对话"
    )

    assert app.session_calls == []
    assert any(
        "用法: AI 对话 <new|clear|resume|list>" in line
        for line in _command_lines(sent)
    )


@pytest.mark.asyncio
async def test_removed_status_action_is_usage_not_a_session_call():
    settings = Settings(dev_mode=True)
    app = FakeAgentApp()

    sent, _handlers_obj, _sessions, _cid = await _dispatch(
        settings, app, "AI 对话 状态"
    )

    assert app.session_calls == []
    assert any(
        "用法: AI 对话 <new|clear|resume|list>" in line
        for line in _command_lines(sent)
    )


@pytest.mark.asyncio
async def test_mention_wins_over_conversation_command():
    settings = Settings(dev_mode=True)
    app = FakeAgentApp()

    await _dispatch(settings, app, "@ai AI 对话 list")

    assert [submit["text"] for submit in app.submits] == ["对话 list"]
    assert app.session_calls == []


@pytest.mark.asyncio
async def test_mention_without_content_replies_usage():
    settings = Settings(dev_mode=True)
    app = FakeAgentApp()

    sent, _handlers_obj, _sessions, _cid = await _dispatch(settings, app, "@ai")

    assert app.submits == []
    assert any("用法: AI <内容> 或 @ai <内容>" in line for line in _command_lines(sent))


@pytest.mark.asyncio
async def test_ordinary_chat_never_triggers_the_agent():
    settings = Settings(dev_mode=True)
    app = FakeAgentApp()

    sent, _handlers_obj, _sessions, _cid = await _dispatch(
        settings, app, "今天天气不错"
    )

    assert app.submits == []
    assert app.session_calls == []
    assert _command_lines(sent) == []


@pytest.mark.asyncio
async def test_no_space_ai_prefix_is_not_a_command():
    settings = Settings(dev_mode=True)
    app = FakeAgentApp()

    sent, _handlers_obj, _sessions, _cid = await _dispatch(settings, app, "AI你好")

    assert app.submits == []
    assert _command_lines(sent) == []


@pytest.mark.asyncio
async def test_unauthenticated_mention_requires_login():
    settings = Settings(dev_mode=False)
    app = FakeAgentApp()

    sent, _handlers_obj, _sessions, _cid = await _dispatch(settings, app, "@ai 你好")

    assert app.submits == []
    assert any("请先登录" in line for line in _command_lines(sent))


@pytest.mark.asyncio
async def test_unauthenticated_command_requires_login_but_login_is_allowed():
    settings = Settings(dev_mode=False)
    app = FakeAgentApp()

    sent, _handlers_obj, _sessions, _cid = await _dispatch(
        settings, app, "AI 对话 list", jwt=FakeJWT("secret")
    )
    assert app.session_calls == []
    assert any("请先登录" in line for line in _command_lines(sent))

    login_sent, _handlers_obj, _sessions, _cid = await _dispatch(
        settings, app, "#登录 secret", jwt=FakeJWT("secret")
    )
    assert any("登录成功" in line for line in _command_lines(login_sent))


# ---------------------------------------------------------------------------
# Per-player login / persisted token
# ---------------------------------------------------------------------------


def _settings_with_tokens(tmp_path, *, dev_mode: bool = False) -> Settings:
    settings = Settings(dev_mode=dev_mode)
    settings.storage.tokens_file = tmp_path / "tokens.json"
    return settings


@pytest.mark.asyncio
async def test_reconnect_restores_player_token_with_sliding_renewal(tmp_path):
    settings = _settings_with_tokens(tmp_path)
    jwt = JWTHandler(settings)

    sessions = HostSessionStore()
    cid = uuid4()
    sessions.create(cid)
    sent: list[str] = []
    state = _state(cid, sent)
    handlers = _handlers(settings, sessions, EventBusRegistry(), FakeAgentApp(), jwt=jwt)

    await handlers.handle_login(state, settings.default_password, player_name="Alice")
    first_token = jwt.restore("Alice")
    assert first_token is not None
    assert jwt.verify("Alice", first_token)

    # A brand-new connection (new UUID) starts with no in-memory auth.
    new_sessions = HostSessionStore()
    new_cid = uuid4()
    new_sessions.create(new_cid)
    new_state = _state(new_cid, [])
    new_handlers = _handlers(
        settings, new_sessions, EventBusRegistry(), FakeAgentApp(), jwt=jwt
    )

    assert new_handlers.check_auth(new_state, "Alice") is True
    renewed = jwt.restore("Alice")
    assert renewed is not None and renewed != first_token
    assert jwt.verify("Alice", renewed)
    # Bob never logged in, so the persisted Alice token must not authenticate him.
    assert new_handlers.check_auth(new_state, "Bob") is False


@pytest.mark.asyncio
async def test_expired_token_requires_login(tmp_path):
    settings = _settings_with_tokens(tmp_path)
    jwt = JWTHandler(settings)
    past = pyjwt.encode(
        {"sub": "Alice", "exp": 1, "iat": 1},
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    jwt.remember("Alice", past)

    # Reload from disk to prove the persisted file is what matters.
    reloaded = JWTHandler(settings)
    assert reloaded.restore("Alice") == past
    assert reloaded.verify("Alice", past) is False

    sessions = HostSessionStore()
    cid = uuid4()
    sessions.create(cid)
    state = _state(cid, [])
    handlers = _handlers(
        settings, sessions, EventBusRegistry(), FakeAgentApp(), jwt=reloaded
    )

    assert handlers.check_auth(state, "Alice") is False
    assert reloaded.cleanup_expired() == 1
    assert reloaded.restore("Alice") is None


@pytest.mark.asyncio
async def test_dev_mode_authenticates_without_a_token():
    settings = Settings(dev_mode=True)
    sessions = HostSessionStore(dev_mode=True)
    cid = uuid4()
    sessions.create(cid)
    state = _state(cid, [])
    handlers = _handlers(settings, sessions, EventBusRegistry(), FakeAgentApp())

    assert handlers.check_auth(state, "Alice") is True
    assert sessions.player(cid, "Alice").authenticated is True


@pytest.mark.asyncio
async def test_login_when_already_authenticated_reports_without_rotating(tmp_path):
    settings = _settings_with_tokens(tmp_path)
    jwt = JWTHandler(settings)
    sessions = HostSessionStore()
    cid = uuid4()
    sessions.create(cid)
    sent: list[str] = []
    state = _state(cid, sent)
    handlers = _handlers(settings, sessions, EventBusRegistry(), FakeAgentApp(), jwt=jwt)

    await handlers.handle_login(state, settings.default_password, player_name="Alice")
    token = jwt.restore("Alice")
    assert token is not None

    await handlers.handle_login(state, "wrong-password", player_name="Alice")

    assert any("无需重复登录" in line for line in _command_lines(sent))
    assert jwt.restore("Alice") == token


@pytest.mark.asyncio
async def test_login_with_cached_token_reports_already_logged_in(tmp_path):
    settings = _settings_with_tokens(tmp_path)
    jwt = JWTHandler(settings)
    jwt.remember("Alice", jwt.issue("Alice"))

    sessions = HostSessionStore()
    cid = uuid4()
    sessions.create(cid)
    sent: list[str] = []
    state = _state(cid, sent)
    handlers = _handlers(settings, sessions, EventBusRegistry(), FakeAgentApp(), jwt=jwt)

    await handlers.handle_login(state, "wrong-password", player_name="Alice")

    assert any("无需重复登录" in line for line in _command_lines(sent))
    assert sessions.player(cid, "Alice").authenticated is True


@pytest.mark.asyncio
async def test_online_renewal_only_touches_authenticated_players(tmp_path):
    settings = _settings_with_tokens(tmp_path)
    jwt = FakeJWT()
    jwt.renew_due = True
    sessions = HostSessionStore()
    cid = uuid4()
    sessions.create(cid)
    handlers = _handlers(settings, sessions, EventBusRegistry(), FakeAgentApp(), jwt=jwt)

    sessions.player(cid, "Alice").authenticated = True
    sessions.player(cid, "Bob")

    assert handlers.renew_online_tokens(cid) == 1
    assert jwt.renewed == ["Alice"]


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
    assert cid in hook._renewal_tasks

    await hook.on_disconnected(state)

    assert cid not in hook._renewal_tasks


# ---------------------------------------------------------------------------
# Server assembly
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_host_gateway_server_binds_snapshot_gateway():
    settings = Settings(dev_mode=True)
    binding = SnapshotBinding()
    world_binding = WorldBinding()
    gateway_server = HostGatewayServer(
        settings, FakeJWT(), FakeAgentApp(), binding, world_binding
    )

    assert gateway_server.snapshot_gateway is gateway_server.snapshots
    assert isinstance(gateway_server.world_gateway, V2WorldGateway)
    assert gateway_server._server._diagnostic_settings is None

    diagnostic_settings = Settings(dev_mode=True)
    diagnostic_settings.logging.enable_ws_diagnostics = True
    diagnostic_server = HostGatewayServer(
        diagnostic_settings, FakeJWT(), FakeAgentApp(), SnapshotBinding(), WorldBinding()
    )
    assert diagnostic_server._server._diagnostic_settings is not None
    assert diagnostic_server._server._diagnostic_settings.full_packets is False

    outcome = await binding.fetch_player_snapshot(uuid4(), "Alice")
    assert outcome.status is SnapshotStatus.UNAVAILABLE
    # The bound gateway reports the SDK/unavailable path; the unbound binding
    # would report "世界能力尚未就绪" instead.
    assert "世界快照能力当前不可用" in outcome.message

    world_outcome = await world_binding.fetch_inventory(uuid4(), "Alice")
    assert world_outcome.status is SnapshotStatus.UNAVAILABLE
    assert "背包快照能力当前不可用" in world_outcome.message


# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------


def test_stream_error_type_is_available():
    """Guard against accidental SDK surface drift in this test module."""

    assert StreamError("TIMEOUT").code == "TIMEOUT"
    assert isinstance(InvalidCapabilityResultError("x"), Exception)
