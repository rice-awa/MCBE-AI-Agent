"""用相同的脱敏回执回放模型请求；只计工具内容的 UTF-8 字节。"""

import json
from uuid import uuid4

import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from config.settings import Settings
from services.agent.agent_core import build_agent, run_agent
from services.agent.contracts import (
    CommandExecutor,
    CommandOutcome,
    CommandStatus,
    DynamicCodeOutcome,
    DynamicCodeStatus,
    SnapshotBinding,
    WorldBinding,
)
from services.agent.tools import AgentDeps, ToolManager
from services.agent.wiki import UnavailableWikiGateway


def samples():
    for channel in CommandExecutor:
        for status in CommandStatus:
            text = "" if status == CommandStatus.NOT_EXECUTED else 'say  "测试"'
            output = "失败" if status == CommandStatus.FAILED else "部分输出"
            yield (
                "run_command",
                CommandOutcome(
                    status,
                    channel,
                    text,
                    output,
                    0,
                    "失败" if status != CommandStatus.OK else "已执行",
                ).as_tool_result(),
            )
    for phase in ("completed", "registered", "unknown"):
        data = {
            "execution_id": phase,
            "round_trip_ms": 321,
            "execution_ms": 9,
            "queue_ms": 2,
            "transport_estimate_ms": 310,
        }
        if phase == "registered":
            data["schedules"] = [{"key": "a"}]
        timeout = phase == "unknown"
        yield (
            "execute_js",
            DynamicCodeOutcome(
                DynamicCodeStatus.UNKNOWN if timeout else DynamicCodeStatus.EXECUTED,
                execution_phase=phase,
                side_effects="possible",
                data=data,
                value_type="" if timeout else "object",
                reason="TIMEOUT" if timeout else "",
                value_preview="" if timeout else '{"yaw":-114.38,"pitch":13.57}',
            ).as_tool_result(),
        )
    for name in (
        "get_player_snapshot",
        "get_inventory_snapshot",
        "get_look_block",
        "find_entities",
    ):
        for status in ("ok", "failed"):
            raw = {
                "status": status,
                "target": "Alex",
                "message": "" if status == "ok" else "失败",
                "data": {"hit": False, "items": [], "count": 0, "extra": None},
            }
            if name != "get_player_snapshot":
                raw["ok"] = status == "ok"
            yield name, raw
    yield "run_command", {"status": "failed", "message": "旧历史"}
    yield "other", {"ok": True, "status": "ok", "message": ""}


@pytest.mark.parametrize("compact", [True, False])
async def test_receipt_replay(compact):
    settings = Settings.model_validate({"agent": {"compaction": {"enabled": compact}}})
    agent = build_agent(
        settings, instructions="测试", tools=ToolManager.from_settings(settings.agent)
    )
    deps = AgentDeps(
        connection_id=uuid4(),
        player_name="Alex",
        capabilities=lambda: frozenset({"mcai.command", "mcai.script"}),
        snapshots=SnapshotBinding(),
        world=WorldBinding(),
        wiki=UnavailableWikiGateway(),
    )
    rows = list(samples())
    history = [
        ModelResponse(parts=[ToolCallPart(n, {}, str(i)) for i, (n, _) in enumerate(rows)]),
        ModelRequest(parts=[ToolReturnPart(n, r, str(i)) for i, (n, r) in enumerate(rows)]),
    ]
    seen = []

    async def stream(messages, info):
        seen.append(
            [
                (p.tool_name, p.tool_call_id, p.content)
                for m in messages
                for p in m.parts
                if isinstance(p, ToolReturnPart)
            ]
        )
        if len(seen) == 1:
            yield {
                i: DeltaToolCall(
                    "run_command", '{"command":"time query daytime"}', tool_call_id=f"new{i}"
                )
                for i in range(2)
            }
        else:
            yield "ok"

    result = await run_agent(
        agent,
        model=FunctionModel(stream_function=stream),
        model_settings=None,
        prompt="test",
        history=history,
        deps=deps,
        settings=settings,
        sink=None,
    )
    assert result.success, result
    assert len(seen) == 2
    next_turn = await run_agent(
        agent,
        model=FunctionModel(stream_function=stream),
        model_settings=None,
        prompt="继续",
        history=result.messages,
        deps=deps,
        settings=settings,
        sink=None,
    )
    assert next_turn.success and seen[2] == seen[1][-2:]
    assert seen[0] == seen[1][:-2]
    assert [(n, k) for n, k, _ in seen[0]] == [(n, str(i)) for i, (n, _) in enumerate(rows)]
    views = [r for _, _, r in seen[0]]
    # ff9ce66 上同一组实际模型输入的字节数，非原始工具结果大小。
    for group, baseline in ((views[:12], 1640), (views[12:15], 794)):
        size = sum(
            len(json.dumps(r, ensure_ascii=False, separators=(",", ":")).encode()) for r in group
        )
        assert size < baseline
    assert list(samples()) == rows
    for (_, raw), view in zip(rows[:12], views[:12], strict=True):
        assert all(raw[k] == view[k] for k in ("command", "executor", "success_count"))
        if raw["status"] == "ok":
            assert view["ok"] and view["message"] == "已执行" and view["output"] == "部分输出"
        elif raw["status"] == "failed":
            assert not view["ok"] and view["error"] == "失败" and "output" not in view
        else:
            assert (
                view["status"] == raw["status"]
                and view["error"] == "失败"
                and view["output"] == "部分输出"
            )
    assert views[12] == {"status": "completed", "value": {"yaw": -114.38, "pitch": 13.57}}
    assert views[13]["execution_phase"] == "registered" and views[13]["data"]["schedules"]
    assert views[14]["data"]["execution_id"] == "unknown"
    for (_, raw), view in zip(rows[15:23], views[15:23], strict=True):
        assert view == {k: v for k, v in raw.items() if k != "ok" and v != ""}
    assert views[-2] == {"ok": False, "error": "旧历史"} and views[-1] == rows[-1][1]
    assert [k for _, k, _ in seen[1][-2:]] == ["new0", "new1"]
    assert all("ok" not in r and r["status"] == "unavailable" for _, _, r in seen[1][-2:])
