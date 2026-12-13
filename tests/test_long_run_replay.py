"""第 24、25 号会话离线回放：中断、回执丢失与模型主动换用命令。"""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from mcbe_ws_sdk import RequestClosedError, RequestTimeoutError
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import DeltaToolCall
from test_agent_minimal import Collector, _last_tool_return, _model_factory, _settings
from test_dynamic_js_gateway import FakeBridge, _audit, _gateway

from services.agent.application import AgentApplication
from services.agent.contracts import CommandExecutor, CommandOutcome, CommandStatus, WorldBinding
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
        elif n == 6:
            yield "循环已在运行，还需要实际移动球拍。"
        else:
            name, args = {
                1: ("execute_js", {"code": "return 'court'"}),
                2: ("execute_js", loop),
                4: ("todo", {"action": "read"}),
                5: ("list_js_subscriptions", {}),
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
        notices = [e.text for e in sink.events if isinstance(e, Notice)]
        assert not any("修改当前世界" in text for text in notices)
        assert any("尚未收到确切结果" in text for text in notices) == lost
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
        # 调用 todo 后才能看到中断轮的目标；只查询运行证据不会触发重注册。
        assert "搭乒乓球场" not in messages_seen[3]
        assert "搭乒乓球场" in messages_seen[4]
        assert "last_success_tick" in messages_seen[5]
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
async def test_new_model_call_after_lost_or_malformed_receipt(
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
        assert "unknown" in seen[1] and "blocked" not in seen[2]
        assert len(calls) == 2 and calls[0]["request_id"] != calls[1]["request_id"]
        audits = _audit(tmp_path / "dynamic_js_audit.jsonl")
        assert [row["status"] for row in audits] == ["unknown", "unknown"]
        assert [row["execution_id"] for row in audits] == [call["request_id"] for call in calls]
    finally:
        await app.shutdown()


@pytest.mark.parametrize(("probe", "instruction"), [
    (True, "继续"),
    (False, "直接用fill命令，角点改为 -18 -61 2 和 0 -61 -11"),
])
async def test_session_25_timeout_then_fill(
    tmp_path: Path, probe: bool, instruction: str,
) -> None:
    world_id = str(uuid4())
    floor = "dimension.getBlock({x:-18,y:-61,z:2})?.setType('minecraft:stone')"
    lookup = "return dimension.getBlock({x:-18,y:-61,z:2})?.typeId"
    check = "testforblock -18 -61 2 stone"
    fill = "fill -18 -61 2 0 -61 -11 stone"
    dispatched: list[str] = []
    requests: list[str] = []
    receipts: list[dict[str, Any]] = []
    actions = [("execute_js", {"code": floor})]
    if probe:
        actions.extend([("execute_js", {"code": lookup}), ("run_command", {"command": check})])

    async def respond(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "get_world_identity":
            return {"result": {"ok": True, "world_id": world_id}}
        if method == "eval_execute":
            dispatched.append(params["code"])
            if params["code"] == floor:
                raise RequestTimeoutError("p.test.25")
        return {"result": {"ok": True, "phase": "completed"}}

    class World(WorldBinding):
        async def run_command(
            self, connection_id: UUID, player_name: str, *, command: str, executor: CommandExecutor,
        ) -> CommandOutcome:
            assert player_name == "Admin" and executor == CommandExecutor.SERVER
            dispatched.append(command)
            return CommandOutcome(CommandStatus.OK, executor, command, success_count=1)

    async def stream(messages: Any, info: Any) -> AsyncIterator[Any]:
        requests.append(str(messages))
        if part := _last_tool_return(messages):
            assert isinstance(part.content, dict)
            receipts.append(part.content)
        if actions:
            name, args = actions.pop(0)
            yield {0: DeltaToolCall(
                name=name, json_args=json.dumps(args), tool_call_id=str(len(requests)),
            )}
        else:
            yield "脚本效果未知。"

    settings = _settings(tmp_path, dynamic_js={"enabled": True})
    settings.auth.admins = ["Admin"]
    bridge: Any = FakeBridge()
    bridge.handler = respond

    def start() -> AgentApplication:
        return AgentApplication(
            settings, V2SnapshotGateway(bridge), model_factory=_model_factory(stream),
            dynamic_code=_gateway(bridge, tmp_path), world=World(),
        )

    async def turn(text: str) -> None:
        sink = Collector()
        app.submit(connection_id=connection, player_name="Admin", conversation_id=conversation,
                   text=text, sink=sink)
        await sink.wait_terminal(1)
        assert isinstance(sink.terminals()[0], RunCompleted)

    app = start()
    connection = uuid4()
    conversation = await app.ensure_session(connection, "Admin")
    try:
        await turn("铺地，角点 -18 -61 2 和 0 -61 -11" if probe else "把旧场地铺成石头")
        timeout = receipts[0]
        assert timeout["ok"] is False and timeout["status"] == "unknown"
        assert timeout["reason"] == "TIMEOUT" and timeout["side_effects"] == "possible"
    finally:
        await app.shutdown()

    before_fill = [floor, lookup, check] if probe else [floor]
    assert dispatched == before_fill
    cancels = [params for _, method, params in bridge.calls if method == "eval_cancel"]
    assert cancels == [{"id": "p.test.25", "request_id": timeout["data"]["execution_id"]}]
    app = start()
    connection = uuid4()
    try:
        assert (await app.session(
            connection_id=connection, player_name="Admin", action="resume",
            conversation_id=conversation,
        )).ok
        await turn("进度如何？")
        assert dispatched == before_fill
        actions.append(("run_command", {"command": fill}))
        await turn(instruction)
        assert dispatched == [*before_fill, fill]
        assert receipts[-1]["ok"] and receipts[-1]["command"] == fill
        assert not any("待续目标" in req or "先读 todo" in req for req in requests)
    finally:
        await app.shutdown()

    run = await app._progress.bind(
        world_id=world_id, player_name="Admin", conversation_id=conversation,
        is_admin=True, prompt="查进度",
    )
    assert [op["state"] for op in run.task.operations] == [
        "unknown", *(["acknowledged"] * (len(dispatched) - 1)),
    ]


async def test_resume_old_history_preserves_evidence_not_obsolete_instructions(
    tmp_path: Path,
) -> None:
    seen: list[str] = []

    async def stream(messages: Any, info: Any) -> AsyncIterator[Any]:
        seen.append(str(messages))
        yield "上次脚本效果未知，后面的命令未下发。"

    settings = _settings(tmp_path)
    app = AgentApplication(settings, V2SnapshotGateway(FakeBridge()), model_factory=_model_factory(stream))
    connection = uuid4()
    conversation = await app.ensure_session(connection, "Admin")
    old = "未确认续做，本轮只读。"
    returns = [
        ToolReturnPart("read_skill", {
            "ok": True, "status": "loaded", "name": "dynamic-js", "instructions": "无法确认就停止写入",
        }, tool_call_id="skill"),
        ToolReturnPart("execute_js", {
            "ok": False, "status": "unknown", "reason": "TIMEOUT", "side_effects": "possible",
        }, tool_call_id="js"),
        ToolReturnPart("run_command", {
            "ok": False, "status": "blocked", "message": old,
        }, tool_call_id="cmd"),
    ]
    app._store.append_turn(
        "Admin", conversation, run_id="previous", user="铺地", assistant="效果未知", usage={},
        messages=[
            ModelRequest([UserPromptPart("铺地")], instructions="玩家说继续时先读 todo"),
            ModelResponse([ToolCallPart(p.tool_name, {}, tool_call_id=p.tool_call_id) for p in returns]),
            ModelRequest(returns),
            ModelResponse([TextPart("效果未知")]),
        ],
    )
    sink = Collector()
    try:
        app.submit(connection_id=connection, player_name="Admin", conversation_id=conversation,
                   text="刚才做到哪了？", sink=sink)
        await sink.wait_terminal(1)
        assert isinstance(sink.terminals()[0], RunCompleted)
        assert old not in seen[0] and "先读 todo" not in seen[0] and "无法确认就停止写入" not in seen[0]
        assert "TIMEOUT" in seen[0] and "possible" in seen[0] and "未下发" in seen[0]
        assert old in str(app._store.load("Admin", conversation))
    finally:
        await app.shutdown()
