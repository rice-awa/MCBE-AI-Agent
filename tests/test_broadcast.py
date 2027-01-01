"""通过 SDK 生成的 tellraw 核对世界范围、消息类型与投递次数。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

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
    ThinkingDelta,
    ToolStatus,
)
from services.auth.jwt_handler import JWTHandler
from services.gateway.broadcast import (
    BroadcastFile,
    BroadcastPolicy,
    BroadcastState,
    BroadcastStateWriteError,
)
from services.gateway.command_handlers import HostCommandHandlers
from services.gateway.delivery import TextDelivery
from services.gateway.events import EventBusRegistry
from services.gateway.hook import HostConnectionHook
from services.gateway.session_store import HostSessionStore
from services.gateway.settings_map import build_gateway_settings

WORLD = str(uuid4())
OTHER = str(uuid4())


class FakeAgentApp:
    def __init__(self, world_id: str | None = WORLD) -> None:
        self.world_id = world_id
        self.submits: list[dict[str, object]] = []
        self.result = SubmitResult.ok("resp-1")

    def world_id_nowait(self, connection_id: UUID) -> str | None:
        return self.world_id

    def submit(self, **kwargs: object) -> SubmitResult:
        self.submits.append(kwargs)
        return self.result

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


@pytest.mark.asyncio
async def test_world_policies_persist_without_crossing_saves(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    assert policy.state_for(WORLD) == BroadcastState()
    assert not policy.is_broadcast(WORLD, "Alice")
    await asyncio.gather(
        policy.update(WORLD, lambda _: BroadcastState(all=True)),
        policy.update(OTHER, lambda _: BroadcastState(players=["Alice"])),
    )
    raw = json.loads(policy.store.path.read_text(encoding="utf-8"))
    assert raw == {
        "worlds": {
            WORLD: {"all": True, "players": []},
            OTHER: {"all": False, "players": ["Alice"]},
        }
    }
    reloaded = _policy(tmp_path)
    assert reloaded.is_broadcast(WORLD, "Bob")
    assert not reloaded.is_broadcast(WORLD, "")
    assert not reloaded.is_broadcast(None, "Alice")
    assert reloaded.is_broadcast(OTHER, "ALICE")
    assert not reloaded.is_broadcast(OTHER, "Bob")
    await reloaded.update(WORLD, lambda _: BroadcastState())
    assert _policy(tmp_path).is_broadcast(OTHER, "Alice")


@pytest.mark.parametrize("data", ["{not json", '{"all":true,"players":["Alice"]}'])
def test_corrupt_and_global_policy_never_share_chat(tmp_path: Path, data: str) -> None:
    (tmp_path / "broadcast.json").write_text(data, encoding="utf-8")
    assert not _policy(tmp_path).is_broadcast(WORLD, "Alice")


@pytest.mark.asyncio
async def test_failed_write_keeps_memory_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = _policy(tmp_path)
    await policy.update(WORLD, lambda state: BroadcastState(all=True, players=[]))

    def boom(state: BroadcastFile) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(policy.store, "save", boom)

    with pytest.raises(BroadcastStateWriteError):
        await policy.update(WORLD, lambda state: BroadcastState())

    assert policy.state_for(WORLD) == BroadcastState(all=True, players=[])
    # 磁盘上仍是上次成功写入的内容。
    assert _policy(tmp_path).state_for(WORLD).all is True


@pytest.mark.asyncio
async def test_concurrent_updates_do_not_lose_entries(tmp_path: Path) -> None:
    policy = _policy(tmp_path)

    async def add(name: str) -> None:
        await policy.update(
            WORLD, lambda state: BroadcastState(all=state.all, players=[*state.players, name])
        )

    await asyncio.gather(add("Alice"), add("Bob"), add("Carol"))

    assert policy.state_for(WORLD).players == ["Alice", "Bob", "Carol"]


# ---------------------------------------------------------------------------
# 管理员
# ---------------------------------------------------------------------------


def test_auth_admins_validator_trims_and_rejects_blanks() -> None:
    settings = Settings.model_validate({"auth": {"admins": [" Alice ", "alice", "Bob"]}})
    assert settings.auth.admins == ["Alice", "Bob"]

    with pytest.raises(ValueError):
        Settings.model_validate({"auth": {"admins": ["Alice", "  "]}})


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
        settings=settings,
        jwt_handler=JWTHandler(settings),
        sessions=sessions,
        buses=buses,
        agent_app=app,
        flow=_flow(settings),
        broadcast_policy=policy,
    )
    hook = HostConnectionHook(
        settings=settings,
        sessions=sessions,
        buses=buses,
        handlers=handlers,
        agent_app=app,
        snapshots=None,  # type: ignore[arg-type]
        flow=_flow(settings),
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
    await policy.update(WORLD, lambda state: original)

    assert "#broadcast on" in await send("Alice", "#help broadcast")
    for message in (
        "#help",
        "#help broadcast",
        "#broadcast",
        "#broadcast status",
        "#broadcast on",
        "#broadcast reset",
    ):
        output = await send("Bob", message)
        assert output and "PrivateName" not in output and "#broadcast on" not in output
        assert "全员=" not in output
        if message.startswith("#broadcast"):
            assert "无权限" in output
        assert policy.state_for(WORLD) == original


@pytest.mark.asyncio
async def test_admin_toggles_all_scope(tmp_path: Path) -> None:
    settings = _settings(admins=["alice"])
    policy = _policy(tmp_path)
    send = _prepared(settings, policy)

    assert (await send("Alice", "#broadcast on")).count("tellraw @a ") == 1
    assert "tellraw @a " not in await send("Alice", "#broadcast on")
    assert policy.state_for(WORLD).all is True
    assert _policy(tmp_path).state_for(WORLD).all is True
    await send("Alice", "#broadcast off")
    assert policy.state_for(WORLD).all is False
    assert _policy(tmp_path).state_for(WORLD).all is False


@pytest.mark.asyncio
async def test_admin_manages_player_list_idempotently(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    send = _prepared(_settings(dev_mode=True), policy)

    await send("Alice", '#broadcast player "Bob Jr" on')
    await send("Alice", '#broadcast player "bob jr" on')
    await send("Alice", "#broadcast player Steve on")
    assert policy.state_for(WORLD).players == ["Bob Jr", "Steve"]
    assert policy.is_broadcast(WORLD, "BOB JR")

    await send("Alice", "#broadcast on")
    reply = await send("Alice", '#broadcast player "BOB JR" off')
    assert "该玩家的问答仍会广播" in reply
    assert policy.state_for(WORLD) == BroadcastState(all=True, players=["Steve"])
    assert policy.is_broadcast(WORLD, "Bob Jr")
    await send("Alice", "#broadcast off")
    assert "仍会广播" not in await send("Alice", "#broadcast player Steve off")


@pytest.mark.asyncio
async def test_invalid_input_replies_usage_and_keeps_state(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    send = _prepared(_settings(dev_mode=True), policy)
    original = BroadcastState(all=True, players=["Alice"])
    await policy.update(WORLD, lambda state: original)

    for content in (
        "",
        "world reset",
        "all off",
        "global reset",
        "global",
        "on now",
        "player Bob",
        "player on",
        "player Bob Jr on",
        'player "" on',
        'player "Bob Jr on',
        'player Bob" on',
        "status extra",
        "reset extra",
        "player Bob on extra",
    ):
        output = await send("Alice", f"#broadcast {content}")
        assert "#broadcast" in output, content
        assert policy.state_for(WORLD) == original, content
    assert _policy(tmp_path).state_for(WORLD) == original


@pytest.mark.asyncio
async def test_status_list_and_reset(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    send = _prepared(_settings(dev_mode=True), policy)
    await policy.update(WORLD, lambda state: BroadcastState(all=True, players=["Alice", "Bob"]))

    output = await send("Alice", "#broadcast status")
    assert "全员=开启" in output
    assert "Alice、Bob" in output

    await send("Alice", "#broadcast reset")
    assert policy.state_for(WORLD) == _policy(tmp_path).state_for(WORLD) == BroadcastState()


@pytest.mark.asyncio
async def test_write_failure_reports_error_and_keeps_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(dev_mode=True)
    policy = _policy(tmp_path)
    send = _prepared(settings, policy)

    def boom(state: BroadcastFile) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(policy.store, "save", boom)

    assert "保存失败" in await send("Alice", "#broadcast on")
    assert policy.state_for(WORLD) == BroadcastState()


# ---------------------------------------------------------------------------
# 两条聊天路径：用真实 SDK 输出核对收件人、顺序和次数。
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_streams_public_text_once_but_keeps_tools_private(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    app = FakeAgentApp()
    recorder = _State()
    send = _prepared(_settings(dev_mode=True), policy, agent_app=app, recorder=recorder)
    await send("Alice", "#broadcast on")
    assert "Secret" not in await send("Alice", "@ai #login Secret")
    output = await send("Alice", "@ai 帮我造房子")
    assert output.startswith("tellraw @a ") and "问 AI" in output and "帮我造房子" in output
    assert "@ai" not in output and len(app.submits) == 1
    assert output.count("帮我造房子") == 1
    sink = app.submits[0]["sink"]
    assert callable(sink)
    assert "已关闭" in await send("Alice", "#broadcast off")
    recorder.sent.clear()
    await sink(TextDelta("Alice", "c-1", "r-1", "先找块空地"))
    await sink(ToolStatus("Alice", "c-1", "r-1", "run_command", "started", "private-args"))
    assert "先找块空地" in recorder.lines()[0]
    await sink(ThinkingDelta("Alice", "c-1", "r-1", "思考。"))
    await sink(Notice("Alice", "c-1", "r-1", "压缩中"))
    await sink(TextDelta("Alice", "c-1", "r-1", "建好了。"))
    assert "建好了。" in recorder.lines()[-1]
    await sink(_completed("建好了。"))
    lines = recorder.lines()
    public = [line for line in lines if line.startswith("tellraw @a ")]
    assert len(public) == 2 and all("→" in line and "Alice" in line for line in public)
    assert sum("建好了。" in line for line in lines) == 1
    assert sum("先找块空地" in line for line in lines) == 1
    for text in ("private-args", "run_command", "思考。", "压缩中"):
        assert any(text in line and "Alice" in line for line in lines)
        assert all(text not in line for line in public)


@pytest.mark.asyncio
async def test_broadcast_prefix_only_starts_each_reply() -> None:
    messages: list[str] = []

    async def broadcast(text: str, color: str) -> None:
        assert color == "§a"
        messages.append(text)

    sink = TextDelivery(player_name="Alice", conversation_id="c-1", broadcast=broadcast)
    chunks = ["目录结构：\n", "├── src/\n", "│   └── main.ts\n", "\n", "长" * 80, "。", "尾行"]
    for chunk in chunks:
        await sink(TextDelta("Alice", "c-1", "r-1", chunk))
    await sink(_completed("".join(chunks)))

    prefix = "AI §7→ §bAlice§7：§a"
    assert messages == [prefix + chunks[0], *chunks[1:]]
    sink.reset()
    await sink(_completed("下一轮"))
    assert messages[-1] == prefix + "下一轮"


@pytest.mark.asyncio
async def test_long_question_precedes_immediate_reply_and_final_only_text(tmp_path: Path) -> None:
    app = FakeAgentApp()
    recorder = _State()
    send = _prepared(_settings(dev_mode=True), _policy(tmp_path), agent_app=app, recorder=recorder)
    await send("Alice", "#broadcast on")
    question = "木屋🌲" * 120 + "提问结束"
    asking = asyncio.ensure_future(send("Alice", f"AI {question}"))
    await asyncio.sleep(0)
    sink = app.submits[0]["sink"]
    assert callable(sink)
    await sink(TextDelta("Alice", "c-1", "r-1", "开始建造。"))
    await asking
    await sink(ToolStatus("Alice", "c-1", "r-1", "build", "started"))
    await sink(_completed("完工"))
    lines = [line for line in recorder.lines() if line.startswith("tellraw @a ")]
    assert len(lines) > 3 and all(len(line.encode()) <= 400 for line in lines)
    assert "提问结束" in lines[-3] and "开始建造。" in lines[-2] and "完工" in lines[-1]
    assert "".join(lines).count("🌲") == 120


@pytest.mark.asyncio
async def test_world_scope_unresolved_identity_and_rejections(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    app = FakeAgentApp(OTHER)
    recorder = _State()
    send = _prepared(_settings(dev_mode=True), policy, agent_app=app, recorder=recorder)
    await policy.update(WORLD, lambda _: BroadcastState(all=True))
    assert "全员=关闭" in await send("Alice", "#broadcast status")
    assert not await send("Alice", "AI 其他世界")
    app.world_id = None
    assert "尚未就绪" in await send("Alice", "#broadcast on")
    assert not await send("Alice", "AI 未知世界")
    assert set(policy.worlds) == {WORLD}
    for call in app.submits:
        sink = call["sink"]
        assert callable(sink)
        await sink(_completed("私人回答"))
    assert len(recorder.lines()) == 2
    assert all("Alice" in line and "@a" not in line for line in recorder.lines())
    app.world_id = WORLD
    app.result = SubmitResult.busy()
    rejected = await send("Alice", "AI 不能公开")
    assert "稍候" in rejected and "@a" not in rejected and "不能公开" not in rejected


@pytest.mark.asyncio
async def test_ddui_shares_only_listed_chat_and_keeps_errors_private(tmp_path: Path) -> None:
    from mcbe_ws_sdk import CapabilityContext

    from services.gateway.business import HostBusiness

    settings = _settings(dev_mode=True)
    settings.storage.tokens_file = tmp_path / "tokens.json"
    policy = _policy(tmp_path)
    app = FakeAgentApp()
    recorder = _State()
    sessions = HostSessionStore(dev_mode=True)
    cid = recorder.state.id
    sessions.create(cid)
    buses = EventBusRegistry()
    events = buses.get_or_create(cid).subscribe()
    business = HostBusiness(
        registry=SimpleNamespace(),  # type: ignore[arg-type]
        streams=SimpleNamespace(),  # type: ignore[arg-type]
        manager=SimpleNamespace(get_connection=lambda _: recorder.state),  # type: ignore[arg-type]
        sessions=sessions,
        buses=buses,
        agent_app=app,
        settings=settings,
        jwt_handler=JWTHandler(settings),
        flow=_flow(settings),
        broadcast_policy=policy,
    )
    context = CapabilityContext(connection_id=str(cid))
    await policy.update(WORLD, lambda _: BroadcastState(players=["alice"]))
    for player in ("Bob", "Alice"):
        payload = {"player_name": player, "message": f"{player} 的问题"}
        await business._handle_chat_submit("host.chat.submit", payload, context)
    first, second = (call["sink"] for call in app.submits)
    assert callable(first) and callable(second)
    assert len(recorder.lines()) == 1 and "Alice 的问题" in recorder.lines()[0]
    await first(RunFailed("Bob", "c-1", "r-2", "TIMEOUT", "私人错误"))
    await second(_completed("公开回答"))
    assert (await anext(events))["type"] == "text.failed"
    done = await anext(events)
    assert done["type"] == "text.done" and done["text"] == "公开回答"
    lines = recorder.lines()
    assert len(lines) == 3 and "Bob" in lines[1] and "私人错误" in lines[1]
    assert lines[2].startswith("tellraw @a ") and "公开回答" in lines[2]
    await second(RunFailed("Alice", "c-1", "r-3", "TIMEOUT", "超时详情"))
    assert "超时详情" in recorder.lines()[-1] and "@a" not in recorder.lines()[-1]
    buses.close(cid)


async def test_broadcast_rechecks_grant_after_waiting_for_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _settings(admins=["Alice"])
    settings.permissions.file = str(tmp_path / "permissions.json")
    policy = _policy(tmp_path)
    send = _prepared(settings, policy)
    await send("Alice", "#perms world user Bob set mcai.broadcast true")
    assert "#broadcast on" in await send("Bob", "#help broadcast")
    waiting = asyncio.Event()
    update = policy.update

    async def mark_waiting(world_id: str, mutate: Callable[[BroadcastState], BroadcastState]):
        waiting.set()
        return await update(world_id, mutate)

    monkeypatch.setattr(policy, "update", mark_waiting)
    async with policy._lock:
        task = asyncio.create_task(send("Bob", "#broadcast on"))
        await asyncio.wait_for(waiting.wait(), 2)
        await send("Alice", "#perms world user Bob reset")
    assert "无权限" in await task
    assert not policy.store.path.exists() and not policy.worlds


async def test_permission_replies_and_model_failures_never_broadcast(tmp_path: Path) -> None:
    settings = _settings(admins=["Alice"])
    settings.permissions.file = str(tmp_path / "permissions.json")
    policy = _policy(tmp_path)
    await policy.update(WORLD, lambda _: BroadcastState(all=True))
    recorder = _State()
    app = FakeAgentApp()
    send = _prepared(settings, policy, agent_app=app, recorder=recorder)
    for sender, command in (
        ("Alice", "#perms user Steve role builder"),
        ("Alice", "#perms tree"),
        ("Bob", "#perms user Bob role developer"),
    ):
        reply = await send(sender, command)
        assert reply and all(line.startswith(f"tellraw {sender} ") for line in recorder.lines())
    assert not app.submits
    app.result = SubmitResult.rejected("MODEL_PERMISSION_DENIED")
    reply = await send("Bob", "AI private")
    assert "模型切换权限" in reply and "@a" not in reply and "private" not in reply
    app.result = SubmitResult.ok("resp-1")
    assert "@a" in await send("Bob", "AI question")
    sink = app.submits[-1]["sink"]
    assert callable(sink)
    await sink(RunFailed("Bob", "c-1", "resp-1", "MODEL_PERMISSION_DENIED", "选模失权"))
    assert recorder.lines()[-1].startswith("tellraw Bob ") and "选模失权" in recorder.lines()[-1]
    assert all("选模失权" not in line for line in recorder.lines() if "@a" in line)
