"""同连接的两个请求复用调用 ID，模型和审计仍应各自看到正确的入口与回执。"""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from mcbe_ws_sdk import NegotiatedConnection
from pydantic_ai.messages import ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel
from test_dynamic_js_gateway import FakeBridge
from test_workspace_execution import binary as binary

from config import observability
from config.settings import Settings
from services.agent.application import AgentApplication
from services.agent.contracts import SnapshotBinding
from services.agent.events import AgentEvent, RunCompleted, RunFailed
from services.gateway.dynamic_code import V2DynamicCodeGateway
from tools.audit.store import AuditStore


async def test_independent_entries_share_neither_receipts_nor_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, binary: Path,
) -> None:
    world = str(uuid4())
    connection = uuid4()
    players = {"Alice": "snake", "Bob": "reflex"}
    settings = Settings.model_validate({
        "auth": {"admins": list(players)},
        "storage": {"conversations_dir": str(tmp_path / "history")},
        "agent": {
            "mcp": {"enabled": False},
            "workspace": {"enabled": True, "root_dir": str(tmp_path / "ws"),
                          "export": {"esbuild_path": str(binary)}},
            "dynamic_js": {"enabled": True, "audit_file": str(tmp_path / "js.jsonl")},
        },
    })
    store = AuditStore(tmp_path / "audit.sqlite3")
    monkeypatch.setattr(observability, "_audit_store", store)

    class Bridge(FakeBridge):
        async def ready(self, connection_id: UUID) -> NegotiatedConnection:
            assert connection_id == connection
            return NegotiatedConnection("MCBEWS/2", frozenset({"stream/1", "metadata/1"}))

    bridge = Bridge()
    drafts_ready = asyncio.Barrier(2)
    observed: dict[str, dict[str, Any]] = {}
    finished: asyncio.Queue[RunCompleted | RunFailed] = asyncio.Queue()

    class Snapshots(SnapshotBinding):
        async def world_identity(self, connection_id: UUID) -> str:
            return world

    async def respond(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method != "eval_execute":
            return {"result": {"ok": True}}
        if params["deployment_id"] == "snake":
            return {"result": {"ok": False, "reason": "GUARD_REJECTED", "phase": "not_started",
                               "queue_ms": 1, "execution_ms": 0}}
        return {"result": {"ok": True, "phase": "completed", "runtime": {
            "target": "schedule", "deployment_id": "reflex", "state": "running",
            "instance_id": "reflex-1", "execution_id": params["execution_id"],
        }}}

    async def stream(messages: Any, info: Any) -> AsyncIterator[Any]:
        parts = [p for m in messages for p in m.parts]
        game = next(p.content for p in parts if isinstance(p, UserPromptPart))
        results = [p.content for p in parts if isinstance(p, ToolReturnPart)]
        entry = f"src/{game}.ts"
        if not results:
            source = ('import { ctx } from "@minecraft/agent";\n'
                      f'ctx.every("{game}", 10, () => console.warn("{game}"));')
            args = {"path": entry, "content": source}
            yield {0: DeltaToolCall("write_file", json.dumps(args), tool_call_id="write")}
        elif len(results) == 1:
            await drafts_ready.wait()
            args = {"entry": entry, "deployment_id": game}
            yield {0: DeltaToolCall("run_workspace", json.dumps(args), tool_call_id="run")}
        else:
            observed[game] = results[-1]
            yield "已核对回执。"

    async def sink(event: AgentEvent) -> None:
        if isinstance(event, RunCompleted | RunFailed):
            finished.put_nowait(event)

    bridge.handler = respond
    app = AgentApplication(
        settings, Snapshots(), dynamic_code=V2DynamicCodeGateway(bridge, settings),
        model_factory=lambda _: FunctionModel(stream_function=stream),
    )
    try:
        await app.start()
        for player, game in players.items():
            assert app.submit(connection_id=connection, player_name=player, conversation_id=None,
                              text=game, sink=sink).accepted
        for _ in players:
            done = await asyncio.wait_for(finished.get(), 20)
            assert isinstance(done, RunCompleted), done
            game = players[done.player_name]
            events = store.get_events(done.response_id)
            ready, = [e["payload"] for e in events if e["type"] == "step.bridge_ready"]
            assert ready["features"] == ["metadata/1", "stream/1"] and ready["version"] == "MCBEWS/2"
            start, end = [e["payload"] for e in events if e["payload"].get("call_id") == "run"
                          and e["type"] in {"step.tool_started", "step.tool_finished"}]
            assert start["args"]["entry"] == f"src/{game}.ts"
            raw = end["result"]
            model = observed[game]
            assert raw["deployment_id"] == model["deployment_id"] == game
            assert raw["entry"] == start["args"]["entry"] and raw["source_published"]
            assert raw["compile_ms"] >= 0 and "compile_ms" not in model
            assert "compile_hash" in raw and "compile_hash" not in model
            assert "round_trip_ms" in raw["data"] and "round_trip_ms" not in model["data"]
            if game == "snake":
                assert raw["data"]["execution_ms"] == 0 and end["outcome"] == "failed"
                assert model["reason"] == "GUARD_REJECTED" and model["execution_phase"] == "not_started"
            else:
                assert model["execution_phase"] == "registered" and not raw["effect_verified"]
                assert "list_js_subscriptions" not in model.get("message", "")
        calls = [args for _, method, args in bridge.calls if method == "eval_execute"]
        assert len(calls) == 2
        for call in calls:
            game = players[call["player"]]
            assert game in call["code"] and call["deployment_id"] == game
            assert all(other not in call["code"] for other in players.values() if other != game)
            assert (tmp_path / "ws" / world / "src" / f"{game}.ts").is_file()
    finally:
        await app.shutdown()
        store.close()
