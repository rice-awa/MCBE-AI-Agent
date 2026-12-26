"""离线测试：AI 消息广播策略、持久化、权限、命令解析与 sink 转发。

不连接真实 Minecraft / provider；``@a`` 发送用记录器代替 SDK delivery。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from mcbe_ws_sdk import ConnectionState, FlowControlSettings
from mcbe_ws_sdk.protocol.minecraft import PlayerMessageEvent

from config.settings import Settings
from services.agent.events import (
    Notice,
    RunCompleted,
    RunFailed,
    SubmitResult,
    TextDelta,
)
from services.auth.jwt_handler import JWTHandler
from services.gateway.auth import is_admin
from services.gateway.broadcast import (
    BroadcastPolicy,
    BroadcastSink,
    BroadcastState,
    BroadcastStateWriteError,
    BroadcastStore,
)
from services.gateway.command_handlers import HostCommandHandlers
from services.gateway.delivery import TextDelivery
from services.gateway.events import EventBusRegistry
from services.gateway.hook import HostConnectionHook
from services.gateway.session_store import HostSessionStore
from services.gateway.settings_map import build_gateway_settings


class RecordingSender:
    """Stand-in for a ``TellrawSender``; records every ``(text, color)``."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, text: str, color: str = "", source: str = "agent") -> None:
        self.calls.append((text, color))


class FailingSender(RecordingSender):
    async def __call__(self, text: str, color: str = "", source: str = "agent") -> None:
        raise RuntimeError("outbound failure")


class InnerSink:
    """Minimal event sink that records events and optional resets."""

    def __init__(self) -> None:
        self.events: list[object] = []
        self.resets = 0

    async def __call__(self, event: object) -> None:
        self.events.append(event)

    def reset(self) -> None:
        self.resets += 1


class FakeAgentApp:
    def __init__(self) -> None:
        self.submits: list[dict[str, object]] = []

    def submit(self, **kwargs: object) -> SubmitResult:
        self.submits.append(kwargs)
        return SubmitResult.ok("resp-1")

    async def ensure_session(self, connection_id: object, player_name: str) -> str:
        return "c-1"


def _settings(**kwargs: object) -> Settings:
    settings = Settings(dev_mode=bool(kwargs.pop("dev_mode", False)))
    for key, value in kwargs.items():
        setattr(settings.auth, key, value)
    return settings


def _completed(text: str = "答案") -> RunCompleted:
    return RunCompleted(
        player_name="Alice",
        conversation_id="c-1",
        response_id="r-1",
        text=text,
        usage={"i": 1, "o": 1},
    )


def _policy(tmp_path: Path) -> BroadcastPolicy:
    return BroadcastPolicy.load(tmp_path / "broadcast.json")


# ---------------------------------------------------------------------------
# 判定
# ---------------------------------------------------------------------------


def test_default_state_broadcasts_nobody(tmp_path: Path) -> None:
    policy = _policy(tmp_path)

    assert policy.state == BroadcastState()
    assert policy.mode_for("Alice") is None


def test_all_broadcasts_everyone_and_player_list_is_case_insensitive(
    tmp_path: Path,
) -> None:
    policy = BroadcastPolicy(
        BroadcastStore(tmp_path / "b.json"),
        BroadcastState(all=True, players=[]),
    )
    assert policy.mode_for("Anyone") == "all"

    policy = BroadcastPolicy(
        BroadcastStore(tmp_path / "b.json"),
        BroadcastState(all=False, players=["Alice"]),
    )
    assert policy.mode_for("alice") == "player"
    assert policy.mode_for("ALICE") == "player"
    assert policy.mode_for("Bob") is None
    assert policy.mode_for("") is None


# ---------------------------------------------------------------------------
# 持久化
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_persists_state_and_survives_reload(tmp_path: Path) -> None:
    policy = _policy(tmp_path)

    await policy.update(
        lambda state: BroadcastState(all=True, players=["Alice", "Bob"])
    )

    raw = json.loads((tmp_path / "broadcast.json").read_text(encoding="utf-8"))
    assert raw == {"all": True, "players": ["Alice", "Bob"]}

    reloaded = _policy(tmp_path)
    assert reloaded.state == BroadcastState(all=True, players=["Alice", "Bob"])
    assert reloaded.mode_for("bob") == "all"


def test_corrupt_state_file_falls_back_to_default(tmp_path: Path) -> None:
    (tmp_path / "broadcast.json").write_text("{not json", encoding="utf-8")

    policy = _policy(tmp_path)

    assert policy.state == BroadcastState()
    assert policy.mode_for("Alice") is None


@pytest.mark.asyncio
async def test_failed_write_keeps_memory_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = _policy(tmp_path)
    await policy.update(lambda state: BroadcastState(all=True, players=[]))

    def boom(state: BroadcastState) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(policy.store, "save", boom)

    with pytest.raises(BroadcastStateWriteError):
        await policy.update(lambda state: BroadcastState())

    assert policy.state == BroadcastState(all=True, players=[])
    # 磁盘上仍是上次成功写入的内容。
    assert _policy(tmp_path).state.all is True


@pytest.mark.asyncio
async def test_concurrent_updates_do_not_lose_entries(tmp_path: Path) -> None:
    policy = _policy(tmp_path)

    async def add(name: str) -> None:
        await policy.update(
            lambda state: BroadcastState(
                all=state.all, players=[*state.players, name]
            )
        )

    await asyncio.gather(add("Alice"), add("Bob"), add("Carol"))

    assert policy.state.players == ["Alice", "Bob", "Carol"]


# ---------------------------------------------------------------------------
# 管理员
# ---------------------------------------------------------------------------


def test_admin_matching_is_case_insensitive_and_dev_mode_wins() -> None:
    settings = _settings(dev_mode=False, admins=["Alice", " Bob "])

    assert is_admin(settings, "alice") is True
    assert is_admin(settings, "ALICE") is True
    assert is_admin(settings, "bob") is True
    assert is_admin(settings, "Carol") is False

    assert is_admin(_settings(dev_mode=True, admins=[]), "Carol") is True


def test_auth_admins_validator_trims_and_rejects_blanks() -> None:
    settings = Settings.model_validate({"auth": {"admins": [" Alice ", "alice", "Bob"]}})
    assert settings.auth.admins == ["Alice", "Bob"]

    with pytest.raises(ValueError):
        Settings.model_validate({"auth": {"admins": ["Alice", "  "]}})


# ---------------------------------------------------------------------------
# BroadcastSink
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sink_forwards_every_event_and_broadcasts_on_completion() -> None:
    inner = InnerSink()
    sender = RecordingSender()
    sink = BroadcastSink(
        inner,
        player_name="Alice",
        question="你好",
        sender=sender,
        info_color="§b",
        agent_color="§a",
        mode="all",
    )

    delta = TextDelta(
        player_name="Alice",
        conversation_id="c-1",
        response_id="r-1",
        text="部分",
    )
    notice = Notice(
        player_name="Alice", conversation_id="c-1", response_id="r-1", text="提示"
    )
    completed = _completed("答案")

    for event in (delta, notice, completed):
        await sink(event)

    assert inner.events == [delta, notice, completed]
    assert sender.calls == [
        ("【AI广播】Alice 问：你好", "§b"),
        ("【AI广播】AI 答：答案", "§a"),
    ]


@pytest.mark.asyncio
async def test_sink_never_broadcasts_failed_turn() -> None:
    inner = InnerSink()
    sender = RecordingSender()
    sink = BroadcastSink(
        inner,
        player_name="Alice",
        question="你好",
        sender=sender,
        info_color="§b",
        agent_color="§a",
        mode="player",
    )

    await sink(
        RunFailed(
            player_name="Alice",
            conversation_id="c-1",
            response_id="r-1",
            code="TIMEOUT",
            message="超时",
        )
    )

    assert len(inner.events) == 1
    assert sender.calls == []


@pytest.mark.asyncio
async def test_sink_swallows_sender_failure() -> None:
    inner = InnerSink()
    sink = BroadcastSink(
        inner,
        player_name="Alice",
        question="你好",
        sender=FailingSender(),
        info_color="§b",
        agent_color="§a",
        mode="all",
    )

    await sink(_completed())  # 不抛异常

    assert len(inner.events) == 1


@pytest.mark.asyncio
async def test_sink_reset_forwards_and_drops_stale_question() -> None:
    inner = InnerSink()
    sender = RecordingSender()
    sink = BroadcastSink(
        inner,
        player_name="Alice",
        question="旧问题",
        sender=sender,
        info_color="§b",
        agent_color="§a",
        mode="all",
    )

    sink.reset()  # 兼容尚未实现 reset 的内层 sink：no-op
    await sink(_completed("新答案"))

    assert inner.resets == 1
    assert sender.calls == []


def test_sink_reset_tolerates_inner_without_reset() -> None:
    async def plain(event: object) -> None:
        return None

    sink = BroadcastSink(
        plain,
        player_name="Alice",
        question="q",
        sender=RecordingSender(),
        info_color="§b",
        agent_color="§a",
        mode="all",
    )

    sink.reset()  # 不抛异常


# ---------------------------------------------------------------------------
# 命令解析与权限
# ---------------------------------------------------------------------------


class _State:
    """Build a sendable ``ConnectionState`` that records tellraw command lines."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.state = self._build()

    def _build(self) -> ConnectionState:
        async def send(payload: str) -> None:
            self.sent.append(payload)

        return ConnectionState(id=uuid4(), send_payload=send, send_bulk=send)

    def lines(self) -> list[str]:
        lines: list[str] = []
        for payload in self.sent:
            try:
                lines.append(str(json.loads(payload)["body"]["commandLine"]))
            except (KeyError, TypeError, ValueError):
                continue
        return lines


def _flow(settings: Settings) -> FlowControlSettings:
    return build_gateway_settings(settings).flow


def _prepared(
    settings: Settings,
    policy: BroadcastPolicy,
    *,
    agent_app: FakeAgentApp | None = None,
    recorder: _State | None = None,
) -> Callable[[str, str], Awaitable[str]]:
    settings.storage.tokens_file = policy.store.path.with_name("tokens.json")
    sessions = HostSessionStore(dev_mode=settings.dev_mode)
    buses = EventBusRegistry()
    app = agent_app or FakeAgentApp()
    handlers = HostCommandHandlers(
        settings=settings, jwt_handler=JWTHandler(settings), sessions=sessions,
        buses=buses, agent_app=app, flow=_flow(settings), broadcast_policy=policy,
    )
    hook = HostConnectionHook(
        settings=settings, sessions=sessions, buses=buses, handlers=handlers,
        agent_app=app, snapshots=None, flow=_flow(settings),  # type: ignore[arg-type]
    )
    recorder = recorder or _State()
    sessions.create(recorder.state.id)
    for player in ("Alice", "Bob"):
        sessions.player(recorder.state.id, player).authenticated = True

    async def send(sender: str, message: str) -> str:
        recorder.sent.clear()
        event = PlayerMessageEvent(sender=sender, message=message)
        parsed = handlers.commands.registry.resolve_parsed(message)
        await hook.on_player_message(recorder.state, event, parsed)
        return "\n".join(recorder.lines())

    return send


@pytest.mark.asyncio
async def test_non_admin_cannot_see_broadcast_help_or_access_policy(tmp_path: Path) -> None:
    settings = _settings(admins=["Alice"])
    policy = _policy(tmp_path)
    send = _prepared(settings, policy)
    original = BroadcastState(players=["PrivateName"])
    await policy.update(lambda state: original)

    assert "#broadcast global" in await send("Alice", "#help broadcast")
    for message in (
        "#help", "#help broadcast", "#broadcast", "#broadcast global status",
        "#broadcast global all on", "#broadcast global reset",
    ):
        output = await send("Bob", message)
        assert output and "PrivateName" not in output and "#broadcast global" not in output
        assert "全服=" not in output
        if message.startswith("#broadcast"):
            assert "无权限" in output
        assert policy.state == original


@pytest.mark.asyncio
async def test_admin_toggles_all_scope(tmp_path: Path) -> None:
    settings = _settings(admins=["alice"])
    policy = _policy(tmp_path)
    send = _prepared(settings, policy)

    assert "已开启" in await send("Alice", "#broadcast global all on")
    assert policy.state.all is True
    assert _policy(tmp_path).state.all is True
    await send("Alice", "#broadcast global all off")
    assert policy.state.all is False
    assert _policy(tmp_path).state.all is False


@pytest.mark.asyncio
async def test_admin_manages_player_list_idempotently(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    send = _prepared(_settings(dev_mode=True), policy)

    await send("Alice", '#broadcast global player "Bob Jr" on')
    await send("Alice", '#broadcast global player "bob jr" on')
    await send("Alice", "#broadcast global player Steve on")
    assert policy.state.players == ["Bob Jr", "Steve"]
    assert policy.mode_for("BOB JR") == "player"

    await send("Alice", "#broadcast global all on")
    reply = await send("Alice", '#broadcast global player "BOB JR" off')
    assert "该玩家的问答仍会广播" in reply
    assert policy.state == BroadcastState(all=True, players=["Steve"])
    assert policy.mode_for("Bob Jr") == "all"
    await send("Alice", "#broadcast global all off")
    assert "仍会广播" not in await send("Alice", "#broadcast global player Steve off")


@pytest.mark.asyncio
async def test_invalid_input_replies_usage_and_keeps_state(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    send = _prepared(_settings(dev_mode=True), policy)
    original = BroadcastState(all=True, players=["Alice"])
    await policy.update(lambda state: original)

    for content in (
        "", "world reset", "all off", "reset", "global", "global all false",
        "global player Bob", "global player on", "global player Bob Jr on",
        'global player "" on', 'global player "Bob Jr on', 'global player Bob" on',
        "global status extra", "global reset extra", "global player Bob on extra",
    ):
        output = await send("Alice", f"#broadcast {content}")
        assert "#broadcast" in output, content
        assert policy.state == original, content
    assert _policy(tmp_path).state == original


@pytest.mark.asyncio
async def test_status_list_and_reset(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    send = _prepared(_settings(dev_mode=True), policy)
    await policy.update(lambda state: BroadcastState(all=True, players=["Alice", "Bob"]))

    output = await send("Alice", "#broadcast global status")
    assert "全服=开启" in output
    assert "Alice、Bob" in output

    await send("Alice", "#broadcast global reset")
    assert policy.state == _policy(tmp_path).state == BroadcastState()


@pytest.mark.asyncio
async def test_write_failure_reports_error_and_keeps_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(dev_mode=True)
    policy = _policy(tmp_path)
    send = _prepared(settings, policy)

    def boom(state: BroadcastState) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(policy.store, "save", boom)

    assert "保存失败" in await send("Alice", "#broadcast global all on")
    assert policy.state == BroadcastState()


# ---------------------------------------------------------------------------
# 两条聊天路径的 sink 包装
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_command_chat_wraps_sink_only_when_policy_matches(
    tmp_path: Path,
) -> None:
    settings = _settings(dev_mode=True)
    policy = _policy(tmp_path)
    app = FakeAgentApp()
    recorder = _State()
    send = _prepared(settings, policy, agent_app=app, recorder=recorder)

    await send("Alice", "AI 你好")
    await send("Alice", "#broadcast global all on")
    assert "Secret" not in await send("Alice", "@ai #login Secret")
    await send("Alice", "AI 再问一次")
    await send("Alice", "#broadcast global all off")

    assert [call["text"] for call in app.submits] == ["你好", "再问一次"]
    first, second = (call["sink"] for call in app.submits)
    assert callable(first) and callable(second)
    await first(_completed("私人回答"))
    await second(_completed("公开回答"))
    broadcast = "\n".join(line for line in recorder.lines() if line.startswith("tellraw @a "))
    assert "再问一次" in broadcast and "公开回答" in broadcast
    assert "私人回答" not in broadcast and "Secret" not in broadcast


@pytest.mark.asyncio
async def test_ddui_chat_wraps_sink_only_when_policy_matches(
    tmp_path: Path,
) -> None:
    from mcbe_ws_sdk import CapabilityContext

    from services.gateway.business import HostBusiness
    from services.gateway.settings_map import build_gateway_settings

    settings = _settings(dev_mode=True)
    policy = _policy(tmp_path)
    app = FakeAgentApp()
    settings.storage.tokens_file = tmp_path / "tokens.json"
    sessions = HostSessionStore(dev_mode=True)
    cid = uuid4()
    sessions.create(cid)
    registry = SimpleNamespace(register=lambda *a, **k: None)
    streams = SimpleNamespace(register=lambda *a, **k: None)
    business = HostBusiness(
        registry=registry,  # type: ignore[arg-type]
        streams=streams,  # type: ignore[arg-type]
        manager=None,
        sessions=sessions,
        buses=EventBusRegistry(),
        agent_app=app,
        settings=settings,
        jwt_handler=JWTHandler(settings),
        flow=build_gateway_settings(settings).flow,
        broadcast_policy=policy,
    )
    context = CapabilityContext(connection_id=str(cid))
    payload = {"player_name": "Alice", "message": "你好"}

    await business._handle_chat_submit("host.chat.submit", payload, context)  # noqa: SLF001
    await policy.update(lambda state: BroadcastState(all=False, players=["alice"]))
    await business._handle_chat_submit("host.chat.submit", payload, context)  # noqa: SLF001

    assert not isinstance(app.submits[0]["sink"], BroadcastSink)
    assert isinstance(app.submits[1]["sink"], BroadcastSink)


@pytest.mark.asyncio
async def test_wrapped_delivery_still_streams_to_the_requester() -> None:
    sender = RecordingSender()
    delivery = TextDelivery(
        player_name="Alice", conversation_id="c-1", tellraw=sender
    )
    inner = InnerSink()

    async def forward(event: object) -> None:
        await inner(event)
        await delivery(event)  # type: ignore[arg-type]

    sink = BroadcastSink(
        forward,
        player_name="Alice",
        question="q",
        sender=RecordingSender(),
        info_color="§b",
        agent_color="§a",
        mode="all",
    )
    delta = TextDelta(
        player_name="Alice", conversation_id="c-1", response_id="r-1", text="答案。"
    )
    await sink(delta)

    assert [call[0] for call in sender.calls] == ["答案。"]
