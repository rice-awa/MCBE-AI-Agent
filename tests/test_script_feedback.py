"""脚本延迟故障：真实 Agent 请求、连接归属、预算、主动诊断与隐私边界。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from config.settings import Settings
from services.agent.agent_core import build_agent, run_agent
from services.agent.application import AgentApplication
from services.agent.context import estimate_text_tokens
from services.agent.contracts import (
    DynamicCodeOutcome,
    DynamicCodeStatus,
    PlayerSnapshotOutcome,
    SnapshotBinding,
    SnapshotStatus,
    WorldBinding,
)
from services.agent.history import ConversationStore
from services.agent.reminders import Reminder, build_reminder_text, render_fault_tokens
from services.agent.script_feedback import ScriptInbox, ScriptRegistry
from services.agent.tools import AgentDeps, ToolManager
from services.agent.wiki import UnavailableWikiGateway

ROOT = Path(__file__).resolve().parents[1]
GUARDS = "MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json"


def fault(execution: str = "e1", instance: str = "i1", **extra: Any) -> dict[str, Any]:
    return {
        "target": "schedule", "deployment_id": "court", "execution_id": execution,
        "instance_id": instance, "seq": 1, "phase": "interval", "schedule_key": "ball",
        "tick": 42, "error": {"name": "TypeError", "message": "落点无效", "frames": [{"line": 3}]},
        "faulted_task_stopped": True, "occurrences": 1,
    } | extra


@pytest.mark.parametrize("marker", ["#login ", "#LOGIN=", "#登录 ", "#登录：", "#login＝", "＃登录 "])
def test_fault_summary_hides_login_arguments(marker: str) -> None:
    registry = ScriptRegistry()
    connection = uuid4()
    entry = registry.begin(connection, "Alex", "turn", "schedule", "court", "e1")
    assert entry is not None
    registry.confirm(entry, {"target": "schedule", "deployment_id": "court",
                             "execution_id": "e1", "instance_id": "i1"})
    error = {"name": "Error", "message": f"失败 @ai {marker}abc@ai tail"}
    assert registry.receive(connection, fault(error=error))
    item = registry.pending(connection, "Alex")[0]
    assert item.payload["message"] == "失败 @ai [REDACTED]"
    assert "abc@ai" not in item.summary()
    assert "abc@ai" not in str(item.audit_fields())


def test_child_fault_before_receipt_and_foreign_owner() -> None:
    registry = ScriptRegistry()
    connection = uuid4()
    entry = registry.begin(connection, "Alex", "turn", "schedule", "court", "e1")
    assert registry.receive(connection, fault())
    assert not registry.pending(connection, "Alex")
    registry.confirm(entry, {"target": "schedule", "deployment_id": "court", "execution_id": "e1",
                             "instance_id": "i1", "state": "running"})
    assert not registry.pending(connection, "Bob")
    assert not registry.receive(uuid4(), fault())
    assert not registry.receive(connection, fault(instance="unknown"))
    assert registry.pending(connection, "Alex")[0].payload["line"] == 3


@pytest.mark.asyncio
async def test_feedback_real_request(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[tuple[Any, ...]] = []
    monkeypatch.setattr("services.agent.script_feedback.record_step_event", lambda *args: events.append(args))
    registry = ScriptRegistry()
    connection = uuid4()
    entry = registry.begin(connection, "Alex", "turn", "schedule", "court", "e1",
                           conversation="c-1")
    registry.confirm(entry, {"target": "schedule", "deployment_id": "court", "execution_id": "e1", "instance_id": "i1"})
    requests: list[str] = []

    async def stream(messages: list[Any], info: Any) -> Any:
        requests.append(str(messages))
        if len(requests) == 1:
            assert registry.receive(connection, fault(phase="event", stage="cleanup", attempts=8))
        if len(requests) < 3:
            yield {0: DeltaToolCall(name="get_player_snapshot", json_args="{}", tool_call_id=f"call-{len(requests)}")}
            return
        yield "ok"

    settings = Settings.model_validate({"providers": {"default": "main", "main": {
        "protocol": "openai-chat-completions", "model": "test-model"}}})
    agent = build_agent(settings, instructions="助手", tools=ToolManager.from_settings(settings.agent))
    deps = AgentDeps(connection_id=connection, player_name="Alex", snapshots=SnapshotBinding(),
        world=WorldBinding(), wiki=UnavailableWikiGateway(), reminder_text="已取消",
        script_inbox=ScriptInbox(registry, connection, "Alex", "consumer", 1500,
                                 conversation="c-1"))
    outcome = await run_agent(agent, model=FunctionModel(stream_function=stream), model_settings=None,
        prompt="检查", history=[], deps=deps, settings=settings, sink=None)
    assert outcome.success, outcome
    assert ["落点无效" in request for request in requests] == [False, True, False]
    assert '"stage":"cleanup"' in requests[1] and '"attempts":8' in requests[1]
    assert "落点无效" not in str(outcome.messages)
    assert [event[2]["status"] for event in events] == ["received", "claimed", "delivered"]


@pytest.mark.parametrize("source", ["unsubscribe", "terminal_query", "lost_notification", "list_first"])
async def test_cleanup_after_unsubscribe_reaches_original_model(tmp_path: Path, source: str) -> None:
    from test_dynamic_js_gateway import FakeBridge, _gateway, _settings

    connection, world = uuid4(), str(uuid4())
    settings = _settings(tmp_path)
    bridge = FakeBridge()
    gateway = _gateway(bridge, tmp_path)
    registry = gateway.scripts
    notified: list[str] = []
    gateway.set_fault_listener(
        lambda cid, player: notified.append(player),
        access=lambda cid, player, conversation: player == "Admin" and conversation == "c",
    )
    queries: list[str] = []
    unsubscribing, release_receipt = asyncio.Event(), asyncio.Event()
    runtime = {"target": "subscription", "key": "demo", "instance_id": "old"}
    signal = "world.afterEvents.itemUse"
    cleanup = {
        "seq": 2, "phase": "event", "signal": signal, "stage": "cleanup", "attempts": 8,
        "tick": 42, "occurrences": 1, "faulted_task_stopped": False,
        "error": {"name": "Error", "message": "unbind permanently failed"},
    }

    ordinary = {k: v for k, v in cleanup.items() if k not in ("stage", "attempts")}

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "eval_subscribe":
            runtime["execution_id"] = params["execution_id"]
            return {"result": {"ok": True, "runtime": dict(runtime, state="waiting_event")}}
        if method == "eval_unsubscribe":
            if source == "list_first":
                unsubscribing.set()
                await release_receipt.wait()
            return {"result": {"ok": True, "removed": True, "owner": "player:Admin", "key": "demo",
                               "stopped_execution_id": runtime["execution_id"]}}
        assert method == "eval_registry" and params["player"] == "Admin"
        if "execution_id" not in params:
            return {"result": {"ok": True, "entries": [], "size": 0}}
        queries.append(params["execution_id"])
        errors = [{**runtime, **cleanup}]
        if source in ("lost_notification", "list_first") and len(queries) == 1:
            # 已停止分发，但引擎仍在重试解绑；普通回调错误不能补给模型。
            errors = [{**runtime, **ordinary, "seq": 1}]
        return {"result": {"ok": True, "instances": [dict(runtime, state="stopped")],
                           "errors": errors}}

    bridge.handler = handler
    inbox = await gateway.script_inbox(connection, world, "Admin", "turn", 1500, conversation_id="c")
    result = await gateway.subscribe(connection, "Admin", key="demo", signal=signal,
                                     code="return 1", temporary=True, request_id="turn")
    assert result.status is DynamicCodeStatus.EXECUTED
    if source == "list_first":
        # 退订回执尚在途中，列表已先查到 stopped，但解绑仍在重试。
        pending = asyncio.create_task(gateway.unsubscribe(connection, "Admin", key="demo"))
        try:
            await asyncio.wait_for(unsubscribing.wait(), 2)
            listed = await gateway.list_subscriptions(connection, "Admin", conversation_id="c")
            assert listed.status is DynamicCodeStatus.EXECUTED
            assert queries == [runtime["execution_id"]]
            original, = registry.owned(connection, "Admin")
            assert original.superseded and not original.errors
            expires = original.expires
        finally:
            release_receipt.set()
            stopped = await pending
        assert stopped.status is DynamicCodeStatus.EXECUTED
        assert original.expires == expires
        inbox = await gateway.script_inbox(
            connection, world, "Admin", "next", 1500, conversation_id="c",
        )
        assert queries == [runtime["execution_id"]] * 2
    elif source == "terminal_query":
        await gateway.reconcile_faults(connection, world, "Admin", "c")
    else:
        stopped = await gateway.unsubscribe(connection, "Admin", key="demo")
        assert stopped.status is DynamicCodeStatus.EXECUTED
    if source == "lost_notification":
        for _ in range(2):
            listed = await gateway.list_subscriptions(connection, "Admin", conversation_id="c")
            assert listed.status is DynamicCodeStatus.EXECUTED
            assert listed.data and "errors" not in listed.data
        assert not queries  # 列表只查活跃实例，不消耗恢复和自然轮次的解绑补查额度。
        gateway.disconnect(connection)
        connection = uuid4()
        await gateway.reconcile_faults(connection, str(uuid4()), "Admin", "c")
        await gateway.reconcile_faults(connection, world, "Admin", "other")
        assert not queries
        await gateway.reconcile_faults(connection, world, "Admin", "c")
        assert queries == [runtime["execution_id"]]
        assert not registry.claimable(connection, "Admin", "c")
        inbox = await gateway.script_inbox(
            connection, world, "Admin", "next", 1500, conversation_id="c",
        )
        await gateway.reconcile_faults(connection, world, "Admin", "c")
        assert queries == [runtime["execution_id"]] * 2
    assert not registry.records_for(connection, "Admin", "c")
    new = registry.begin(connection, "Admin", "new", "subscription", "demo", "new-e", conversation="c")
    assert new and registry.confirm(new, dict(runtime, execution_id="new-e", instance_id="new"))
    packet = {**runtime, **cleanup}
    assert not gateway.receive_runtime_error(uuid4(), packet)
    assert not gateway.receive_runtime_error(connection, dict(packet, instance_id="foreign"))
    assert not gateway.receive_runtime_error(connection, dict(packet, execution_id="foreign"))
    assert not gateway.receive_runtime_error(connection, {**runtime, **ordinary, "seq": 1})
    if source == "unsubscribe":
        assert gateway.receive_runtime_error(connection, packet)
    assert not registry.claimable(connection, "Bob", "c")
    assert not registry.claimable(connection, "Admin", "other")
    assert not notified and not registry.diagnosis_due(connection, "Admin", "c")
    assert not registry.claimable(connection, "Admin", "c", origin_request="turn")
    assert registry.records_for(connection, "Admin", "c") == [new] and not new.errors
    requests: list[str] = []

    async def stream(messages: list[Any], info: Any) -> Any:
        requests.append(str(messages))
        yield "ok"

    agent = build_agent(settings, instructions="助手", tools=ToolManager.from_settings(settings.agent))
    deps = AgentDeps(connection_id=connection, player_name="Admin", snapshots=SnapshotBinding(),
                     world=WorldBinding(), wiki=UnavailableWikiGateway(), script_inbox=inbox)
    outcome = await run_agent(agent, model=FunctionModel(stream_function=stream), model_settings=None,
                              prompt="检查", history=[], deps=deps, settings=settings, sink=None)
    assert outcome.success and len(requests) == 1
    assert '"stage":"cleanup"' in requests[0] and '"attempts":8' in requests[0]
    assert '"instance_id":"old"' in requests[0] and "unbind permanently failed" in requests[0]
    assert not registry.claimable(connection, "Admin", "c")
    assert "unbind permanently failed" not in str(outcome.messages)


async def test_unsubscribe_backfill_is_bounded_without_faults(tmp_path: Path) -> None:
    from test_dynamic_js_gateway import FakeBridge, _gateway

    connection, world = uuid4(), str(uuid4())
    bridge = FakeBridge()
    gateway = _gateway(bridge, tmp_path)
    gateway.scripts.bind(connection, world)
    queries: list[str] = []

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "eval_unsubscribe":
            return {"result": {"ok": True, **params, "removed": True,
                               "stopped_execution_id": params["key"]}}
        assert method == "eval_registry"
        queries.append(params["execution_id"])
        return {"result": {"ok": True, "instances": [], "errors": []}}

    bridge.handler = handler
    keys = [f"sub-{i}" for i in range(5)]
    for key in keys:
        record = gateway.scripts.begin(connection, "Admin", "turn", "subscription", key, key,
                                       conversation="c")
        assert record and gateway.scripts.confirm(record, {
            "target": "subscription", "key": key, "execution_id": key, "instance_id": key,
        })
        stopped = await gateway.unsubscribe(connection, "Admin", key=key)
        assert stopped.status is DynamicCodeStatus.EXECUTED

    for attempt in range(5):
        before = len(queries)
        await gateway.reconcile_faults(connection, world, "Admin", "c")
        assert len(queries) - before <= 4
        if attempt in (0, 1):
            # 同一回执迟到或重复到达，不重置已用或已耗尽的补查额度。
            repeated = await gateway.unsubscribe(connection, "Admin", key=queries[0])
            assert repeated.status is DynamicCodeStatus.EXECUTED
    assert sorted(queries) == sorted(keys * 2)


# ---------------------------------------------------------------------------
# A：主动诊断（有界、无工具、不写历史）
# ---------------------------------------------------------------------------


class _Snapshots:
    async def fetch_player_snapshot(
        self, connection_id: Any, player_name: str
    ) -> PlayerSnapshotOutcome:
        return PlayerSnapshotOutcome(
            status=SnapshotStatus.OK, target=player_name, data={}, message=""
        )


class _Collector:
    def __init__(self) -> None:
        self.events: list[Any] = []
        self.condition = asyncio.Condition()
        self.terminals: list[Any] = []

    async def __call__(self, event: Any) -> None:
        async with self.condition:
            self.events.append(event)
            if type(event).__name__ in {"RunCompleted", "RunFailed"}:
                self.terminals.append(event)
            self.condition.notify_all()

    async def wait_terminal(self, timeout: float = 5.0) -> Any:
        async with self.condition:
            await asyncio.wait_for(
                self.condition.wait_for(lambda: bool(self.terminals)), timeout
            )
        return self.terminals[0]


def _admin_settings(tmp_path: Path, **overrides: Any) -> Settings:
    dynamic: dict[str, Any] = {
        "enabled": True,
        "guards_file": str(ROOT / GUARDS),
        "audit_file": str(tmp_path / "audit" / "dynamic_js.jsonl"),
        "fault_feedback": {"cooldown_seconds": 0},
    }
    dynamic.update(overrides)
    (tmp_path / "audit").mkdir(exist_ok=True)
    return Settings.model_validate({
        "providers": {"default": "main", "main": {
            "protocol": "openai-chat-completions", "model": "test-model"}},
        "auth": {"admins": ["Alex"]},
        "storage": {"conversations_dir": str(tmp_path / "conversations")},
        "agent": {"dynamic_js": dynamic},
    })


def _confirmed(registry: ScriptRegistry, connection: Any, conversation: str) -> None:
    entry = registry.begin(connection, "Alex", "turn", "schedule", "court", "e1",
                           conversation=conversation)
    assert entry is not None
    assert registry.confirm(entry, {"target": "schedule", "deployment_id": "court",
                                    "execution_id": "e1", "instance_id": "i1"})


class _GatewayStub:
    """账本入口的替身：主动诊断按真实额度与认领语义运行，不打 bridge。"""

    def __init__(self, registry: ScriptRegistry) -> None:
        self.scripts = registry
        self.diagnoses = 0

    def disconnect(self, connection_id):
        self.scripts.disconnect(connection_id)

    async def script_inbox(self, connection_id, world_id, player_name, request_id, budget,
                           *, conversation_id=""):
        return ScriptInbox(self.scripts, connection_id, player_name, request_id, budget,
                           conversation=conversation_id)

    def fault_diagnosis_due(self, connection_id, player_name, conversation_id):
        return self.scripts.diagnosis_due(connection_id, player_name, conversation_id)

    async def start_fault_diagnosis(self, connection_id, world_id, player_name,
                                    conversation_id, request_id, budget):
        record = self.scripts.take_diagnosis(connection_id, player_name, conversation_id)
        if record is None:
            return None
        self.diagnoses += 1
        return ScriptInbox(self.scripts, connection_id, player_name, request_id, budget,
                           conversation=conversation_id, origin_request=record.request)

    async def cleanup(self, player_name, request_id):
        return DynamicCodeOutcome(status=DynamicCodeStatus.EXECUTED)


def _answer_app(tmp_path: Path, registry: ScriptRegistry, gateway: _GatewayStub,
                seen: list[str], answer: str) -> AgentApplication:
    def stream(messages: Any, info: Any):
        seen.append(str(messages))

        async def gen():
            yield answer

        return gen()

    app = AgentApplication(
        _admin_settings(tmp_path), _Snapshots(),
        dynamic_code=gateway,  # type: ignore[arg-type]
        model_factory=lambda config: FunctionModel(stream_function=stream),
    )
    app.bind_fault_support(
        access=lambda connection, player, conversation: True,
        sink=lambda connection, player, conversation: _Collector(),
    )
    return app


async def _wait_until(predicate, timeout: float = 5.0) -> None:
    """有界等待真实异步屏障，不用固定 sleep 断言时序。"""

    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


@pytest.mark.asyncio
async def test_diagnosis_runs_once_without_player_message(tmp_path: Path) -> None:
    """回复后到达的故障：玩家不再说话，也补一次无工具诊断并只通知发布者。"""

    registry = ScriptRegistry()
    gateway = _GatewayStub(registry)
    seen: list[str] = []
    app = _answer_app(tmp_path, registry, gateway, seen, "球已停")
    connection = uuid4()
    app._active[(connection, "Alex")] = "c-1"
    app._world_ids[connection] = "w-1"
    collector = _Collector()
    try:
        app.submit(connection_id=connection, player_name="Alex",
                   conversation_id="c-1", text="让球来回弹", sink=collector)
        assert "RunCompleted" in type(await collector.wait_terminal()).__name__

        _confirmed(registry, connection, "c-1")
        assert registry.receive(connection, fault())
        app.notify_script_fault(connection, "Alex")
        await _wait_until(lambda: not registry.pending(connection, "Alex"))
        assert gateway.diagnoses == 1
        # 诊断请求禁用全部工具，并把渲染后的故障正文放进实际模型输入。
        assert "落点无效" in seen[-1]
        assert '<pyai:data kind="mcbe.script_fault">' in seen[-1]

        # 每个原发布请求只有一次额外调用；重复信号不会再起请求。
        app.notify_script_fault(connection, "Alex")
        await asyncio.sleep(0.05)
        assert gateway.diagnoses == 1
        # 诊断不写玩家 JSONL：历史仍只有原请求那一轮。
        entries = ConversationStore(app._settings.storage.conversations_dir).list("Alex")
        assert [entry["message_count"] for entry in entries] == [1]
    finally:
        await app.shutdown()


@pytest.mark.parametrize("active", [False, True])
@pytest.mark.parametrize("action", ["stop", "respond", "switch", "disconnect"])
async def test_natural_stop_releases_only_unconsumed(tmp_path, active, action):
    from pydantic_ai.models.function import DeltaToolCall

    after_response = action == "respond"
    reg, cid = ScriptRegistry(), uuid4()
    gateway = _GatewayStub(reg)
    settings = _admin_settings(tmp_path, fault_feedback={"enabled": active})
    entered = asyncio.Event()
    seen = []

    async def stream(messages, info):
        seen.append("落点无效" in str(messages))
        if after_response and len(seen) == 1:
            yield {0: DeltaToolCall(name="get_player_snapshot", json_args="{}", tool_call_id="one")}
            return
        if not entered.is_set():
            entered.set()
            await asyncio.Event().wait()
        yield "好"

    app = AgentApplication(settings, _Snapshots(), dynamic_code=gateway,
                           model_factory=lambda cfg: FunctionModel(stream_function=stream))
    app.bind_fault_support(access=lambda *args: True, sink=lambda *args: _Collector())
    try:
        c = await app.ensure_session(cid, "Alex")
        app._world_ids[cid] = "world"
        reg.bind(cid, "world")
        _confirmed(reg, cid, c)
        reg.receive(cid, fault())
        first = reg.pending(cid, "Alex")[0]
        for n in range(3):
            sink = _Collector()
            app.submit(connection_id=cid, player_name="Alex", conversation_id=c, text="查询", sink=sink)
            if not n:
                app.notify_script_fault(cid, "Alex")
                assert ((cid, "Alex") in app._fault_deferred) == active
                await asyncio.wait_for(entered.wait(), 5)
                if action in ("switch", "disconnect"):
                    if action == "switch":
                        await app.cancel_player(cid, "Alex")
                    else:
                        await app.cancel_connection(cid)
                        cid = uuid4()
                        reg.bind(cid, "world")
                        app._world_ids[cid] = "world"
                    assert not reg.claimable(cid, "Alex", "other")
                    assert first.available() and reg.claimable(cid, "Alex", c) == [first]
                    continue
                assert app.request_stop(cid, "Alex")
            terminal = await sink.wait_terminal()
            assert type(terminal).__name__ == ("RunCompleted" if n else "RunFailed")
            await _wait_until(lambda cid=cid: not app._tasks.get((cid, "Alex")))
            if not n:
                assert first.available() == (not after_response)
        assert seen[0] and seen[-2:] == [not after_response, False]
        assert first.delivered and not gateway.diagnoses and not app._fault_tasks
    finally:
        await app.shutdown()


@pytest.mark.parametrize("tool,summary", [
    ("list_js_deployments", None),
    ("list_js_subscriptions", None),
    ("list_js_subscriptions", {"size": 0, "schedule_size": 1, "truncated": True}),
    ("list_js_subscriptions", {"size": 0, "schedule_size": 0}),
    ("list_js_subscriptions", {"size": None, "truncated": True}),
])
@pytest.mark.parametrize("replay", ["revoked", "other_world"])
async def test_list_history_private_once(tmp_path, monkeypatch, tool, summary, replay):
    import json

    from pydantic_ai.models.function import DeltaToolCall

    from services.agent.contracts import DynamicCodeBinding
    from services.gateway.server import HostGatewayServer

    cid, world = uuid4(), str(uuid4())
    seen, compact, pairs = [], [], []
    subscription = {
        "owner": "player:Alex", "signal": "world.afterEvents.entityItemPickup",
        "hits": 4, "filtered": 3, "successes": 1, "failures": 0,
    }
    settings = _admin_settings(tmp_path)
    settings.auth.admins = ["Owner"]
    settings.permissions.file = str(tmp_path / "permissions.json")
    settings.permissions.path.write_text('{"users":{"Alex":{"role":"developer"}}}')
    # 单项配置保留原工具名和回执，验证这两种历史仍能跨世界安全回放。
    settings.agent.enabled_tools = [tool]
    binding, snapshot = DynamicCodeBinding(), SnapshotBinding()

    async def stream(messages, info):
        seen.append(str(messages))
        pairs.append([part for message in messages for part in message.parts
                      if getattr(part, "tool_call_id", None) == "pair"])
        if len(seen) == 1:
            yield {0: DeltaToolCall(name=tool, json_args="{}", tool_call_id="pair")}
        else:
            yield "好"

    app = AgentApplication(settings, snapshot, dynamic_code=binding,
                           model_factory=lambda cfg: FunctionModel(stream_function=stream))
    server = HostGatewayServer(settings, None, app, snapshot, WorldBinding(), binding, permissions=app._permissions)
    server.sessions.create(cid)
    server.sessions.player(cid, "Alex").authenticated = True
    app._world_ids[cid] = world
    reg = server._dynamic_code.scripts
    reg.bind(cid, world)
    original = app._maybe_compact_history

    async def inspect(**kwargs):
        compact.append(str(kwargs["history"]))
        return await original(**kwargs)

    async def bridge(cid, method, params):
        if summary is not None:
            return {"result": {"ok": True, "owner": "player:Alex", "entries": [],
                               "schedules": [], **{k: v for k, v in summary.items() if v is not None}}}
        return {"result": {"ok": True, "instances": [], "deployments": [{"hits": 17}],
                           "entries": [{**subscription, "last_trigger_player": "Other"}]}}

    monkeypatch.setattr(server._v2, "request", bridge)
    monkeypatch.setattr(app, "_maybe_compact_history", inspect)
    try:
        c = await app.ensure_session(cid, "Alex")
        if tool == "list_js_deployments":
            entry = reg.begin(cid, "Alex", "turn", "world", "project", "e1", conversation=c)
            assert reg.confirm(entry, _world_fault("i1"), connection=cid)
            event = _world_fault("i1")
        else:
            _confirmed(reg, cid, c)
            event = fault()
        event["error"]["message"] = "PRIVATE_MARKER"
        assert reg.receive(cid, event)
        reg.pending(cid, "Alex")[0].delivered = True
        for n in range(2):
            sink = _Collector()
            app.submit(connection_id=cid, player_name="Alex", conversation_id=c, text="查询", sink=sink)
            assert type(await sink.wait_terminal()).__name__ == "RunCompleted"
            await _wait_until(lambda: not app._tasks.get((cid, "Alex")))
            if n == 0:
                assert "PRIVATE_MARKER" in seen[1] and "PRIVATE_MARKER" not in seen[0]
                path = next((tmp_path / "conversations").rglob("*.jsonl"))
                raw = path.read_text()
                assert "PRIVATE_MARKER" not in raw
                # Simulate a pre-fix turn on disk, including a nested private field.
                def legacy(obj):
                    if obj.get("part_kind") == "tool-return" and obj.get("tool_name") == tool:
                        obj["content"]["data"].update(
                            errors=[{"message": "OLD_PRIVATE"}], instance_id="PRIVATE_INSTANCE",
                            execution_id="PRIVATE_EXECUTION",
                        )
                    return obj
                old = "".join(json.dumps(json.loads(line, object_hook=legacy), ensure_ascii=False) + "\n" for line in raw.splitlines())
                assert "OLD_PRIVATE" in old
                path.write_text(old)
                if replay == "revoked":
                    await app._permissions.update("Owner", "Alex", "reset", guard=lambda: True)
                else:
                    app._world_ids[cid] = str(uuid4())
                    reg.bind(cid, app._world_ids[cid])
                    assert not reg.records_for(cid, "Alex", c)
        assert len(seen) == 3 and path.read_text().splitlines()[1] == old.splitlines()[1]
        for history in (compact[-1], seen[-1]):
            assert "PRIVATE" not in history and history.count("pair") >= 2
            if replay == "revoked":
                assert "当前无权查看" in history and "hits" not in history
            elif summary is None:
                assert "hits" in history
        call, returned = pairs[-1]
        assert call.tool_name == returned.tool_name == tool
        assert (call.part_kind, returned.part_kind) == ("tool-call", "tool-return")
        if replay == "revoked":
            assert call.args == {} and "当前无权查看" in returned.content
        elif summary is not None:
            assert returned.content["data"] == {"entries": [], "schedules": [], **summary}
        elif tool == "list_js_subscriptions":
            for request in (pairs[1], pairs[-1]):
                assert request[-1].content["data"]["entries"] == [subscription]
    finally:
        await app.shutdown()


@pytest.mark.asyncio
async def test_natural_request_wins_over_diagnosis(tmp_path: Path) -> None:
    """有玩家轮次时先由自然请求消费故障，不另起诊断。"""

    registry = ScriptRegistry()
    gateway = _GatewayStub(registry)
    seen: list[str] = []
    app = _answer_app(tmp_path, registry, gateway, seen, "好")
    connection = uuid4()
    app._active[(connection, "Alex")] = "c-1"
    app._world_ids[connection] = "w-1"
    collector = _Collector()
    try:
        _confirmed(registry, connection, "c-1")
        registry.receive(connection, fault())
        app.submit(connection_id=connection, player_name="Alex",
                   conversation_id="c-1", text="球怎么停了", sink=collector)
        await collector.wait_terminal()
        await _wait_until(lambda: not registry.pending(connection, "Alex"))
        assert gateway.diagnoses == 0
        assert "落点无效" in seen[-1]
    finally:
        await app.shutdown()


@pytest.mark.asyncio
async def test_foreign_conversation_never_receives_or_wakes(tmp_path: Path) -> None:
    """故障只回原对话：切到其他会话既不注入，也不触发诊断。"""

    registry = ScriptRegistry()
    gateway = _GatewayStub(registry)
    seen: list[str] = []
    app = _answer_app(tmp_path, registry, gateway, seen, "好")
    connection = uuid4()
    _confirmed(registry, connection, "c-1")
    registry.receive(connection, fault())
    app._active[(connection, "Alex")] = "c-2"
    try:
        app.notify_script_fault(connection, "Alex")
        await asyncio.sleep(0.05)
        assert gateway.diagnoses == 0
        assert not registry.has_pending(connection, "Alex", "c-2")
        assert registry.has_pending(connection, "Alex", "c-1")
    finally:
        await app.shutdown()


# ---------------------------------------------------------------------------
# A2：独立故障预算（现场 357 + 107，普通提醒仍显式 400）
# ---------------------------------------------------------------------------


def _site_fault(message: str = "未加载的区块") -> dict[str, Any]:
    """照 2026-12-16 现场还原：带实例、部署、阶段与首帧行号。"""

    return fault(
        message=message,
        error={"name": "TypeError", "message": message, "frames": [{"line": 12}]},
    )


@pytest.mark.parametrize("reminder_budget", [400, 2048])
def test_first_fault_gets_space_next_to_reminder(reminder_budget: int) -> None:
    """普通提醒无论 400 还是 2048，首错都能同时进入同一次请求。"""

    registry = ScriptRegistry()
    connection = uuid4()
    _confirmed(registry, connection, "c-1")
    registry.receive(connection, _site_fault())
    reminder = build_reminder_text(
        [Reminder(key="prev_error", text="上一轮对话被中断")], max_tokens=reminder_budget
    )
    assert reminder is not None
    budget = 512
    inbox = ScriptInbox(registry, connection, "Alex", "turn", budget, conversation="c-1")
    content = inbox.select()
    assert content
    # 渲染后的提醒 + 故障仍应在窗口内；预算是独立的，不来自提醒剩余量。
    assert render_fault_tokens(content) <= budget
    assert estimate_text_tokens(reminder + "\n") + render_fault_tokens(content) < 800
    assert registry.has_pending(connection, "Alex", "c-1") is False


def test_long_error_keeps_location_and_shrinks_message() -> None:
    """超长堆栈：先保错误类型、实例、位置与停止标志，再截短正文。"""

    registry = ScriptRegistry()
    connection = uuid4()
    _confirmed(registry, connection, "c-1")
    long_message = "x" * 180
    registry.receive(connection, fault(
        phase="event", stage="cleanup", attempts=8,
        error={"name": "RangeError", "message": long_message, "frames": [{"line": 3}],
               "truncated": True},
    ))
    budget = 220
    inbox = ScriptInbox(registry, connection, "Alex", "turn", budget, conversation="c-1")
    content = inbox.select()
    assert content
    assert render_fault_tokens(content) <= budget
    assert '"stage":"cleanup"' in content and '"attempts":8' in content
    assert '"name":"RangeError"' in content
    assert '"instance_id"' in content
    assert '"line":3' in content
    assert '"faulted_task_stopped":true' in content
    assert len(long_message) > 0


def test_minimal_not_fit_keeps_pending_without_empty_request() -> None:
    """显式小预算放不下最小诊断：保留待处理并记原因，不发空请求。"""

    registry = ScriptRegistry()
    connection = uuid4()
    _confirmed(registry, connection, "c-1")
    registry.receive(connection, fault())
    budget = 40  # 小于渲染后的说明与标签本身
    inbox = ScriptInbox(registry, connection, "Alex", "turn", budget, conversation="c-1")
    assert inbox.select() == ""
    assert inbox.selected == []
    assert registry.has_pending(connection, "Alex", "c-1")


@pytest.mark.asyncio
async def test_cancelled_run_does_not_consume_fault(tmp_path: Path) -> None:
    """取消的轮次没有送达模型：认领退回，待处理项保留给下一次。"""

    registry = ScriptRegistry()
    connection = uuid4()
    _confirmed(registry, connection, "c-1")
    registry.receive(connection, fault())
    inbox = ScriptInbox(registry, connection, "Alex", "turn", 512, conversation="c-1")
    assert inbox.select()
    inbox.release("cancelled")
    assert registry.has_pending(connection, "Alex", "c-1")
    again = ScriptInbox(registry, connection, "Alex", "turn-2", 512, conversation="c-1")
    assert "落点无效" in again.select()


@pytest.mark.asyncio
async def test_player_input_preempts_running_diagnosis(tmp_path: Path) -> None:
    """诊断正在跑时玩家又说话：取消诊断并退回认领，消息先得到处理。"""

    registry = ScriptRegistry()
    connection = uuid4()
    _confirmed(registry, connection, "c-1")
    registry.receive(connection, fault())
    started = asyncio.Event()

    class _SlowGateway(_GatewayStub):
        async def start_fault_diagnosis(self, connection_id, world_id, player_name,
                                        conversation_id, request_id, budget):
            inbox = await super().start_fault_diagnosis(
                connection_id, world_id, player_name, conversation_id, request_id, budget
            )
            started.set()
            return inbox

    gateway = _SlowGateway(registry)

    def stream(messages: Any, info: Any):
        async def gen():
            await asyncio.sleep(5)
            yield "不该等这么久"

        return gen()

    settings = _admin_settings(tmp_path)
    app = AgentApplication(
        settings, _Snapshots(),
        dynamic_code=gateway,  # type: ignore[arg-type]
        model_factory=lambda config: FunctionModel(stream_function=stream),
    )
    app.bind_fault_support(access=lambda *args: True, sink=lambda *args: _Collector())
    app._active[(connection, "Alex")] = "c-1"
    app._world_ids[connection] = "w-1"
    collector = _Collector()
    try:
        app.notify_script_fault(connection, "Alex")
        await asyncio.wait_for(started.wait(), timeout=5)
        app.submit(connection_id=connection, player_name="Alex",
                   conversation_id="c-1", text="先别诊断", sink=collector)
        # 诊断任务已取消；故障没有被诊断消费，改由玩家这轮的自然请求认领。
        await _wait_until(lambda: not app._fault_tasks)
        faults = registry.pending_for(connection, "Alex", "c-1")
        assert faults and not faults[0].delivered
        # 玩家这一轮的新请求重新认领了它；没有被诊断吞掉。
        await _wait_until(lambda: bool(faults[0].claimed))
    finally:
        await app.shutdown()


@pytest.mark.asyncio
async def test_stop_drops_coalesced_signal_and_keeps_fault(tmp_path: Path) -> None:
    """``#stop`` 取消诊断并丢弃合并标记：不会被同一批故障重新唤醒。"""

    registry = ScriptRegistry()
    started = asyncio.Event()
    release = asyncio.Event()

    class _BlockingGateway(_GatewayStub):
        async def start_fault_diagnosis(self, connection_id, world_id, player_name,
                                        conversation_id, request_id, budget):
            inbox = await super().start_fault_diagnosis(
                connection_id, world_id, player_name, conversation_id, request_id, budget
            )
            started.set()
            await release.wait()
            return inbox

    app = AgentApplication(
        _admin_settings(tmp_path), _Snapshots(),
        dynamic_code=_BlockingGateway(registry),  # type: ignore[arg-type]
        model_factory=lambda config: FunctionModel(stream_function=None),
    )
    app.bind_fault_support(access=lambda *args: True, sink=lambda *args: _Collector())
    connection = uuid4()
    app._active[(connection, "Alex")] = "c-1"
    app._world_ids[connection] = "w-1"
    try:
        _confirmed(registry, connection, "c-1")
        registry.receive(connection, fault())
        app.notify_script_fault(connection, "Alex")
        await asyncio.wait_for(started.wait(), timeout=5)
        # 诊断运行中又有一批故障到达：先合并到标记里。
        app.notify_script_fault(connection, "Alex")
        assert app.request_stop(connection, "Alex") is True
        await _wait_until(lambda: not app._fault_tasks)
        assert not app._fault_deferred
        # 被停止的诊断没有消费故障。
        assert registry.has_pending(connection, "Alex", "c-1")
        release.set()
    finally:
        release.set()
        await app.shutdown()


# ---------------------------------------------------------------------------
# B：持久工作区恢复后的实例与版本归属
# ---------------------------------------------------------------------------


def _world_fault(instance: str, **extra: Any) -> dict[str, Any]:
    payload = {
        "target": "world", "deployment_id": "project", "execution_id": "e1",
        "instance_id": instance, "version": 1, "phase": "run",
    }
    payload.update(extra)
    return fault(**payload)


def test_world_restored_instance_fault_adopts_new_instance_same_version() -> None:
    registry = ScriptRegistry()
    connection = uuid4()
    entry = registry.begin(connection, "Alex", "turn", "world", "project", "e1", workspace=True, conversation="c-1")
    assert registry.confirm(entry, {
        "target": "world", "deployment_id": "project", "execution_id": "e1",
        "instance_id": "i1", "version": 1, "state": "registered",
    })
    assert registry.receive(connection, _world_fault("i1"))
    # A packet alone cannot take over the current instance; a targeted live row can.
    assert not registry.receive(connection, _world_fault("i2", seq=2))
    assert registry.confirm(entry, _world_fault("i2", state="registered"), connection=connection)
    assert registry.receive(connection, _world_fault("i2", seq=2))
    claimable = registry.claimable(connection, "Alex", "c-1")
    assert [item.payload["instance_id"] for item in claimable] == ["i2"]
    assert claimable[0].payload["version"] == 1
    assert claimable[0].payload["deployment_id"] == "project"
    assert claimable[0].payload["execution_id"] == "e1"
    # The old instance is superseded and cannot add new faults to the new record.
    assert not registry.receive(connection, _world_fault("i1", seq=3))
    # Another world publication cannot steal an instance already bound to a record.
    other = registry.begin(connection, "Alex", "turn", "world", "project2", "e2", workspace=True)
    assert registry.confirm(other, {
        "target": "world", "deployment_id": "project2", "execution_id": "e2",
        "instance_id": "i3", "version": 1, "state": "registered",
    })
    stolen = _world_fault("i2", seq=4, deployment_id="project2", execution="e2")
    assert not registry.receive(connection, stolen)


def test_world_faults_from_wrong_version_or_schedule_instance_are_rejected() -> None:
    registry = ScriptRegistry()
    connection = uuid4()
    entry = registry.begin(connection, "Alex", "turn", "world", "project", "e1", workspace=True, conversation="c-1")
    assert registry.confirm(entry, {
        "target": "world", "deployment_id": "project", "execution_id": "e1",
        "instance_id": "i1", "version": 2, "state": "registered",
    })
    assert not registry.receive(connection, _world_fault("i2", version=1))
    assert not registry.receive(connection, _world_fault("i2", version=3))
    assert not registry.receive(connection, _world_fault("i2", version=2))
    assert registry.confirm(entry, _world_fault("i2", version=2, state="registered"), connection=connection)
    assert registry.receive(connection, _world_fault("i2", version=2))

    schedule = registry.begin(connection, "Alex", "turn", "schedule", "ball", "e2")
    assert registry.confirm(schedule, {
        "target": "schedule", "deployment_id": "ball", "execution_id": "e2",
        "instance_id": "s1", "state": "running",
    })
    schedule_fault = fault(
        target="schedule", deployment_id="ball", execution="e2", instance="s2", seq=1,
    )
    assert not registry.receive(connection, schedule_fault)

@pytest.mark.parametrize(("action", "version"), [("disable", 2), ("delete", 1)])
async def test_late_stop_only_notifies_new_publisher(tmp_path, monkeypatch, action, version):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from services.agent.contracts import DynamicCodeBinding
    from services.gateway.server import HostGatewayServer

    receipts = json.loads((ROOT / "tests/fixtures/deployment-stop.json").read_text())
    entered, release = asyncio.Event(), asyncio.Event()
    seen = []

    async def stream(messages, info):
        seen.append(str(messages))
        yield "新脚本异常"

    async def bridge(cid, method, params):
        if method == f"eval_deployment_{action}":
            entered.set()
            await release.wait()
            return {"result": receipts[action]}
        return {"result": {"ok": True, "instances": []}}

    settings = _admin_settings(tmp_path)
    settings.auth.admins.append("Admin")
    binding, snapshot = DynamicCodeBinding(), SnapshotBinding()
    app = AgentApplication(settings, snapshot, dynamic_code=binding,
                           model_factory=lambda config: FunctionModel(stream_function=stream))
    server = HostGatewayServer(settings, None, app, snapshot, WorldBinding(), binding)
    cid, world = uuid4(), str(uuid4())
    server.sessions.create(cid)
    for name in ("Admin", "Alex"):
        server.sessions.player(cid, name).authenticated = True
        app._active[cid, name] = f"conv-{name}"
    app._world_ids[cid] = world
    sent = AsyncMock(return_value=1)
    monkeypatch.setattr(server.server.manager, "get_connection", lambda cid: SimpleNamespace(id=cid))
    monkeypatch.setattr("services.gateway.delivery.build_outbound_delivery",
                        lambda *args, **kwargs: SimpleNamespace(send_tellraw=sent))
    monkeypatch.setattr(server._v2, "request", bridge)
    gateway = server._dynamic_code
    registry = gateway.scripts
    registry.bind(cid, world)
    old = registry.begin(cid, "Admin", "a", "world", "project", "old", conversation="conv-Admin")
    assert registry.confirm(old, _world_fault("old-i", execution_id="old"))
    stop = gateway.disable_deployment if action == "disable" else gateway.delete_deployment
    task = asyncio.create_task(stop(cid, "Admin", deployment_id="project"))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        new = registry.begin(cid, "Alex", "b", "world", "project", "e1", conversation="conv-Alex")
        payload = _world_fault("new-i", version=version)
        assert registry.confirm(new, payload)
        release.set()
        assert (await task).status is DynamicCodeStatus.EXECUTED
        assert old.superseded and not new.superseded
        assert not registry.receive(cid, _world_fault("old-i", execution_id="old"))
        assert registry.receive(cid, payload)
        registry.receive(cid, payload)
        assert not registry.pending(cid, "Admin")
        await _wait_until(lambda: sent.await_count)
        assert len(seen) == 1 and "落点无效" in seen[0]
        assert sent.await_count == 1 and sent.await_args.kwargs["target"] == "Alex"
    finally:
        release.set()
        await task
        await app.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(("before_receipt", "send_mode"), [(True,"ok"), (False,"ok"),
    (False,"failed"), (False,"zero"), (False,"disconnected"), (False,"revoked")])
async def test_business_fault_wakes_only_publisher_after_last_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before_receipt: bool, send_mode: str,
) -> None:
    """真实 Host 回调 + 真实最终模型请求 + 私聊交付，只替换 SDK 的发送边界。"""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from mcbe_ws_sdk import CapabilityContext

    from services.agent.contracts import DynamicCodeBinding
    from services.gateway.server import HostGatewayServer

    connection = uuid4()
    world = str(uuid4())
    settings = _admin_settings(tmp_path)
    settings.auth.admins = ["Owner"]
    settings.permissions.file = str(tmp_path / "permissions.json")
    settings.permissions.path.write_text('{"users":{"Alex":{"role":"developer"}}}')
    model_entered, resume = asyncio.Event(), asyncio.Event()
    seen: list[str] = []
    async def stream(messages, info):
        seen.append(str(messages))
        if len(seen) == 1:
            model_entered.set()
            await resume.wait()
            yield "原回答"
        else:
            assert not info.function_tools
            if send_mode == "revoked":
                await app._permissions.update("Owner", "Alex", "reset", guard=lambda: True)
            yield "球已停"
    binding, snapshot = DynamicCodeBinding(), SnapshotBinding()
    app = AgentApplication(settings, snapshot, dynamic_code=binding,
                           model_factory=lambda config: FunctionModel(stream_function=stream))
    server = HostGatewayServer(settings, None, app, snapshot, WorldBinding(), binding, permissions=app._permissions)
    server.sessions.create(connection)
    server.sessions.player(connection, "Alex").authenticated = True
    app._world_ids[connection] = world
    audit = []
    monkeypatch.setattr("services.agent.application.record_step_event", lambda *args: audit.append(args))
    sent = AsyncMock(return_value=0 if send_mode == "zero" else 1,
                     side_effect=RuntimeError("private text not for audit") if send_mode == "failed" else None)
    monkeypatch.setattr(server.server.manager, "get_connection",
                        lambda cid: None if send_mode == "disconnected" else SimpleNamespace(id=cid))
    monkeypatch.setattr("services.gateway.delivery.build_outbound_delivery",
                        lambda *args, **kwargs: SimpleNamespace(send_tellraw=sent))
    async def post():
        return await server._v2.registry.dispatch("host.script.runtime_error", fault(),
                                                  context=CapabilityContext(connection_id=str(connection)))

    async def bridge(cid, method, params):
        if method == "eval_execute":
            assert params["execution_id"] == "e1"
            if before_receipt:
                assert await post() == {"ok": True}
                assert not app._fault_deferred
            return {"result":{"ok":True, "phase":"completed", "runtime": {
                "target":"schedule", "deployment_id":"court", "execution_id":"e1",
                "instance_id":"i1", "state":"registered"}}}
        return {"result":{"ok":True, "instances":[]}}
    monkeypatch.setattr(server._v2, "request", bridge)
    collector = _Collector()
    try:
        turn = app.submit(connection_id=connection, player_name="Alex", conversation_id="c-1",
                          text="开始", sink=collector)
        await asyncio.wait_for(model_entered.wait(), 5)
        # Publish through the same checked TypeScript/gateway path as a tool. No manual wake.
        outcome = await server._dynamic_code.execute(connection, "Alex", mode="function",
            code="ctx.every('ball',40,()=>{});", deployment_id="court", execution_id="e1", turn_id=turn.response_id)
        assert outcome.status is DynamicCodeStatus.EXECUTED, outcome
        assert await post() == {"ok":True}
        assert await post() == {"ok":True}
        resume.set()
        await collector.wait_terminal()
        await _wait_until(lambda: any(step == "step.script_followup" and
            data["status"].startswith("notification_") for _, step, data in audit))
        assert len(seen) == 2 and "落点无效" in seen[-1]
        assert bool(server._dynamic_code.scripts.pending(connection, "Alex")) == (send_mode == "revoked")
        if send_mode in {"ok","zero","failed"}:
            assert sent.await_count == 1 and sent.await_args.args == ("球已停",)
            assert sent.await_args.kwargs["target"] == "Alex"
        else:
            sent.assert_not_awaited()
        steps = [data for _, step, data in audit if step == "step.script_followup"]
        expected = {"ok":"notification_submitted","revoked":"notification_skipped"}.get(send_mode,"notification_failed")
        assert [s["status"] for s in steps] == ["started", "ownership_changed" if send_mode == "revoked" else "model_consumed", expected]
        assert steps[-1]["origin_request_id"] == turn.response_id and steps[-1]["feedback_ids"]
        assert "private text" not in str(steps) and "落点无效" not in str(steps)
        assert len(collector.terminals) == 1
    finally:
        resume.set()
        await app.shutdown()

@pytest.mark.parametrize("active", [True, False])
@pytest.mark.parametrize("reminder_budget", [400, 2048])
async def test_natural_request_keeps_separate_budgets(tmp_path, active, reminder_budget):
    from services.agent.error_feedback import LastOutcome
    reg = ScriptRegistry()
    cid = uuid4()
    gateway = _GatewayStub(reg)
    seen = []
    settings = _admin_settings(tmp_path, fault_feedback={"enabled":active,"reserve_tokens":256})
    settings.agent.reminder_max_tokens = reminder_budget
    async def stream(messages, info):
        seen.append(str(messages))
        yield "好"
    app = AgentApplication(settings, _Snapshots(), dynamic_code=gateway,
                           model_factory=lambda config: FunctionModel(stream_function=stream))
    app.bind_fault_support(access=lambda *_: True, sink=lambda *_: _Collector())
    collector = _Collector()
    try:
        c = await app.ensure_session(cid, "Alex")
        app._world_ids[cid] = "world"
        _confirmed(reg, cid, c)
        reg.receive(cid, _site_fault("测试故障" + "长" * 200))
        app._last_outcome[cid, "Alex"] = LastOutcome.cancelled()
        # The ordinary reminder nearly fills the 400-token budget; faults have their own limit.
        app._store.latest_durable_reminders = lambda *a: [Reminder("scene", "场景"+"甲"*315)]
        app.submit(connection_id=cid, player_name="Alex", conversation_id=c, text="查询", sink=collector)
        await collector.wait_terminal()
        assert len(seen) == 1 and "测试故障" in seen[0] and "上一轮已停止（CANCELLED）。" in seen[0]
        assert "场景" in seen[0] and not reg.pending(cid, "Alex") and gateway.diagnoses == 0
    finally:
        await app.shutdown()


def test_one_diagnosis_per_origin_across_publications_and_instances():
    registry = ScriptRegistry()
    cid = uuid4()
    for execution, key in (("e1","court"), ("e2","court2")):
        entry = registry.begin(cid, "Alex", "turn", "world", key, execution, conversation="C")
        runtime = _world_fault("i"+execution, execution_id=execution, deployment_id=key)
        assert registry.confirm(entry, runtime)
        assert registry.receive(cid, runtime)
    record = registry.take_diagnosis(cid, "Alex", "C")
    assert record
    assert registry.take_diagnosis(cid, "Alex", "C") is None
    current = next(r for r in registry.records_for(cid, "Alex", "C") if r.key == "court")
    assert registry.confirm(current, _world_fault("new", deployment_id="court", state="registered"), connection=cid)
    assert registry.receive(cid, _world_fault("new", deployment_id="court"))
    assert registry.take_diagnosis(cid, "Alex", "C") is None
    assert not registry.claimable(cid, "Alex", "")
    assert len(registry.claimable(cid, "Alex", "C", "turn")) == 2


@pytest.mark.parametrize(("lookup","expected_queries","expected_sends"), [
    ("same",1,1), ("burst",2,1), ("different",0,0), ("unavailable",0,0),
    *((phase + order, 1, 1) for phase in ("run", "timeout") for order in ("only", "first", "last")),
    ("disabled", 1, 0), ("deleted", 1, 0), ("replaced", 1, 0), ("unverified", 1, 0),
    ("boolean_version", 1, 0),
])
async def test_reconnect_resume_is_first_action(tmp_path, monkeypatch, lookup, expected_queries, expected_sends):
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from mcbe_ws_sdk import CapabilityContext

    from services.agent.contracts import DynamicCodeBinding
    from services.gateway.server import HostGatewayServer

    sample = json.loads((Path(__file__).parent / "fixtures/restore-failures.json").read_text())[
        int(lookup.startswith("timeout"))]
    previous, failed = sample["instances"]
    if lookup.endswith("only"):
        sample["instances"] = [failed]
    elif lookup.endswith("last"):
        sample["instances"].reverse()
    elif lookup in ("disabled", "deleted", "unverified"):
        failed.pop("restore_failure")
        if lookup == "unverified":
            sample["instances"] = [failed]
    elif lookup == "replaced":
        failed["version"] += 1
    elif lookup == "boolean_version":
        failed["version"] = True
    old, new, world = uuid4(), uuid4(), str(uuid4())
    seen, methods = [], []
    async def stream(messages, info):
        seen.append(str(messages))
        yield "阿历克斯，球"
        yield "已停。🏓" * 40 + "尾段"
    settings = _admin_settings(tmp_path)
    binding, snapshot = DynamicCodeBinding(), SnapshotBinding()
    app = AgentApplication(settings, snapshot, dynamic_code=binding,
                           model_factory=lambda cfg: FunctionModel(stream_function=stream))
    server = HostGatewayServer(settings, None, app, snapshot, WorldBinding(), binding)
    gw = server._dynamic_code
    sent = AsyncMock(return_value=2)
    monkeypatch.setattr(server.server.manager, "get_connection", lambda cid: SimpleNamespace(id=cid))
    monkeypatch.setattr("services.gateway.delivery.build_outbound_delivery",
                        lambda *args, **kwargs: SimpleNamespace(send_tellraw=sent))
    checking, release = asyncio.Event(), asyncio.Event()

    async def bridge(cid, method, params):
        assert cid == new
        methods.append(method)
        if method == "get_world_identity":
            return {"result":{"ok":lookup != "unavailable",
                              "world_id":world if lookup != "different" else str(uuid4())}}
        assert method == "eval_registry" and params["execution_id"] == "e1"
        if lookup == "burst":
            if methods.count("eval_registry") == 1:
                return {"result": {"ok": True, "instances": []}}
            checking.set()
            await release.wait()
        elif lookup != "same":
            return {"result": sample}
        return {"result":{"ok":True, "instances":[{"target":"world","deployment_id":"project",
            "version":1, "execution_id":"e1","instance_id":"restored","state":"registered"}],
            "errors":[_world_fault("restored")]}}
    monkeypatch.setattr(server._v2, "request", bridge)
    try:
        c = await app.ensure_session(old, "Alex")
        gw.scripts.bind(old, world)
        record = gw.scripts.begin(old,"Alex","turn","world","project","e1",conversation=c)
        assert gw.scripts.confirm(record, {**previous, "state": "running"}, connection=old)
        await app.cancel_connection(old)
        assert gw.scripts.world(old) != world
        server.sessions.create(new)
        for player in ["Alex", "Bob"]:
            server.sessions.player(new, player).authenticated = True
        assert not app.active_conversation(new, "Alex") and new not in app._world_ids
        resumed = await server._v2.registry.dispatch("host.session.request",
            {"player_name":"Alex","action":"resume","conversation_id":c},
            context=CapabilityContext(connection_id=str(new)))
        assert resumed["ok"]
        await _wait_until(lambda: "get_world_identity" in methods and not app._fault_tasks)
        if lookup == "burst":
            assert gw.receive_runtime_error(new, _world_fault("restored"))
            await asyncio.wait_for(checking.wait(), 5)
            assert gw.receive_runtime_error(new, _world_fault(
                "restored", seq=2, error={"name": "Error", "message": "second-marker"}))
            release.set()
            await _wait_until(lambda: not gw._instance_checks and not app._fault_tasks)
            assert not gw._checking_events and "second-marker" in seen[0]
        assert methods.count("get_world_identity") == 1 and methods.count("eval_registry") == expected_queries
        assert sent.await_count == len(seen) == expected_sends
        if expected_sends:
            assert sent.await_args.args[0] == "阿历克斯，球" + "已停。🏓"*40 + "尾段"
            assert sent.await_args.kwargs["target"] == "Alex"
            assert ("落点无效" if lookup in ("same", "burst") else sample["errors"][0]["error"]["message"]) in seen[0]
            if lookup not in ("same", "burst"):
                current, = gw.scripts.records_for(new, "Alex", c)
                assert (current.execution, current.version, current.instance) == ("e1", 1, failed["instance_id"])
                assert not gw.receive_runtime_error(new, _world_fault(current.instance, seq=3))
            assert not gw.receive_runtime_error(new, _world_fault(previous["instance_id"], seq=3))
        assert not app.active_conversation(new, "Bob")
    finally:
        await app.shutdown()

@pytest.mark.parametrize("player_during_cooldown", [False, True])
async def test_new_origin_while_diagnosing_and_player_priority(tmp_path, player_during_cooldown):
    """Different origins have different quotas; a full player queue never creates another diagnostic."""
    reg = ScriptRegistry()
    gateway = _GatewayStub(reg)
    cid = uuid4()
    settings = _admin_settings(tmp_path, fault_feedback={"cooldown_seconds": 120 if player_during_cooldown else 0})
    settings.agent.max_pending_per_player = 1
    seen = []
    first_request, release = asyncio.Event(), asyncio.Event()
    player_request, finish_player = asyncio.Event(), asyncio.Event()
    async def stream(messages, info):
        seen.append(str(messages))
        if len(seen) == 1:
            first_request.set()
            await release.wait()
        elif player_during_cooldown:
            player_request.set()
            await finish_player.wait()
        yield "球已停"
    app = AgentApplication(settings, _Snapshots(), dynamic_code=gateway,
                           model_factory=lambda config: FunctionModel(stream_function=stream))
    private, ordinary = _Collector(), _Collector()
    app.bind_fault_support(access=lambda *args: True, sink=lambda *args: private)
    conversation = await app.ensure_session(cid, "Alex")
    app._world_ids[cid] = "world"
    reg.bind(cid, "world")
    reg.on_fault = app.notify_script_fault
    try:
        for n in (1, 2):
            key = f"court{n}"
            row = reg.begin(cid, "Alex", f"turn{n}", "schedule", key, f"e{n}", conversation=conversation)
            assert reg.confirm(row, fault(f"e{n}", f"i{n}", deployment_id=key))
        assert reg.receive(cid, fault("e1", "i1", deployment_id="court1", error={"name": "Error", "message": "第一球"}))
        await asyncio.wait_for(first_request.wait(), 5)
        assert reg.receive(cid, fault("e2", "i2", deployment_id="court2", error={"name": "Error", "message": "第二球"}))
        assert (cid, "Alex") in app._fault_deferred
        release.set()
        await private.wait_terminal()
        if player_during_cooldown:
            # First diagnosis has finished; the second has not entered the model.
            await _wait_until(lambda: (cid, "Alex") in app._fault_tasks and not app._fault_deferred)
            assert len(seen) == 1
            kwargs = {
                "connection_id": cid, "player_name": "Alex",
                "conversation_id": conversation, "sink": ordinary,
            }
            assert app.submit(**kwargs, text="玩家查询").accepted
            await asyncio.wait_for(player_request.wait(), 5)
            assert app.submit(**kwargs, text="额外输入").reason == "BUSY"
            finish_player.set()
            await ordinary.wait_terminal()
        else:
            await _wait_until(lambda: len(private.terminals) == 2)
        assert len(seen) == 2 and "第一球" in seen[0] and "第二球" in seen[1]
        assert ("玩家查询" in seen[1]) == player_during_cooldown
        assert not reg.has_pending(cid, "Alex", conversation)
        assert len(private.terminals) == (1 if player_during_cooldown else 2)
        assert gateway.diagnoses == (1 if player_during_cooldown else 2)
        await _wait_until(lambda: not app._fault_tasks and not app._fault_deferred)
    finally:
        release.set()
        finish_player.set()
        await app.shutdown()


async def test_tiny_provider_refuses_empty_diagnosis_and_keeps_fault(tmp_path, monkeypatch):
    reg = ScriptRegistry()
    gateway = _GatewayStub(reg)
    seen, audit = [], []
    app = _answer_app(tmp_path, reg, gateway, seen, "不应发送")
    app._settings.provider("main").context_window = 20
    monkeypatch.setattr("services.agent.application.record_step_event", lambda *args: audit.append(args))
    cid = uuid4()
    conversation = await app.ensure_session(cid, "Alex")
    reg.bind(cid, "world")
    app._world_ids[cid] = "world"
    reg.on_fault = app.notify_script_fault
    try:
        _confirmed(reg, cid, conversation)
        assert reg.receive(cid, _site_fault("很长" * 200))
        await _wait_until(lambda: any(data.get("reason") == "budget" for _, _, data in audit))
        assert len(seen) == 0 and reg.has_pending(cid, "Alex", conversation)
        assert gateway.diagnoses == 1 and not reg.take_diagnosis(cid, "Alex", conversation)
    finally:
        await app.shutdown()

async def test_diagnosis_timeout_releases_claim_without_retry(tmp_path, monkeypatch):
    reg = ScriptRegistry()
    cid = uuid4()
    gateway = _GatewayStub(reg)
    calls, steps = [], []
    async def stream(messages, info):
        calls.append(str(messages))
        await asyncio.Event().wait()
        yield "不应送达"
    settings = _admin_settings(tmp_path)
    settings.agent.request_timeout = .3
    app = AgentApplication(settings, _Snapshots(), dynamic_code=gateway,
                           model_factory=lambda config: FunctionModel(stream_function=stream))
    private = _Collector()
    app.bind_fault_support(access=lambda *args: True, sink=lambda *args: private)
    monkeypatch.setattr("services.agent.application.record_step_event", lambda *args: steps.append(args))
    conversation = await app.ensure_session(cid, "Alex")
    reg.bind(cid, "world")
    app._world_ids[cid] = "world"
    reg.on_fault = app.notify_script_fault
    try:
        _confirmed(reg, cid, conversation)
        assert reg.receive(cid, fault())
        await _wait_until(lambda: any(data.get("status") == "failed" for _, _, data in steps))
        assert len(calls) == 1 and gateway.diagnoses == 1 and not private.events
        assert reg.has_pending(cid, "Alex", conversation) and not reg.diagnosis_due(cid, "Alex", conversation)
        assert reg.receive(cid, fault(occurrences=2))
        await _wait_until(lambda: not app._fault_tasks and not app._fault_deferred)
    finally:
        await app.shutdown()


@pytest.mark.parametrize("node", ["mcai.model", "mcai.script"])
async def test_active_diagnosis_revocation_releases_original_fault(tmp_path, node):
    settings = _admin_settings(tmp_path)
    settings.auth.admins = ["Owner"]
    settings.permissions.file = str(tmp_path / "permissions.json")
    settings.permissions.path.write_text('{"users":{"Alex":{"role":"developer"}}}')
    settings.providers.instances["extra"] = settings.provider().model_copy(update={"model": "extra"})
    registry, private, cid = ScriptRegistry(), _Collector(), uuid4()
    gateway = _GatewayStub(registry)
    calls = []

    def factory(config):
        async def stream(messages, info):
            calls.append(config.model)
            await app._permissions.update("Owner", "Alex", "set", node=node, value=False, guard=lambda: True)
            yield "诊断"
        return FunctionModel(stream_function=stream)

    app = AgentApplication(settings, _Snapshots(), dynamic_code=gateway, model_factory=factory)
    app.bind_fault_support(access=lambda *_: True, sink=lambda *_: private, provider=lambda *_: "extra")
    world = str(uuid4())
    app._world_ids[cid] = world
    registry.bind(cid, world)
    try:
        conversation = await app.ensure_session(cid, "Alex")
        _confirmed(registry, cid, conversation)
        assert registry.receive(cid, fault())
        await app.check_script_faults(cid, "Alex")
        assert calls == ["extra"] and not private.events
        assert len(registry.claimable(cid, "Alex", conversation)) == 1
        assert not registry.diagnosis_due(cid, "Alex", conversation)
    finally:
        await app.shutdown()
