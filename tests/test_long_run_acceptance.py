"""离线验证中途改分与脚本执行证据在玩家事件中的表现。"""

import asyncio
import json
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic_ai.models.function import DeltaToolCall
from test_agent_minimal import (
    Collector,
    _last_tool_return,
    _model_factory,
    _settings,
    _wait_until,
)
from test_dynamic_js_gateway import FakeBridge, _audit, _gateway

from services.agent.agent_core import RunOutcome
from services.agent.application import AgentApplication
from services.agent.contracts import (
    DynamicCodeBinding,
    DynamicCodeOutcome,
    PlayerSnapshotOutcome,
    SnapshotBinding,
    SnapshotStatus,
)
from services.agent.events import Notice, RunCompleted, RunFailed
from services.agent.history import ConversationStore
from services.agent.progress import ProgressRun
from services.gateway.agent_gateway import V2SnapshotGateway
from services.gateway.delivery import TextDelivery
from services.gateway.events import ConnectionEventBus


@pytest.mark.parametrize("case", ["done", "in_progress", "unknown"])
async def test_handoff_before_game_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    entered, release = asyncio.Event(), asyncio.Event()
    cid = uuid4()
    seen: list[dict[str, object]] = []

    class Snapshots(SnapshotBinding):
        async def world_identity(self, connection_id: Any) -> str:
            return str(uuid4())

    class SlowCleanup(DynamicCodeBinding):
        async def cleanup(self, player_name: str, request_id: str) -> DynamicCodeOutcome:
            if not entered.is_set():
                entered.set()
                await release.wait()
            return await super().cleanup(player_name, request_id)

    async def run(agent: Any, *, deps: Any, prompt: str, **kwargs: Any) -> RunOutcome:
        progress = deps.progress
        if prompt == "第一轮":
            await deps.workspace_draft.write_bytes("src/a.ts", b"game")
            status = "in_progress" if case == "in_progress" else "done"
            assert (await progress.update(0, [{"id": "1", "title": "建场", "status": status}]))["ok"]
            if case == "unknown":
                assert (await progress.record({"id": "op", "state": "unknown"}))["ok"]
        else:
            assert not deps.workspace_draft.pending
            assert await deps.workspace_draft.read_bytes("src/a.ts") == b"game"
            seen.append(await progress.read())
        return RunOutcome(success=True, text="ok")

    monkeypatch.setattr("services.agent.application.run_agent", run)
    settings = _settings(tmp_path, workspace={"enabled": True, "root_dir": str(tmp_path / "ws")})
    settings.auth.admins = ["Alice"]
    app = AgentApplication(
        settings, Snapshots(), dynamic_code=SlowCleanup(), model_factory=_model_factory(run),
    )
    sink = Collector()
    try:
        app.submit(connection_id=cid, player_name="Alice", conversation_id=None, text="第一轮", sink=sink)
        await asyncio.wait_for(entered.wait(), 5)
        app.submit(connection_id=cid, player_name="Alice", conversation_id=None, text="第二轮", sink=sink)
        await sink.wait_terminal(2, timeout=1)
        assert all(isinstance(event, RunCompleted) for event in sink.terminals())
        assert seen[0]["goal"] == ("第二轮" if case == "done" else "第一轮")
        assert bool(seen[0]["steps"]) == (case != "done")
        assert bool(seen[0]["unresolved"]) == (case == "unknown")
    finally:
        release.set()
        await app.shutdown()


async def test_steered_panel_done_matches_history(tmp_path: Path) -> None:
    cid = uuid4()
    bus = ConnectionEventBus()
    items: list[dict[str, object]] = []
    delivery = TextDelivery(player_name="Alice", conversation_id="c", bus=bus)

    async def consume() -> None:
        async for item in bus.subscribe():
            items.append(item)
            if item["type"] == "text.delta" and item["text"] == "改前":
                assert app.submit(connection_id=cid, player_name="Alice", conversation_id="c",
                                  text="改口", sink=delivery).reason == "STEERED"
                steered.set()

    steered = asyncio.Event()

    async def stream(messages: Any, info: Any) -> AsyncIterator[str]:
        if not steered.is_set():
            yield "改前"
            await steered.wait()
        else:
            yield "改后"

    settings = _settings(tmp_path)
    app = AgentApplication(settings, SnapshotBinding(), model_factory=_model_factory(stream))
    task = asyncio.create_task(consume())
    try:
        app.submit(connection_id=cid, player_name="Alice", conversation_id="c", text="开局", sink=delivery)
        await _wait_until(lambda: any(item["type"] == "text.done" for item in items))
    finally:
        await app.shutdown()
        bus.close()
        await task
    store = ConversationStore(settings.storage.conversations_dir)
    turn, = store.recent_turns("Alice", "c", limit=1)
    assert [item["text"] for item in items if item["type"] == "text.done"] == [turn["assistant"]] == ["改后"]


async def test_steer_survives_compaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    seen: list[str] = []
    writers: list[int] = []
    save = ProgressRun.steer

    def track(run: ProgressRun, text: str) -> bool:
        writers.append(threading.get_ident())
        return save(run, text)

    monkeypatch.setattr(ProgressRun, "steer", track)

    class Snapshots:
        async def world_identity(self, connection_id: Any) -> str:
            return "test"

        async def fetch_player_snapshot(
            self, connection_id: Any, player_name: str
        ) -> PlayerSnapshotOutcome:
            entered.set()
            await release.wait()
            return PlayerSnapshotOutcome(
                status=SnapshotStatus.OK, target=player_name, data={"scene": "场地" * 1000}
            )

    async def stream(messages: Any, info: Any) -> AsyncIterator[Any]:
        seen.append(str(messages))
        if len(seen) <= 2:
            yield {0: DeltaToolCall(
                name="get_player_snapshot", json_args="{}", tool_call_id=f"read{len(seen)}"
            )}
        else:
            yield "按 5 分验证。" if "先得 5 分" in seen[-1] else "按 11 分验证。"

    settings = _settings(tmp_path, compaction={"trigger_tokens": 300})
    app = AgentApplication(settings, Snapshots(), model_factory=_model_factory(stream))
    connection = uuid4()
    sink = Collector()

    def submit(text: str) -> str:
        return app.submit(connection_id=connection, player_name="Alice",
                          conversation_id=None, text=text, sink=sink).reason

    try:
        assert submit("搭乒乓球场，先得 11 分") == "ACCEPTED"
        await asyncio.wait_for(entered.wait(), 5)
        assert submit("改成先得 5 分") == "STEERED"
        release.set()
        await sink.wait_terminal(1)
        terminal = sink.terminals()[0]
        assert isinstance(terminal, RunCompleted)
        assert "原结果 read1" in seen[-1] and "搭乒乓球场" in seen[-1]
        assert terminal.text == "按 5 分验证。"
        assert len(writers) == 1 and writers[0] != threading.get_ident()
    finally:
        await app.shutdown()


@pytest.mark.parametrize(("case", "notice"), [
    ("success", "已登记游戏回调。"),
    ("business", "脚本执行失败。"),
    ("failed", None),
    ("partial", None),
    ("unknown", None),
])
async def test_player_execution_notices(tmp_path: Path, case: str, notice: str | None) -> None:
    results: list[dict[str, Any]] = []

    async def respond(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "get_world_identity":
            return {"result": {"ok": True, "world_id": str(uuid4())}}
        assert method == "eval_execute"
        if case == "unknown":
            raise TimeoutError
        return {"result": {
            "ok": case not in ("partial", "failed"), "business_ok": case != "business",
            "phase": "running" if case == "partial" else "completed",
            "side_effects": "partial" if case == "partial" else "possible",
            **({"runtime": {"target": "schedule", "deployment_id": "pong", "instance_id": "ball",
                            "execution_id": params["execution_id"], "state": "running"}}
               if case == "success" else {}),
        }}

    async def stream(messages: Any, info: Any) -> AsyncIterator[Any]:
        part = _last_tool_return(messages)
        if part is None:
            yield {0: DeltaToolCall(name="execute_js", tool_call_id="play", json_args=json.dumps({
                "code": "ctx.every('ball', 1, () => 1)", "deployment_id": "pong"
            }))}
        else:
            assert isinstance(part.content, dict)
            results.append(part.content)
            yield "还需要验证实际效果。"

    bridge: Any = FakeBridge()
    bridge.handler = respond
    settings = _settings(tmp_path, dynamic_js={"enabled": True})
    settings.auth.admins = ["Admin"]
    app = AgentApplication(
        settings, V2SnapshotGateway(bridge), model_factory=_model_factory(stream),
        dynamic_code=_gateway(bridge, tmp_path),
    )
    sink = Collector()
    try:
        app.submit(connection_id=uuid4(), player_name="Admin", conversation_id=None,
                   text="启动游戏", sink=sink)
        await sink.wait_terminal(1, timeout=20)  # 首次动态脚本预检需启动 TypeScript。
        assert not isinstance(sink.terminals()[0], RunFailed)
        notices = [e.text for e in sink.events if isinstance(e, Notice)]
        assert notices == ([notice] if notice else [])
        audit = _audit(tmp_path / "dynamic_js_audit.jsonl")[-1]
        assert results[0]["ok"] == audit["ok"] == (case == "success")
        assert results[0]["status"] == audit["status"]
        if case == "business":
            assert results[0]["reason"] == "BUSINESS_FAILED"
            assert results[0]["message"] == "业务执行失败。"
    finally:
        await app.shutdown()


async def test_failed_steer_checkpoint_still_delivers_and_dispatches_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    monkeypatch.setattr(ProgressRun, "steer", lambda self, text: False)
    seen: list[str] = []

    async def stream(messages: Any, info: Any) -> AsyncIterator[Any]:
        seen.append(str(messages))
        if len(seen) == 1:
            entered.set()
            await release.wait()
            yield {0: DeltaToolCall(
                name="execute_js", tool_call_id="write", json_args='{"code":"return 1"}'
            )}
        else:
            part = _last_tool_return(messages)
            assert part is not None and part.tool_call_id == "write"
            assert part.content["status"] == "completed"
            yield "改为 5 分。"

    async def respond(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {"result": {"ok": True, "world_id": str(uuid4())}}

    bridge: Any = FakeBridge()
    bridge.handler = respond
    settings = _settings(tmp_path, dynamic_js={"enabled": True})
    settings.auth.admins = ["Admin"]
    app = AgentApplication(
        settings, V2SnapshotGateway(bridge), model_factory=_model_factory(stream),
        dynamic_code=_gateway(bridge, tmp_path),
    )
    sink = Collector()
    connection = uuid4()
    try:
        app.submit(connection_id=connection, player_name="Admin", conversation_id=None,
                   text="开始搭球场", sink=sink)
        await asyncio.wait_for(entered.wait(), 5)
        result = app.submit(connection_id=connection, player_name="Admin", conversation_id=None,
                            text="改成先得 5 分", sink=sink)
        assert result.reason == "STEERED"
        release.set()
        await sink.wait_terminal(1, timeout=20)  # 首次动态脚本预检需启动 TypeScript。
        terminal = sink.terminals()[0]
        assert isinstance(terminal, RunCompleted)
        assert len(seen) == 2 and seen[-1].count("改成先得 5 分") == 1
        assert _audit(tmp_path / "dynamic_js_audit.jsonl")[-1]["status"] == "executed"
        assert [p["code"] for _, m, p in bridge.calls if m == "eval_execute"] == ["return 1"]
        await _wait_until(lambda: not app._tasks.get((connection, "Admin")))
        notices = [e.text for e in sink.events if isinstance(e, Notice)]
        assert notices.count("进度保存失败。") == 1
        assert not any("进度已保存" in text for text in notices)
    finally:
        await app.shutdown()
