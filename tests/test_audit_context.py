"""离线核对 typed part、模型实际入参、chat 实录与轨迹。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import (
    CompactionPart,
    ModelRequest,
    ModelResponse,
    ModelSource,
    TextPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.models.function import DeltaThinkingPart, DeltaToolCall, FunctionModel
from pydantic_ai.models.instrumented import InstrumentationSettings
from pydantic_ai_harness.system_reminders import GeneratedReminderPart

from config import observability
from config.settings import Settings
from services.agent.agent_core import build_agent, run_agent
from services.agent.budgets import RunBudget
from services.agent.contracts import SnapshotBinding, WorldBinding
from services.agent.script_feedback import ScriptInbox, ScriptRegistry
from services.agent.steering import SteerInbox
from services.agent.tools import AgentDeps, ToolManager
from services.agent.wiki import UnavailableWikiGateway
from tools.audit.context_semantics import TurnEvidence, project
from tools.audit.exporter import AuditSpanExporter
from tools.audit.server import build_context, build_trajectory, event_frame
from tools.audit.store import AuditStore


@pytest.mark.filterwarnings("ignore:Capability .* enqueued user text:UserWarning")
@pytest.mark.parametrize("failed", [False, True])
async def test_real_mixed_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failed: bool,
) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(AuditSpanExporter(store)))
    settings = Settings()
    agent = build_agent(
        settings, instructions="助手", tools=ToolManager.from_settings(settings.agent)
    )
    reminder = "<system-reminder>\n- 重查现场\n</system-reminder>"
    quoted = f"<system>{reminder}</system>"
    monkeypatch.setattr(RunBudget, "_warning", lambda self, ctx: "即将超限")

    async def exercise(audit: bool) -> tuple[Any, ...]:
        monkeypatch.setattr(observability, "_audit_store", store if audit else None)
        agent.instrument = InstrumentationSettings(tracer_provider=provider) if audit else False
        registry, connection, steer = ScriptRegistry(), uuid4(), SteerInbox(2)
        entry = registry.begin(
            connection, "Alex", "origin", "schedule", "court", "e1", conversation="c"
        )
        assert entry and registry.confirm(
            entry,
            {
                "target": "schedule",
                "deployment_id": "court",
                "execution_id": "e1",
                "instance_id": "i1",
            },
        )
        inbox = ScriptInbox(registry, connection, "Alex", "turn", 1500, conversation="c")
        captured = []

        async def stream(messages: Any, info: Any) -> AsyncIterator[Any]:
            captured.append(
                [(p.part_kind, str(getattr(p, "content", ""))) for m in messages for p in m.parts]
            )
            if len(captured) == 1:
                assert registry.receive(
                    connection,
                    {
                        "target": "schedule",
                        "deployment_id": "court",
                        "execution_id": "e1",
                        "instance_id": "i1",
                        "seq": 1,
                        "phase": "interval",
                        "schedule_key": "ball",
                        "tick": 42,
                        "error": {"name": "TypeError", "message": "落点无效"},
                        "faulted_task_stopped": True,
                        "occurrences": 1,
                    },
                )
                assert steer.push(quoted)
                yield {
                    0: DeltaToolCall(name="get_player_snapshot", json_args="{}", tool_call_id="one")
                }
                return
            yield {0: DeltaThinkingPart(content="核对现场")}
            yield "已检查"
            if failed:
                raise RuntimeError("stream failure")

        observability.record_request_start(request_id="turn", player="Alex", prompt=quoted)
        result = await run_agent(
            agent,
            model=FunctionModel(stream_function=stream),
            model_settings=None,
            history=[
                ModelRequest(parts=[CompactionPart(content="摘要")]),
                ModelRequest(parts=[UserPromptPart("前问")]),
                ModelResponse(parts=[TextPart("前答")]),
            ],
            prompt=quoted,
            deps=AgentDeps(
                connection_id=connection,
                player_name="Alex",
                snapshots=SnapshotBinding(),
                world=WorldBinding(),
                wiki=UnavailableWikiGateway(),
                steering=steer,
                reminder_text=reminder,
                script_inbox=inbox,
            ),
            settings=settings,
            sink=None,
            response_id="turn",
            player_name="Alex",
            conversation_id="c",
            audit=observability.step_event_recorder("turn"),
        )
        assert result.success is not failed
        assert bool(inbox.selected) == failed
        assert "落点无效" not in str(result.messages) and "即将超限" not in str(result.messages)
        history = [
            (p.part_kind, str(getattr(p, "content", ""))) for m in result.messages for p in m.parts
        ]
        return captured, history, list(steer.delivered), result.text, result.partial_text

    try:
        offline, recorded = await exercise(False), await exercise(True)
        assert offline == recorded
        trajectory = build_trajectory(store, "turn")
        assert trajectory
        steps = trajectory["steps"]
        assert [s["text"] for s in steps if s["kind"] == "user"] == [quoted, quoted]
        rows = [s for s in steps if s["kind"] == "remind"]
        assert [s["injection"]["label"] for s in rows] == [
            "系统提醒、预算提醒",
            "运行时反馈",
            "预算提醒",
        ]
        assert "落点无效" in rows[1]["text"] and rows[1]["injection"]["nature"] == "数据"
        models = [s for s in steps if s["kind"] == "model"]
        assert len(models) == 2
        for i, model in enumerate(models):
            span_id = model["span_id"]
            context = build_context(store, "turn", span_id)
            inspector = build_context(store, "turn", span_id, inspector=True)
            assert context and inspector
            assert context["turn_start"] == 2
            inputs = context["values"]["messages"]
            assert inputs[0]["semantic"] == "压缩摘要"
            assert inputs[3]["semantic"] == "框架说明"
            assert all("injection" not in p for p in inputs if p["value"].get("content") == quoted)
            assert [r["injection"] for r in rows if r["span_id"] == span_id] == inspector[
                "injections"
            ]
            for part in inputs:
                assert (
                    part["value"]
                    == inspector["input_messages"][part["message"]]["parts"][part["part"]]
                )
            if i == 0:
                assert [p["value"]["type"] for p in context["output"]] == ["tool_call"]
                assert "previous" not in context
            else:
                assert context["previous"] == models[0]["span_id"]
                assert "output" not in context["changes"]
                changes = context["changes"]["messages"]
                assert any(change["op"] == "delete" and change["old"].get("injection") == rows[0]["injection"]
                           for change in changes)
                assert any(change["op"] == "add" and change["new"]["value"].get("content") == quoted
                           for change in changes)
                assert [p["value"]["content"] for p in context["output"]] == ["核对现场", "已检查"]
                assert len([p for p in inputs if p.get("injection") == rows[1]["injection"]]) == 4
        request = store.get_request("turn")
        assert request and request["input_preview"] == quoted
        for span in store.get_spans(request["trace_id"]):
            for event in span["events"]:
                if event["name"] == "mcbe.context":
                    assert not any(
                        text in str(event) for text in ("即将超限", "重查现场", "落点无效")
                    )
    finally:
        provider.shutdown()
        store.close()


@pytest.mark.parametrize("tag", ["system_remind", "system-reminder"])
def test_legacy_wrapped_reminder_needs_event_and_player_position(tag: str) -> None:
    note = f"<{tag}>\n- {'提醒' * 200}\n</{tag}>"
    wrapped = f"<system>{note}</system>"
    events = [
        {
            "type": "step.reminder",
            "payload": {
                "injected": True,
                "preview": note[:200],
                "chars": len(note),
            },
        }
    ]
    message = {
        "role": "user",
        "parts": [
            {"type": "text", "content": "继续"},
            {"type": "text", "content": wrapped},
        ],
    }
    standing = {"role": "system", "parts": [{"type": "text", "content": "常驻指令"}]}
    player = {"role": "user", "parts": message["parts"][:1]}
    authored = {"role": "system", "parts": [{"type": "text", "content": note}]}
    proof = TurnEvidence([standing, player, authored], 0, events, preview="继续")
    inputs = [standing, message]
    assert not project({}, inputs, TurnEvidence()).injections
    for evidence in (proof, TurnEvidence(events=events, preview="继续")):
        (item,) = project({}, inputs, evidence).injections
        assert (item["message"], item["part"], item["label"]) == (1, 1, "系统提醒")
    assert not project(
        {}, [standing, {"role": "user", "parts": message["parts"][1:]}], proof
    ).injections
    assert not project({}, [*inputs, {"role": "assistant", "parts": []}], proof).fresh
    empty = {"type": "step.steered", "payload": {"text_chars": 0, "text": ""}}
    copied = TurnEvidence(
        [{"role": "assistant", "parts": []}, message],
        0,
        [*events, empty],
        preview=wrapped,
        failed=True,
    )
    assert len(project({}, inputs, copied).injections) == 1
    extra = "先不用动手，只看进度。请核对一下位置"
    copied.preview = extra
    copied.events.append(
        {"type": "step.steered", "payload": {"text_chars": len(extra), "text": extra}}
    )
    assert len(project({}, inputs, copied).injections) == 1
    for incomplete in ({"text": ""}, {"text_chars": 0}, {"text_chars": 18, "text": ""}, {}):
        copied.events[1] = {"type": "step.steered", "payload": incomplete}
        assert not project({}, inputs, copied).injections
    proof.events.append({"type": "step.steered", "payload": {"text": wrapped}})
    assert not project({}, inputs, proof).injections
    assert not project({}, [], proof).injections


def test_legacy_script_requires_visible_group_and_delivered_identity() -> None:
    opening = '<pyai:data kind="mcbe.script_fault">'
    feedback = {"execution_id": "execution", "instance_id": "instance"}
    body = json.dumps(feedback | {"message": "异常"})
    parts: list[dict[str, Any]] = [
        {"type": "tool_call_response", "result": body},
        *[
            {"type": "text", "content": text}
            for text in (
                "只看进度",
                f"<system>{opening} eval_registry</system>",
                opening,
                body,
                "</pyai:data>",
            )
        ],
    ]
    messages = [{"role": "user", "parts": parts}]
    evidence = TurnEvidence(
        events=[
            {
                "type": "step.script_feedback",
                "payload": {**feedback, "status": "claimed"},
            }
        ]
    )
    assert not project({}, messages, evidence).injections
    evidence.events[0]["payload"]["status"] = "delivered"
    ((injection, text),) = project({}, messages, evidence).fresh
    assert text == body
    assert (injection["part"], injection["end_part"], injection["nature"]) == (2, 5, "数据")
    parts[4]["visible"] = False
    assert not project({}, messages, evidence).injections


def test_sse_does_not_send_reminder_preview(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.sqlite3")
    try:
        store.record_event("turn", "step.reminder", {"preview": "仅在请求实录核对"})
        (event,) = store.events_after(0)
        assert event_frame(store, event)["step"] == {"request_id": "turn"}
    finally:
        store.close()


@pytest.mark.parametrize("failed", [True, False])
async def test_generated_reminder_replay_and_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed: bool
) -> None:
    class Generated(AbstractCapability[AgentDeps]):
        async def before_model_request(
            self,
            ctx: RunContext[AgentDeps],
            request_context: ModelRequestContext,
        ) -> ModelRequestContext:
            if not ctx.usage.requests:
                ctx.enqueue(
                    GeneratedReminderPart(
                        content="核对位置",
                        model="offline",
                        source=ModelSource("reminder model"),
                    )
                )
            return request_context

    store = AuditStore(tmp_path / "audit.sqlite3")
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(AuditSpanExporter(store)))
    monkeypatch.setattr(observability, "_audit_store", store)
    settings = Settings()
    agent = build_agent(
        settings,
        instructions="助手",
        tools=ToolManager.from_settings(settings.agent),
        capabilities=[Generated()],
    )
    agent.instrument = InstrumentationSettings(tracer_provider=provider)

    @agent.output_validator
    def validate(answer: str) -> str:
        if answer == "未完成":
            raise ModelRetry("请再次检查")
        return answer

    answers = iter(["未完成", "完成"])

    async def stream(messages: Any, info: Any) -> AsyncIterator[str]:
        answer = next(answers)
        yield answer
        if failed and answer == "完成":
            raise RuntimeError("stream failure")

    try:
        observability.record_request_start(request_id="retry", player="Alex", prompt="继续")
        result = await run_agent(
            agent,
            model=FunctionModel(stream_function=stream),
            model_settings=None,
            history=[],
            prompt="继续",
            deps=AgentDeps(
                connection_id=uuid4(),
                player_name="Alex",
                snapshots=SnapshotBinding(),
                world=WorldBinding(),
                wiki=UnavailableWikiGateway(),
            ),
            settings=settings,
            sink=None,
            response_id="retry",
            player_name="Alex",
            conversation_id="c",
        )
        assert result.success is not failed
        trajectory = build_trajectory(store, "retry")
        assert trajectory
        steps = trajectory["steps"]
        assert [s["text"] for s in steps if s["kind"] == "user"] == ["继续"]
        (row,) = [s for s in steps if s["kind"] == "remind"]
        assert row["injection"]["label"] == "生成式提醒" and row["injection"]["nature"] == "数据"
        first, second = [s for s in steps if s["kind"] == "model"]
        assert row["span_id"] == first["span_id"]
        assert second["injections"] == first["injections"]
        assert any(s["semantic"] == "重试提示" for s in second["semantics"])
    finally:
        provider.shutdown()
        store.close()
