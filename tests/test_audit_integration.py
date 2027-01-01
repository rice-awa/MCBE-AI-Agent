"""真实数据通路：产品启动配置 + FunctionModel（不上网）写入本地审计库。"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic_ai.messages import ToolReturnPart
from pydantic_ai.models.function import (
    DeltaThinkingPart,
    DeltaToolCall,
    FunctionModel,
)

from config import observability
from config.settings import Settings
from services.agent import agent_core
from services.agent.application import AgentApplication
from services.agent.contracts import PlayerSnapshotOutcome, SnapshotStatus
from services.agent.events import RunCompleted, ToolStatus
from tools.audit.server import build_context, build_trajectory
from tools.audit.store import AuditStore

ROOT = Path(__file__).resolve().parents[1]

_SUBPROCESS_RUN = r"""
import asyncio
import json
from pathlib import Path
import os
from uuid import uuid4

import logfire
from pydantic_ai.messages import ToolReturnPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from config.observability import setup_logfire
from config.settings import LogfireConfig, Settings
from services.agent.agent_core import build_agent, run_agent
from services.agent.contracts import PlayerSnapshotOutcome, SnapshotStatus, WorldBinding
from services.agent.tools import AgentDeps, ToolManager
from services.agent.wiki import UnavailableWikiGateway


class Snapshots:
    async def fetch_player_snapshot(self, connection_id, player_name):
        return PlayerSnapshotOutcome(
            status=SnapshotStatus.OK,
            target=player_name,
            data={"position": "1, 2, 3"},
            message="",
        )


def last_tool(messages):
    for message in reversed(messages):
        for part in reversed(getattr(message, "parts", ())):
            if isinstance(part, ToolReturnPart):
                return part
    return None


async def stream(messages, info):
    with Path(os.environ["AUDIT_DB"] + ".inputs").open("a") as capture:
        capture.write(json.dumps({
            "instructions": info.instructions,
            "tools": [t.name for t in info.function_tools],
            "parts": [[p.part_kind, getattr(p, "tool_call_id", None), getattr(p, "content", None)]
                      for m in messages for p in m.parts],
        }) + "\n")
    if last_tool(messages) is None:
        yield {0: DeltaToolCall(name="get_player_snapshot", json_args="{}", tool_call_id="c1")}
        return
    yield "你在 1, 2, 3。"


async def main():
    settings = Settings(
        logfire=LogfireConfig(
            audit_db=os.environ["AUDIT_DB"],
            send_to_logfire="never",
            console=False,
            send_logs=False,
        )
    )
    assert setup_logfire(settings) is True
    agent = build_agent(
        settings,
        instructions="你是测试助手。",
        tools=ToolManager.from_settings(settings.agent),
    )
    model = FunctionModel(stream_function=stream, model_name="real-model")
    outcome = await run_agent(
        agent,
        model=model,
        model_settings=None,
        prompt="我在哪",
        history=[],
        deps=AgentDeps(
            connection_id=uuid4(),
            player_name="Alex",
            snapshots=Snapshots(),
            world=WorldBinding(),
            wiki=UnavailableWikiGateway(),
        ),
        settings=settings,
        sink=None,
        player_name="Alex",
        conversation_id="conv-x",
        response_id="req-real",
        provider_name="main",
    )
    assert outcome.success
    logfire.shutdown(flush=True)


asyncio.run(main())
"""


def test_product_setup_writes_a_real_run(tmp_path: Path) -> None:
    """setup_logfire 默认审计配置能把一次真实 span 写入 SQLite。"""

    db = tmp_path / "audit.sqlite3"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env["AUDIT_DB"] = str(db)
    env.pop("LOGFIRE_TOKEN", None)
    env.pop("MCBE_AUDIT_DB", None)
    result = subprocess.run(
        [sys.executable, "-c", _SUBPROCESS_RUN],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr

    store = AuditStore(db)
    try:
        listing = store.list_requests()
        assert listing["total"] == 1
        request = listing["items"][0]
        assert request["id"] == "req-real"
        assert request["player"] == "Alex"
        assert request["conversation"] == "conv-x"
        assert request["provider"] == "main"
        assert request["model"] == "real-model"
        assert request["status"] == "ok"
        assert request["tool_call_count"] == 1
        assert request["input_preview"] == "我在哪"
        assert "1, 2, 3" in request["output_text"]
        assert {
            span["operation"] for span in store.get_spans(request["trace_id"])
        } == {"invoke_agent", "chat", "execute_tool"}
        captured = [json.loads(line) for line in Path(str(db) + ".inputs").read_text().splitlines()]
        chats = [s for s in store.get_spans(request["trace_id"]) if s["operation"] == "chat"]
        assert len(captured) == len(chats) == 2
        for span, actual in zip(chats, captured, strict=True):
            context = build_context(store, "req-real", span["span_id"])
            assert context and not context["missing"]
            values = context["values"]
            assert [t["value"]["name"] for t in values["tools"]] == actual["tools"]
            assert values["instructions"][0]["value"]["content"] == actual["instructions"]
            labels = {"text": "user-prompt", "tool_call": "tool-call", "tool_call_response": "tool-return"}
            parts = [r["value"] for r in values["messages"]]
            assert [[labels[p["type"]], p.get("id"), p.get("content", p.get("result"))]
                    for p in parts] == actual["parts"]
        trajectory = build_trajectory(store, "req-real")
        assert trajectory
        tool, = [s for s in trajectory["steps"] if s["kind"] == "tool"]
        assert tool["model_result"] == captured[1]["parts"][-1][2]
        assert "message" in tool["result"] and "message" not in tool["model_result"]
    finally:
        store.close()


class _Snapshots:
    async def fetch_player_snapshot(
        self, connection_id, player_name
    ) -> PlayerSnapshotOutcome:
        return PlayerSnapshotOutcome(
            status=SnapshotStatus.OK,
            target=player_name,
            data={"position": "0, 64, 0"},
            message="",
        )


async def _stream(messages, info):
    yield "收到。"


async def _stream_with_tool(messages, info):
    """第一轮调用只读世界工具，拿到结果后再回答。"""

    for message in reversed(messages):
        for part in reversed(getattr(message, "parts", ())):
            if isinstance(part, ToolReturnPart):
                yield "你在 0, 64, 0。"
                return
    yield "先查坐标。"
    yield {
        0: DeltaToolCall(
            name="get_player_snapshot", json_args="{}", tool_call_id="c1"
        )
    }


async def _stream_with_thinking(messages, info):
    yield {0: DeltaThinkingPart(content="先想")}
    yield {0: DeltaThinkingPart(content="一想。")}
    yield "你在 0, 64, 0。"


async def _exercise_app(app: AgentApplication, store: AuditStore) -> None:
    await app.start()
    finished = asyncio.Event()

    async def sink(event) -> None:
        if isinstance(event, RunCompleted):
            finished.set()

    try:
        result = app.submit(
            connection_id=uuid4(),
            player_name="Alex",
            conversation_id="conv-app",
            text="你好",
            sink=sink,
        )
        assert result.accepted
        running = store.get_request(result.response_id)
        assert running is not None
        assert running["status"] == "running"

        await asyncio.wait_for(finished.wait(), timeout=10)
        done = store.get_request(result.response_id)
        assert done is not None
        assert done["status"] == "ok"
        assert done["player"] == "Alex"
        assert done["conversation"] == "conv-app"
        assert done["provider"] == app._settings.default_provider
        assert done["output_text"] == "收到。"
    finally:
        await app.shutdown()


def test_agent_application_records_running_then_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Host 受理即写 running；运行结束写终态，不依赖 span 导出时序。"""

    store = AuditStore(tmp_path / "audit.sqlite3")
    monkeypatch.setattr(observability, "_audit_store", store)
    try:
        app = AgentApplication(
            Settings.model_validate({"agent": {"mcp": {"enabled": False}}}),
            _Snapshots(),
            model_factory=lambda config: FunctionModel(
                stream_function=_stream, model_name="app-model"
            ),
        )
        asyncio.run(_exercise_app(app, store))
    finally:
        store.close()


async def _exercise_tool_run(app: AgentApplication, store: AuditStore, *, steer: bool = False) -> str:
    await app.start()
    finished = asyncio.Event()

    connection_id = uuid4()
    conversation_id = f"conv-step-{uuid4().hex[:8]}"

    async def sink(event) -> None:
        if steer and isinstance(event, ToolStatus) and event.state == "started":
            app.submit(
                connection_id=connection_id,
                player_name="Alex",
                conversation_id=conversation_id,
                text="只说坐标",
                sink=sink,
            )
        if isinstance(event, RunCompleted):
            finished.set()

    try:
        result = app.submit(
            connection_id=connection_id,
            player_name="Alex",
            # 每次用新会话：历史里已有工具结果时，模型不会再调用工具。
            conversation_id=conversation_id,
            text="我在哪",
            sink=sink,
        )
        assert result.accepted
        await asyncio.wait_for(finished.wait(), timeout=10)
        return result.response_id
    finally:
        await app.shutdown()


def test_agent_application_writes_step_events_during_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """运行期间审计库能看到工具 started / finished 与正文增量。"""

    store = AuditStore(tmp_path / "audit.sqlite3")
    monkeypatch.setattr(observability, "_audit_store", store)
    try:
        app = AgentApplication(
            Settings.model_validate({"agent": {"mcp": {"enabled": False}}}),
            _Snapshots(),
            model_factory=lambda config: FunctionModel(
                stream_function=_stream_with_tool, model_name="app-model"
            ),
        )
        request_id = asyncio.run(_exercise_tool_run(app, store, steer=True))

        events = store.get_events(request_id)
        types = [event["type"] for event in events]
        assert types[0] == "request.started"
        assert "step.tool_started" in types
        assert "step.tool_finished" in types
        assert "step.text" in types
        prompts = [
            e["payload"]["text"] for e in events
            if e["type"] == "step.steered" and e["payload"].get("text")
        ]
        assert prompts == ["只说坐标"]
        # 事件按产生顺序排列，工具开始早于工具结束。
        assert types.index("step.tool_started") < types.index("step.tool_finished")

        started = next(e for e in events if e["type"] == "step.tool_started")
        assert started["payload"]["tool"] == "get_player_snapshot"
        assert started["payload"]["call_id"] == "c1"
        assert started["payload"]["channel"] == "addon"
        assert started["payload"]["t0"] > 0

        finished = next(e for e in events if e["type"] == "step.tool_finished")
        assert finished["payload"]["outcome"] == "success"
        assert finished["payload"]["t1"] >= finished["payload"]["t0"]
        assert finished["payload"]["duration_ms"] >= 0
        assert finished["payload"]["result"]["status"] == "ok"

        texts = [e["payload"] for e in events if e["type"] == "step.text"]
        assert [(p["kind"], p["index"], p["delta"]) for p in texts] == [
            ("text", 0, "先查坐标。"),
            ("text", 1, "你在 0, 64, 0。"),
        ]
        assert types.index("step.text") < types.index("step.tool_started")
    finally:
        store.close()


def test_agent_application_records_think_block_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """思考 part 的 started / finished 事件带真实块时钟。"""

    store = AuditStore(tmp_path / "audit.sqlite3")
    monkeypatch.setattr(observability, "_audit_store", store)
    try:
        app = AgentApplication(
            Settings.model_validate({"agent": {"mcp": {"enabled": False}}}),
            _Snapshots(),
            model_factory=lambda config: FunctionModel(
                stream_function=_stream_with_thinking, model_name="app-model"
            ),
        )
        request_id = asyncio.run(_exercise_tool_run(app, store))

        events = store.get_events(request_id)
        types = [event["type"] for event in events]
        assert "step.think_started" in types
        assert "step.think_finished" in types
        assert types.index("step.think_started") < types.index("step.think_finished")

        started = next(e for e in events if e["type"] == "step.think_started")
        assert started["payload"]["index"] == 0
        assert started["payload"]["t0"] > 0

        finished = next(e for e in events if e["type"] == "step.think_finished")
        assert finished["payload"]["index"] == 0
        assert finished["payload"]["t1"] >= finished["payload"]["t0"]
        assert finished["payload"]["duration_ms"] >= 0
        assert "interrupted" not in finished["payload"]
    finally:
        store.close()


def test_agent_application_writes_no_step_events_without_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """审计关闭时回调是 None：产品路径照常，不产生任何事件。"""

    monkeypatch.setattr(observability, "_audit_store", None)
    app = AgentApplication(
        Settings.model_validate({"agent": {"mcp": {"enabled": False}}}),
        _Snapshots(),
        model_factory=lambda config: FunctionModel(
            stream_function=_stream_with_tool, model_name="app-model"
        ),
    )
    assert observability.step_event_recorder("req-x") is None
    asyncio.run(_exercise_tool_run(app, AuditStore(tmp_path / "unused.sqlite3")))


def test_step_text_buffer_merges_deltas_within_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """文本增量按 ~150ms 合并，不每个 token 一条。"""

    clock = {"now": 0.0}
    monkeypatch.setattr(agent_core, "_monotonic", lambda: clock["now"])
    emitted: list[tuple[str, dict]] = []
    buffer = agent_core._StepTextBuffer(
        lambda event_type, payload: emitted.append((event_type, dict(payload)))
    )

    for chunk in ("你", "在", "主", "世", "界"):
        buffer.add("text", 0, chunk)
    assert emitted == []  # 窗口内不刷

    clock["now"] = agent_core.STEP_TEXT_FLUSH_SECONDS + 0.01
    buffer.add("text", 0, "。")
    assert len(emitted) == 1
    assert emitted[0][0] == "step.text"
    assert emitted[0][1] == {"kind": "text", "index": 0, "delta": "你在主世界。"}

    # 不同 kind / index 各自合并，flush 一次全部发出。
    buffer.add("thinking", 0, "想")
    buffer.add("text", 0, "再")
    buffer.flush()
    assert [payload["kind"] for _, payload in emitted[1:]] == ["thinking", "text"]

    # 审计关闭（None）时完全不产出。
    quiet = agent_core._StepTextBuffer(None)
    quiet.add("text", 0, "x")
    quiet.flush()


def test_audit_callback_failures_never_break_the_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """回调抛异常时静默降级：Agent 轮次仍然成功。"""

    def boom(event_type: str, payload: dict) -> None:
        raise RuntimeError("audit down")

    store = AuditStore(tmp_path / "audit.sqlite3")
    monkeypatch.setattr(observability, "_audit_store", store)
    try:
        app = AgentApplication(
            Settings.model_validate({"agent": {"mcp": {"enabled": False}}}),
            _Snapshots(),
            model_factory=lambda config: FunctionModel(
                stream_function=_stream_with_tool, model_name="app-model"
            ),
        )
        monkeypatch.setattr(
            observability, "step_event_recorder", lambda request_id: boom
        )
        request_id = asyncio.run(_exercise_tool_run(app, store))
        assert store.get_request(request_id)["status"] == "ok"
    finally:
        store.close()


@pytest.mark.parametrize("status", ["ok", "unknown", "failed", "denied"])
async def test_command_receipt_and_stage_timings(tmp_path, monkeypatch, status):
    from services.agent.contracts import CommandOutcome, CommandStatus

    class Snapshots(_Snapshots):
        async def world_identity(self, connection_id):
            return "world-1"

    class World:
        async def run_command(self, connection_id, player_name, *, command, executor):
            assert player_name == "Alex"
            assert status != "denied"
            await asyncio.sleep(0.012)
            return CommandOutcome(CommandStatus(status), executor, command)

    async def stream(messages, info):
        if any(isinstance(p, ToolReturnPart) for m in messages for p in m.parts):
            yield "收到。"
            return
        yield {0: DeltaToolCall(name="run_command", json_args='{"command":"list"}',
                                tool_call_id="cmd")}

    store = AuditStore(tmp_path / "audit.sqlite3")
    monkeypatch.setattr(observability, "_audit_store", store)
    settings = Settings.model_validate({
        "agent": {"mcp": {"enabled": False}, "command_denylist": ["list"] if status == "denied" else []},
        "permissions": {"file": str(tmp_path / "permissions.json")},
        "storage": {"conversations_dir": str(tmp_path / "history")},
    })
    settings.permissions.path.write_text('{"users":{"Alex":{"role":"builder"}}}')
    app = AgentApplication(settings, Snapshots(), world=World(),
                           model_factory=lambda config: FunctionModel(stream_function=stream))
    try:
        request = await _exercise_tool_run(app, store)
        events = {e["type"]: e["payload"] for e in store.get_events(request)}
        assert events["step.tool_started"]["channel"] == "server"
        step = events["step.tool_finished"]
        assert step["result"]["status"] == status
        assert step["outcome"] == ("success" if status == "ok" else "failed")
        assert step["business_status"] == status
        assert step["call_outcome"] == "success"
        stages = step["timings_ms"]
        assert {"lock_wait", "intent", "receipt"} <= stages.keys()
        assert sum(stages.values()) == pytest.approx(step["duration_ms"], abs=0.1)
        if status == "denied":
            assert "gateway" not in stages
        else:
            assert stages["gateway"] >= 10
    finally:
        store.close()
