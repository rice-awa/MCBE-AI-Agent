"""脚本延迟故障：真实 Agent 请求、连接归属、版本与隐私边界。"""
from typing import Any
from uuid import uuid4

import pytest
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from config.settings import Settings
from services.agent.agent_core import build_agent, run_agent
from services.agent.contracts import SnapshotBinding, WorldBinding
from services.agent.script_feedback import ScriptInbox, ScriptRegistry
from services.agent.tools import AgentDeps, ToolManager
from services.agent.wiki import UnavailableWikiGateway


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
    entry = registry.begin(connection, "Alex", "turn", "schedule", "court", "e1")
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
        script_inbox=ScriptInbox(registry, connection, "Alex", "consumer", 1500))
    outcome = await run_agent(agent, model=FunctionModel(stream_function=stream), model_settings=None,
        prompt="检查", history=[], deps=deps, settings=settings, sink=None)
    assert outcome.success, outcome
    assert ["落点无效" in request for request in requests] == [False, True, False]
    assert "落点无效" not in str(outcome.messages)
    assert [event[2]["status"] for event in events] == ["received", "selected", "delivered"]
