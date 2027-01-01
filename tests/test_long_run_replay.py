"""第 24、25 号会话离线回放：中断、回执丢失与模型主动换用命令。"""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from mcbe_ws_sdk import RemoteCallError, RequestClosedError, RequestTimeoutError
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import DeltaToolCall
from test_agent_minimal import (
    Collector,
    _last_tool_return,
    _model_factory,
    _settings,
    _wait_until,
)
from test_dynamic_js_gateway import FakeBridge, _audit, _gateway

from services.agent.application import AgentApplication
from services.agent.contracts import CommandExecutor, CommandOutcome, CommandStatus, WorldBinding
from services.agent.events import Notice, RunCompleted, RunFailed
from services.gateway.agent_gateway import V2SnapshotGateway

# 真实 TS 预检允许 15 秒冷启动；回放等待不能先于预检本身失败。
_PREFLIGHT_WAIT = 20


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
                5: ("list_js_runtime", {"target": "schedule"}),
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
        await asyncio.wait_for(reached.wait(), _PREFLIGHT_WAIT)
        assert len(calls) == 2, messages_seen[-1][-1800:]
        notices = [e.text for e in sink.events if isinstance(e, Notice)]
        assert notices == []
        await app.cancel_connection(connection)
        assert app._store.recent_turns("Admin", conversation, 1)[0]["status"] == "cancelled"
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
        # 重连恢复时已有目标与工具回执；只查询运行证据不会触发重注册。
        assert "搭乒乓球场" in messages_seen[3] and "<turn_aborted>" not in messages_seen[3]
        assert "execute_js" in messages_seen[3] and "ToolReturnPart" in messages_seen[3]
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
        await sink.wait_terminal(1, timeout=_PREFLIGHT_WAIT)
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
        await sink.wait_terminal(1, timeout=_PREFLIGHT_WAIT)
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
        capabilities=lambda: app._permissions.capabilities("Admin", world_id),
        enabled_tools=frozenset(spec.name for spec in app._chat_tools.enabled),
        allow_commands=settings.agent.dynamic_js.enabled and settings.agent.dynamic_js.allow_commands,
        prompt="查进度",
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
    settings.auth.admins = ["Admin"]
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


# ---------------------------------------------------------------------------
# 第 28 号会话回放：注册不等于生效、测试调度清理与超时后的处置
# ---------------------------------------------------------------------------


async def test_session_31_temporary_binding_recovers_before_reply(tmp_path: Path) -> None:
    world = str(uuid4())
    calls: list[str] = []
    runtime_by_execution: dict[str, dict[str, Any]] = {}
    signal = "world.afterEvents.itemUse"
    code = ('const p = __ev.source; if (p?.name !== "Admin" || '
            '__ev.itemStack?.typeId !== "minecraft:diamond") return; '
            'p.dimension.spawnEntity("minecraft:creeper", p.location);')

    async def respond(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "get_world_identity":
            return {"result": {"ok": True, "world_id": world}}
        calls.append(method)
        if method == "eval_subscribe":
            assert params["temporary"] and params["owner"] == "player:Admin"
            assert params["execution_id"]
            runtime = {"target": "subscription", "execution_id": params["execution_id"],
                       "key": params["key"], "instance_id": "i-sub", "state": "waiting_event",
                       "listeners": 1, "active_tasks": 0, "task_failures": 0,
                       "last_success_tick": None}
            runtime_by_execution[params["execution_id"]] = runtime
            return {"result": {"ok": True, "active": True, "key": params["key"],
                               "signal": params["signal"], "runtime": runtime}}
        if method == "eval_deployment_put":
            assert params["deployment_id"] == "diamond-creeper"
            assert params["signal"] == signal and params["code"] == code
            assert params["player"] == "Admin" and params["execution_id"]
            runtime = {"target": "world", "execution_id": params["execution_id"],
                "deployment_id": "diamond-creeper", "version": 1, "instance_id": "i-world",
                "state": "waiting_event", "listeners": 1, "active_tasks": 0,
                "task_failures": 0, "last_success_tick": None}
            runtime_by_execution[params["execution_id"]] = runtime
            return {"result": {"ok": True, "status": "ready", "version": 1,
                "deployment_id": "diamond-creeper", "runtime": runtime}}
        if method == "eval_registry":
            runtime = runtime_by_execution.get(params["execution_id"])
            return {"result": {"ok": True, "instances": [runtime] if runtime else [], "errors": []}}
        if method == "eval_deployment_list":
            return {"result": {"ok": True, "deployments": [{
                "deployment_id": "diamond-creeper", "runtime_status": "ready",
                "hits": 0, "successes": 0, "failures": 0,
            }]}}
        assert method == "eval_cleanup"
        return {"result": {"ok": True, "removed": 1}}

    async def stream(messages: Any, info: Any) -> AsyncIterator[Any]:
        part = _last_tool_return(messages)
        if part is None:
            name, args = "subscribe_js", {"key": "diamond-creeper", "signal": signal, "code": code}
        elif part.tool_name == "subscribe_js":
            data = part.content["data"]
            assert data["lifetime"] == "turn"
            name = "put_js_deployment"
            args = {"deployment_id": data["key"], "purpose": "gameplay", "signal": signal, "code": code}
        elif part.tool_name == "put_js_deployment":
            assert part.content["data"]["status"] == "ready"
            assert part.content["data"]["effect_verified"] is False
            name, args = "list_js_runtime", {"target": "world"}
        elif part.tool_name == "list_js_runtime":
            row = part.content["data"]["world"]["data"]["deployments"][0]
            if row["runtime_status"] == "ready" and row["hits"] == 0:
                yield "已注册，尚未观测到事件，钻石触发效果未验证。"
            else:
                yield "状态未知。"
            return
        else:
            pytest.fail(f"意外的工具回执：{part.tool_name}")
        assert name in {tool.name for tool in info.function_tools}
        yield {0: DeltaToolCall(name=name, tool_call_id=name, json_args=json.dumps(args))}

    settings = _settings(tmp_path, dynamic_js={"enabled": True, "audit_file": str(tmp_path / "audit.jsonl")})
    settings.auth.admins = ["Admin"]
    bridge: Any = FakeBridge()
    bridge.handler = respond
    gateway = _gateway(bridge, tmp_path)
    connection = uuid4()
    app = AgentApplication(settings, V2SnapshotGateway(bridge), model_factory=_model_factory(stream),
                           dynamic_code=gateway)
    # A standalone app has no HostBusiness. Supply the same live scope the
    # authenticated Admin would have in this one-connection replay.
    gateway.set_fault_listener(app.notify_script_fault, access=lambda cid, player, conversation:
        cid == connection and player == "Admin" and app.active_conversation(cid, player) == conversation)
    sink = Collector()
    try:
        app.submit(connection_id=connection, player_name="Admin", conversation_id=None,
                   text="绑定钻石召唤苦力怕，世界重载后仍要生效。我收到回复后测试。", sink=sink)
        await sink.wait_terminal(1, timeout=_PREFLIGHT_WAIT)
        terminal = sink.terminals()[0]
        assert isinstance(terminal, RunCompleted)
        assert "未验证" in terminal.text and "绑定好了" not in terminal.text
        await _wait_until(lambda: "eval_cleanup" in calls)
        assert calls == ["eval_subscribe", "eval_deployment_put", "eval_deployment_list",
                         "eval_registry", "eval_registry", "eval_cleanup"]
    finally:
        await app.shutdown()


async def test_unverified_deployment_receipt_is_not_reported_as_playing(
    tmp_path: Path,
) -> None:
    """AC5：只有持久化 / 已注册 / scheduled 回执时不得宣称玩法已验证。"""

    world = str(uuid4())
    signal = "system.afterEvents.scriptEventReceive"
    handler = (
        'if (__ev.id !== "court:start") { return; }\n'
        'ctx.every("court-loop", 2, () => { ctx.stop("court-loop"); });'
    )
    busy_loop = (
        'let runs = 0;\n'
        'ctx.every("court-loop", 2, () => {\n'
        '  runs += 1;\n'
        '  if (runs >= 6000) { ctx.stop("court-loop"); }\n'
        '});\n'
        'return { ok: true, planned: 6000 };'
    )
    schedule = {
        "owner": "player:Admin", "deployment_id": "court-loop",
        "key": "court-loop", "kind": "every", "status": "scheduled",
        "last_success_tick": None, "completed": 0, "total": None, "error": None,
    }
    calls: list[tuple[str, dict[str, Any]]] = []
    seen: list[str] = []

    async def respond(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "get_world_identity":
            return {"result": {"ok": True, "world_id": world}}
        calls.append((method, dict(params)))
        if method == "eval_deployment_put":
            return {"result": {
                "ok": True, "deployment_id": params["deployment_id"],
                "signal": params["signal"], "version": 1, "status": "ready",
            }}
        if method == "eval_execute":
            return {"result": {
                "ok": True, "phase": "completed", "side_effects": "possible",
                "queue_ms": 1, "execution_ms": 2, "ticks": 1,
                "schedules": [schedule],
            }}
        if method == "eval_registry":
            return {"result": {
                "ok": True,
                "entries": [{
                    "key": "court-game", "signal": signal, "owner": "player:Admin",
                    "hits": 0, "successes": 0, "failures": 0,
                }],
                "schedules": [schedule],
            }}
        assert method == "eval_cleanup"
        return {"result": {"ok": True, "removed": 0}}

    actions = [
        ("put_js_deployment", {
            "deployment_id": "court-game", "signal": signal, "code": handler,
            "purpose": "gameplay",
        }),
        ("execute_js", {"code": busy_loop, "deployment_id": "court-loop"}),
        ("list_js_runtime", {"target": "schedule"}),
    ]

    async def stream(messages: Any, info: Any) -> AsyncIterator[Any]:
        seen.append(str(messages))
        if actions:
            name, args = actions.pop(0)
            yield {0: DeltaToolCall(
                name=name, json_args=json.dumps(args), tool_call_id=name,
            )}
            return
        part = _last_tool_return(messages)
        assert part is not None and part.tool_name == "list_js_runtime"
        assert isinstance(part.content, dict)
        entry = part.content["data"]["schedule"]["data"]["schedules"][0]
        if entry["completed"] == 0 and entry["last_success_tick"] is None:
            yield (
                "部署已持久化并注册，调度仍是 scheduled、completed 0、没有 "
                "last_success_tick；玩法尚未验证，需要一次真实触发和对局结果。"
            )
        else:
            yield "测试通过，玩法已验证。"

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
                   text="部署打砖块并确认已经能玩", sink=sink)
        await sink.wait_terminal(1, timeout=_PREFLIGHT_WAIT)
        terminal = sink.terminals()[0]
        assert isinstance(terminal, RunCompleted)
        methods = [method for method, _ in calls]
        assert methods == [
            "eval_deployment_put", "eval_execute", "eval_registry",
        ]
        put = calls[0][1]
        assert put["deployment_id"] == "court-game"
        assert calls[1][1]["deployment_id"] == "court-loop"
        # 回执里确实带着可区分“只注册、未触发”的字段。
        assert "'completed': 0" in seen[-1]
        assert "'last_success_tick': None" in seen[-1]
        assert "尚未验证" in terminal.text
        for claim in ("已验证", "测试通过", "游戏已运行", "已经能玩"):
            assert claim not in terminal.text
        # 没有为了“验证”再部署一次或改用新 ID。
        assert [m for m, _ in calls].count("eval_deployment_put") == 1
        assert [m for m, _ in calls].count("eval_execute") == 1
    finally:
        await app.shutdown()


@pytest.mark.parametrize("ending", ["completed", "timeout", "cancelled"])
async def test_temporary_test_schedule_is_cleaned_without_global_wipe(
    tmp_path: Path, ending: str,
) -> None:
    """AC7：测试调度不跨轮，结束时只按 request_id 清理，不动正式部署。"""

    world = str(uuid4())
    finite = (
        'let runs = 0;\n'
        'ctx.every("diag-loop", 10, () => {\n'
        '  runs += 1;\n'
        '  if (runs >= 5) { ctx.stop("diag-loop"); }\n'
        '});\n'
        'return { ok: true, key: "diag-loop", planned: 5 };'
    )
    calls: list[tuple[str, dict[str, Any]]] = []
    deployments: dict[str, int] = {}
    temporary: set[str] = set()
    started = asyncio.Event()

    async def respond(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "get_world_identity":
            return {"result": {"ok": True, "world_id": world}}
        calls.append((method, dict(params)))
        if method == "eval_deployment_put":
            deployments[params["deployment_id"]] = 1
            return {"result": {
                "ok": True, "deployment_id": params["deployment_id"],
                "signal": params["signal"], "version": 1, "status": "ready",
            }}
        if method == "eval_execute":
            assert "deployment_id" not in params
            temporary.add(params.get("turn_id") or params["request_id"])
            started.set()
            return {"result": {
                "ok": True, "phase": "completed", "side_effects": "possible",
                "queue_ms": 1, "execution_ms": 2, "ticks": 1,
                "schedules": [{
                    "key": "diag-loop", "kind": "every", "status": "scheduled",
                    "last_success_tick": None, "completed": 0, "total": None,
                    "error": None,
                }],
            }}
        if method == "eval_cleanup":
            removed = 1 if params["request_id"] in temporary else 0
            temporary.discard(params["request_id"])
            return {"result": {"ok": True, "removed": removed}}
        assert method not in {"eval_deployment_delete", "eval_deployment_disable"}
        raise AssertionError(method)

    async def stream(messages: Any, info: Any) -> AsyncIterator[Any]:
        part = _last_tool_return(messages)
        if part is None:
            yield {0: DeltaToolCall(
                name="put_js_deployment", tool_call_id="put", json_args=json.dumps({
                    "deployment_id": "pong-main",
                    "purpose": "gameplay",
                    "signal": "world.afterEvents.itemUse",
                    "code": 'if (!__ev.source) { return; } ctx.log("used");',
                }),
            )}
        elif part.tool_name == "put_js_deployment":
            yield {0: DeltaToolCall(
                name="execute_js", tool_call_id="temp",
                json_args=json.dumps({"code": finite}),
            )}
        elif ending == "completed":
            yield "有限诊断已注册，5 次后自停；这是临时测试，不会跨轮保留。"
        else:
            await asyncio.Event().wait()

    overrides: dict[str, Any] = {"dynamic_js": {"enabled": True}}
    if ending == "timeout":
        overrides["request_timeout"] = 0.3
    settings = _settings(tmp_path, **overrides)
    settings.auth.admins = ["Admin"]
    bridge: Any = FakeBridge()
    bridge.handler = respond
    app = AgentApplication(
        settings, V2SnapshotGateway(bridge), model_factory=_model_factory(stream),
        dynamic_code=_gateway(bridge, tmp_path),
    )
    sink = Collector()
    connection = uuid4()
    try:
        app.submit(connection_id=connection, player_name="Admin", conversation_id=None,
                   text="先用临时诊断确认循环，再保留正式游戏", sink=sink)
        if ending == "cancelled":
            await asyncio.wait_for(started.wait(), _PREFLIGHT_WAIT)
            assert app.request_stop(connection, "Admin")
        await sink.wait_terminal(1, timeout=_PREFLIGHT_WAIT)
        terminal = sink.terminals()[0]
        assert isinstance(terminal, (RunCompleted, RunFailed))
        if ending == "completed":
            assert isinstance(terminal, RunCompleted)
        elif ending == "timeout":
            assert isinstance(terminal, RunFailed) and terminal.code == "REQUEST_TIMEOUT"
        else:
            assert isinstance(terminal, RunFailed) and terminal.code == "CANCELLED"
        await _wait_until(
            lambda: any(method == "eval_cleanup" for method, _ in calls), timeout=5,
        )

        methods = [method for method, _ in calls]
        assert methods[0] == "eval_deployment_put"
        assert "eval_deployment_delete" not in methods
        assert "eval_deployment_disable" not in methods
        assert methods.count("eval_cleanup") == 1
        cleanup = next(params for method, params in calls if method == "eval_cleanup")
        assert cleanup == {"owner": "player:Admin", "request_id": terminal.response_id}
        # 只清理了本轮临时调度；正式跨轮部署仍在。
        assert temporary == set()
        assert deployments == {"pong-main": 1}
        execute = next(params for method, params in calls if method == "eval_execute")
        assert "deployment_id" not in execute
        assert "ctx.every" in execute["code"] and "ctx.stop" in execute["code"]
    finally:
        await app.shutdown()


async def test_timeout_with_failed_queries_reports_unknown_without_new_ids(
    tmp_path: Path,
) -> None:
    """AC8：回执超时且查询失败时，不换名重部署，不循环无信息增量的测试。"""

    world = str(uuid4())
    signal = "system.afterEvents.scriptEventReceive"
    receipts: list[tuple[str, dict[str, Any]]] = []
    calls: list[tuple[str, dict[str, Any]]] = []
    deployment_ids: list[str] = []

    async def respond(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "get_world_identity":
            return {"result": {"ok": True, "world_id": world}}
        calls.append((method, dict(params)))
        if method == "eval_deployment_put":
            deployment_ids.append(params["deployment_id"])
            raise RequestTimeoutError("req-unknown")
        if method in {"eval_registry", "eval_deployment_list"}:
            raise RemoteCallError(
                "req-query", code="HANDLER_FAILED", message="invalid handler result",
            )
        assert method == "eval_cleanup"
        return {"result": {"ok": True, "removed": 0}}

    actions = [
        ("put_js_deployment", {
            "deployment_id": "breakout", "signal": signal,
            "purpose": "gameplay",
            "code": 'if (__ev.id !== "breakout:tick") { return; }',
        }),
        ("list_js_runtime", {"target": "schedule"}),
        ("list_js_runtime", {"target": "world"}),
    ]

    async def stream(messages: Any, info: Any) -> AsyncIterator[Any]:
        part = _last_tool_return(messages)
        if part is not None:
            assert isinstance(part.content, dict)
            receipts.append((part.tool_name, part.content))
        if actions:
            name, args = actions.pop(0)
            yield {0: DeltaToolCall(
                name=name, json_args=json.dumps(args), tool_call_id=name,
            )}
            return
        yield (
            "部署回执超时，状态未知。可能是请求未送达、脚本没有执行，也可能已经"
            "持久化、只是回执丢失；订阅与部署列表查询都失败了，暂时无法区分。"
            "下一步：重载后用原 ID breakout 再核对，不新建同用途 ID。"
        )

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
                   text="打砖块还是没起来，再试试", sink=sink)
        await sink.wait_terminal(1, timeout=_PREFLIGHT_WAIT)
        terminal = sink.terminals()[0]
        assert isinstance(terminal, RunCompleted)
        methods = [method for method, _ in calls]
        assert methods == [
            "eval_deployment_put", "eval_registry", "eval_deployment_list",
        ]
        first = receipts[0]
        assert first[0] == "put_js_deployment"
        assert first[1]["status"] == "unknown"
        assert first[1]["reason"] == "TIMEOUT"
        assert first[1]["side_effects"] == "possible"
        assert receipts[1][1]["data"]["schedule"]["reason"] == "HANDLER_FAILED"
        assert receipts[2][1]["data"]["world"]["reason"] == "HANDLER_FAILED"
        # 只保留原始 ID，没有 brick1 / brick2 之类的新部署。
        assert deployment_ids == ["breakout"]
        for _method, params in calls:
            if "deployment_id" in params:
                assert params["deployment_id"] == "breakout"
        writes = {
            "eval_deployment_put", "eval_execute", "eval_subscribe",
            "eval_deployment_delete", "eval_deployment_disable",
        }
        assert len([method for method, _ in calls if method in writes]) == 1
        # 每个失败的查询只试一次，不循环。
        assert methods.count("eval_registry") == 1
        assert methods.count("eval_deployment_list") == 1

        assert "状态未知" in terminal.text
        assert "没有执行" in terminal.text and "回执丢失" in terminal.text
        assert "下一步" in terminal.text and "breakout" in terminal.text
        for claim in ("正在运行", "已停止", "任务未执行", "测试通过", "已验证"):
            assert claim not in terminal.text
    finally:
        await app.shutdown()
