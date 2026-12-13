"""Session 24: acknowledge the court, lose the loop receipt, reconnect and inspect."""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from mcbe_ws_sdk import RequestClosedError
from pydantic_ai.models.function import DeltaToolCall
from test_agent_minimal import Collector, _model_factory, _settings
from test_dynamic_js_gateway import FakeBridge, _audit, _gateway

from services.agent.application import AgentApplication
from services.agent.events import Notice, RunCompleted
from services.gateway.agent_gateway import V2SnapshotGateway


@pytest.mark.parametrize("lost", [True, False])
async def test_reconnect_after_court(tmp_path: Path, lost: bool) -> None:
    world = str(uuid4())
    calls: list[dict[str, Any]] = []
    reached = asyncio.Event()
    messages_seen: list[str] = []
    loop = {"deployment_id": "ball", "code": "ctx.every('move', 1, () => 1)"}

    class Bridge(FakeBridge):
        async def request(
            self, connection_id: UUID, method: str, params: dict[str, Any]
        ) -> dict[str, Any]:
            if method == "get_world_identity":
                return {"result": {"ok": True, "world_id": world}}
            if method == "eval_execute":
                calls.append(params)
                if params.get("deployment_id") and lost:
                    raise TimeoutError
                return {"result": {"ok": True, "phase": "completed"}}
            if method == "eval_registry":
                return {"result": {"ok": True, "schedules": [{
                    "owner": "player:Admin", "deployment_id": "ball",
                    "turn_id": calls[1]["turn_id"], "last_success_tick": 25,
                    "request_id": calls[1]["request_id"], "kind": "every", "status": "running",
                }]}}
            assert method == "eval_cleanup"
            return {"result": {"ok": True, "removed": 0}}

    async def stream(messages: Any, info: Any) -> AsyncIterator[Any]:
        messages_seen.append(str(messages))
        n = len(messages_seen)
        if n == 3:
            reached.set()
            await asyncio.Event().wait()
        elif n == 7:
            yield "循环已在运行，还需要实际移动球拍。"
        else:
            name, args = {
                1: ("execute_js", {"code": "return 'court'"}),
                2: ("execute_js", loop),
                4: ("todo", {"action": "read"}),
                5: ("list_js_subscriptions", {}),
                6: ("execute_js", loop),  # stale plan tries to register twice
            }[n]
            yield {0: DeltaToolCall(name=name, json_args=json.dumps(args), tool_call_id=str(n))}

    settings = _settings(tmp_path, dynamic_js={"enabled": True})
    settings.auth.admins = ["Admin"]
    bridge: Any = Bridge()

    def start() -> AgentApplication:
        return AgentApplication(
            settings, V2SnapshotGateway(bridge), model_factory=_model_factory(stream),
            dynamic_code=_gateway(bridge, tmp_path),
        )

    app = start()
    sink = Collector()
    connection = uuid4()
    conversation = await app.ensure_session(connection, "Admin")
    app.submit(connection_id=connection, player_name="Admin", conversation_id=conversation,
               text="搭乒乓球场并启动游戏", sink=sink)
    try:
        await asyncio.wait_for(reached.wait(), 8)
        assert len(calls) == 2, messages_seen[-1][-1800:]
        assert any(isinstance(e, Notice) and "修改当前世界" in e.text for e in sink.events)
        await app.cancel_connection(connection)
        assert not app._store.load("Admin", conversation)
    finally:
        await app.shutdown()

    app = start()
    sink = Collector()
    connection = uuid4()
    try:
        assert (await app.session(connection_id=connection, player_name="Admin",
                                  action="resume", conversation_id=conversation)).ok
        app.submit(connection_id=connection, player_name="Admin", conversation_id=conversation,
                   text="继续刚才的游戏", sink=sink)
        await sink.wait_terminal(1)
        assert isinstance(sink.terminals()[0], RunCompleted)
        assert "搭乒乓球场" in messages_seen[3]
        assert "last_success_tick" in messages_seen[5]
        assert "blocked" in messages_seen[6]
        assert len(calls) == 2
    finally:
        await app.shutdown()


@pytest.mark.parametrize("case", ["success", "business", "partial", "unknown"])
async def test_execution_evidence(tmp_path: Path, case: str) -> None:
    async def respond(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if case == "unknown":
            raise TimeoutError
        return {"result": {
            "ok": case != "partial", "business_ok": case != "business",
            "phase": "running" if case == "partial" else "completed",
            "side_effects": "partial" if case == "partial" else "possible",
            "queue_ms": 2, "execution_ms": 5,
        }}

    bridge: Any = FakeBridge()
    bridge.handler = respond
    outcome = await _gateway(bridge, tmp_path).execute(
        uuid4(), "Admin", code="return 1", mode="function",
    )
    tool = outcome.as_tool_result()
    audit = _audit(tmp_path / "dynamic_js_audit.jsonl")[-1]
    assert tool["ok"] == audit["ok"] == (case == "success")
    assert tool["status"] == audit["status"]
    assert audit["round_trip_ms"] >= 0
    if case == "unknown":
        assert tool["side_effects"] == "possible"
        assert "execution_ms" not in audit
    else:
        assert audit["queue_ms"] == 2 and audit["execution_ms"] == 5
        assert audit["transport_estimate_ms"] >= 0


@pytest.mark.parametrize("failure", ["closed", "invalid", "missing_ok", "bare_failure"])
async def test_lost_or_malformed_receipt_cannot_repeat_write(
    tmp_path: Path, failure: str,
) -> None:
    calls: list[dict[str, Any]] = []
    seen: list[str] = []

    async def respond(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "get_world_identity":
            return {"result": {"ok": True, "world_id": str(uuid4())}}
        assert method == "eval_execute"
        calls.append(params)
        if failure == "closed":
            raise RequestClosedError()
        if failure == "bare_failure":
            return {"result": {"ok": False}}
        return {"result": None if failure == "invalid" else {}}

    async def stream(messages: Any, info: Any) -> AsyncIterator[Any]:
        seen.append(str(messages))
        if len(seen) <= 2:
            yield {0: DeltaToolCall(
                name="execute_js", tool_call_id=str(len(seen)),
                json_args=json.dumps({"code": "return 1", "deployment_id": "ball"}),
            )}
        else:
            yield "需要先核实现场。"

    settings = _settings(tmp_path, dynamic_js={"enabled": True})
    settings.auth.admins = ["Admin"]
    bridge: Any = FakeBridge()
    bridge.handler = respond
    app = AgentApplication(
        settings, V2SnapshotGateway(bridge), model_factory=_model_factory(stream),
        dynamic_code=_gateway(bridge, tmp_path),
    )
    sink = Collector()
    try:
        app.submit(connection_id=uuid4(), player_name="Admin", conversation_id=None,
                   text="搭球场", sink=sink)
        await sink.wait_terminal(1)
        assert isinstance(sink.terminals()[0], RunCompleted)
        assert "unknown" in seen[1] and "blocked" in seen[2]
        assert len(calls) == 1
        audit = _audit(tmp_path / "dynamic_js_audit.jsonl")[-1]
        assert audit["status"] == "unknown" and audit["execution_id"] == calls[0]["request_id"]
    finally:
        await app.shutdown()
