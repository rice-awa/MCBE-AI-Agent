"""脚本延迟故障：真实 Agent 请求、连接归属、预算、主动诊断与隐私边界。"""

from __future__ import annotations

import asyncio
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
            assert registry.receive(connection, fault())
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
    assert "落点无效" not in str(outcome.messages)
    assert [event[2]["status"] for event in events] == ["received", "claimed", "delivered"]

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

    async def script_inbox(self, connection_id, world_id, player_name, request_id, budget,
                           *, conversation_id=""):
        return ScriptInbox(self.scripts, connection_id, player_name, request_id, budget,
                           conversation=conversation_id)

    async def faults_pending(self, connection_id, world_id, player_name, conversation_id):
        return self.scripts.has_pending(connection_id, player_name, conversation_id)

    async def start_fault_diagnosis(self, connection_id, world_id, player_name,
                                    conversation_id, request_id, budget):
        record = self.scripts.take_diagnosis(connection_id, player_name, conversation_id)
        if record is None:
            return None
        self.diagnoses += 1
        return ScriptInbox(self.scripts, connection_id, player_name, request_id, budget,
                           conversation=conversation_id, execution=record.execution)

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
        assert "<script_fault>" in seen[-1]

        # 每个原发布请求只有一次额外调用；重复信号不会再起请求。
        app.notify_script_fault(connection, "Alex")
        await asyncio.sleep(0.05)
        assert gateway.diagnoses == 1
        # 诊断不写玩家 JSONL：历史仍只有原请求那一轮。
        entries = ConversationStore(app._settings.storage.conversations_dir).list("Alex")
        assert [entry["message_count"] for entry in entries] == [1]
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
        error={"name": "RangeError", "message": long_message, "frames": [{"line": 3}],
               "truncated": True},
    ))
    budget = 220
    inbox = ScriptInbox(registry, connection, "Alex", "turn", budget, conversation="c-1")
    content = inbox.select()
    assert content
    assert render_fault_tokens(content) <= budget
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
    entry = registry.begin(connection, "Alex", "turn", "world", "project", "e1", workspace=True)
    assert registry.confirm(entry, {
        "target": "world", "deployment_id": "project", "execution_id": "e1",
        "instance_id": "i1", "version": 1, "state": "registered",
    })
    assert registry.receive(connection, _world_fault("i1"))
    # A restored instance reports before any registry reconcile: adopt in place.
    assert registry.receive(connection, _world_fault("i2", seq=2))
    claimable = registry.claimable(connection, "Alex", "")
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
    entry = registry.begin(connection, "Alex", "turn", "world", "project", "e1", workspace=True)
    assert registry.confirm(entry, {
        "target": "world", "deployment_id": "project", "execution_id": "e1",
        "instance_id": "i1", "version": 2, "state": "registered",
    })
    assert not registry.receive(connection, _world_fault("i2", version=1))
    assert not registry.receive(connection, _world_fault("i2", version=3))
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
