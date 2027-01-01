"""脚本回执精简只影响模型请求，不改写审计、进度或 JSONL。"""

import json
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic_ai.messages import ModelMessage, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from test_dynamic_js_gateway import FakeBridge, _world_gateway

from config.settings import Settings
from services.agent.agent_core import build_agent, run_agent
from services.agent.contracts import (
    DynamicCodeOutcome,
    DynamicCodeStatus,
    SnapshotBinding,
    WorldBinding,
)
from services.agent.dynamic_js.public import list_history, model_result
from services.agent.history import ConversationStore
from services.agent.progress import ProgressCapability, ProgressStore
from services.agent.tools import AgentDeps, ToolManager
from services.agent.wiki import UnavailableWikiGateway
from services.agent.workspace import WorkspaceCompileResult
from services.agent.workspace_maps import SourceMap, WorkspaceCode
from services.permissions import NODES


async def test_short_script_feedback_reaches_model(tmp_path: Path) -> None:
    bridge = FakeBridge()
    calls: list[tuple[str, dict[str, str]]] = [
        ("execute_js", {}),
        ("subscribe_js", {"key": "test", "signal": "world.afterEvents.itemUse",
                          "code": "try {} catch {}\n" * 21}),
        ("put_js_deployment", {"deployment_id": "test", "signal": "world.afterEvents.itemUse",
                               "purpose": "gameplay"}),
        ("execute_js", {"code": "try {} catch {} return {ok:false};"}),
    ]

    async def respond(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "eval_execute":
            return {"result": {"ok": True, "business_ok": "false" not in params["code"],
                               "value_preview": "球" * 680, "truncated": True}}
        return {"result": {"ok": True, "active": True, "status": "ready"}}

    bridge.handler = respond
    settings = Settings.model_validate({"agent": {"dynamic_js": {"enabled": True}}})
    agent = build_agent(settings, instructions="测试", tools=ToolManager.from_settings(settings.agent))
    deps = AgentDeps(connection_id=uuid4(), player_name="Admin", snapshots=SnapshotBinding(),
                     world=WorldBinding(), wiki=UnavailableWikiGateway(), capabilities=lambda: frozenset(NODES),
                     dynamic_js=_world_gateway(bridge, tmp_path), request_id="test")
    seen: list[Any] = []

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        seen[:] = [p.content for m in messages for p in m.parts if isinstance(p, ToolReturnPart)]
        if len(seen) == len(calls):
            yield "ok"
            return
        name, args = calls[len(seen)]
        code = 'try { ctx.log(1); } catch {}'
        yield {0: DeltaToolCall(name, json.dumps({"code": code, **args}), tool_call_id=str(len(seen)))}

    outcome = await run_agent(agent, model=FunctionModel(stream_function=stream), model_settings=None,
                              prompt="测试", history=[], deps=deps, settings=settings, sink=None)
    assert outcome.success, outcome
    assert [item["ok"] for item in seen] == [True, True, True, False], seen
    assert seen[-1]["reason"] == "BUSINESS_FAILED"
    for item in seen:
        assert item["diagnostics"][0]["code"] == "SWALLOWED_ERROR"
        assert item["diagnostics"][0]["severity"] == "warning"
    assert seen[0]["truncated"] and seen[-1]["truncated"]
    assert "预检诊断已截断" in seen[1]["message"] and not seen[1].get("truncated")


def test_workspace_result_and_diagnostic_truncation_are_independent() -> None:
    result = model_result("run_workspace", {
        "preflight_status": "succeeded", "truncated": True, "diagnostics": [{"line": 1}],
        "data": {"truncated": True},
    })
    assert result["truncated"] and result["data"]["truncated"]


@pytest.mark.parametrize("compact", [True, False])
@pytest.mark.parametrize("warnings", [True, False])
async def test_script_view_across_requests(
    tmp_path: Path, compact: bool, warnings: bool,
) -> None:
    settings = Settings.model_validate({"agent": {
        "dynamic_js": {"enabled": True}, "workspace": {"enabled": True},
        "compaction": {"enabled": compact},
    }})
    agent = build_agent(
        settings, instructions="测试", tools=ToolManager.from_settings(settings.agent),
        capabilities=[ProgressCapability()],
    )
    run = await ProgressStore(tmp_path / "progress.sqlite").bind(
        world_id="world", player_name="Alice", conversation_id="abc",
        capabilities=lambda: frozenset({"mcai.script"}), prompt="测试",
    )
    workspace = AsyncMock()
    warning = {"code": "DYNAMIC_INDEX", "severity": "warning", "line": 2}
    report = {
        "typecheck_status": "passed", "diagnostics": [warning] if warnings else [],
        "truncated": warnings,
    }
    code = WorkspaceCode("球", SourceMap(()), report)
    workspace.compile_execution_target.return_value = WorkspaceCompileResult(code)
    gateway = AsyncMock()
    gateway.put_workspace_deployment.return_value = DynamicCodeOutcome(
        DynamicCodeStatus.FAILED, reason="ENTRY_FAILED", execution_phase="running",
        side_effects="possible", data={"remote_receipt": True, "persisted": True, "version": 2},
    )
    deps = AgentDeps(
        connection_id=uuid4(), player_name="Alice", snapshots=SnapshotBinding(),
        world=WorldBinding(), wiki=UnavailableWikiGateway(), progress=run, capabilities=lambda: frozenset(NODES),
        request_id="turn", workspace_runtime=workspace,
        dynamic_js=gateway,
    )
    requests: list[list[Any]] = []
    audited: list[Any] = []

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        requests.append([
            p.content for m in messages for p in m.parts if isinstance(p, ToolReturnPart)
        ])
        if len(requests) == 1:
            yield {0: DeltaToolCall("run_workspace", '{"check_only":true}', tool_call_id="check")}
        elif len(requests) == 2:
            yield {0: DeltaToolCall(
                "run_workspace", '{"lifecycle":"persistent","deployment_id":"game"}', tool_call_id="save",
            )}
        else:
            yield "已保存，入口运行失败。"

    def audit(event: str, payload: Mapping[str, Any]) -> None:
        if event == "step.tool_finished":
            audited.append(payload["result"])

    outcome = await run_agent(
        agent, model=FunctionModel(stream_function=stream), model_settings=None,
        prompt="测试", history=[], deps=deps, settings=settings, sink=None, audit=audit,
    )
    assert outcome.success, outcome
    checked, saved = requests[-1]
    assert requests[1] == [checked]
    fields = {"status", "execution_phase", "side_effects", "code_bytes"}
    if warnings:
        fields.update({"diagnostics", "truncated"})
        assert checked["diagnostics"] == [warning] and checked["truncated"] is True
    assert set(checked) == fields
    assert checked["status"] == "checked" and checked["code_bytes"] == 3
    assert checked["execution_phase"] == "not_started" and checked["side_effects"] == "none"
    assert saved["status"] == "failed" and saved["side_effects"] == "possible"
    assert saved["remote_receipt"] and saved["persistent"] and saved["version"] == 2
    assert saved["message"] == "ENTRY_FAILED 新版本已保存。"
    assert "remote_receipt" not in saved["data"] and "compile_status" not in saved
    gateway.put_workspace_deployment.assert_awaited_once()
    op, = run.task.operations
    assert op["state"] == "partial" and op["compile_hash"] == audited[1]["compile_hash"]
    assert audited[0]["run_status"] == "not_started"
    assert audited[1]["data"]["remote_receipt"] and audited[1]["compile_status"] == "succeeded"

    store = ConversationStore(tmp_path / "history")
    store.append_turn(
        "Alice", "abc", run_id="turn", user="测试", assistant=outcome.text,
        usage=None, messages=outcome.messages,
    )
    parts = [p for m in store.load("Alice", "abc") for p in m.parts]
    calls = [p.tool_call_id for p in parts if isinstance(p, ToolCallPart)]
    returns = [p for p in parts if isinstance(p, ToolReturnPart)]
    assert calls == [p.tool_call_id for p in returns] == ["check", "save"]
    assert [p.content for p in returns] == audited


def test_execute_js_preserves_nested_execution_id() -> None:
    receipt = {"status": "unknown", "execution_id": "e1", "data": {"execution_id": "e1"}}
    assert model_result("execute_js", receipt) == {"status": "unknown", "data": {"execution_id": "e1"}}
    assert receipt["execution_id"] == "e1"
    distinct = {**receipt, "execution_id": "e2"}
    assert model_result("execute_js", distinct) == distinct


def test_script_diagnostics_and_distinct_runtime_status() -> None:
    error = {"status": "rejected", "typecheck_status": "failed", "diagnostics": [{"line": 3}]}
    assert model_result("run_workspace", error) == error
    saved = model_result("run_workspace", {
        "status": "executed", "version": 2, "data": {"status": "ready", "version": 2},
    })
    assert saved == {"status": "executed", "version": 2, "data": {"status": "ready"}}
    unknown = model_result("run_workspace", {
        "status": "unknown", "persistent": "unknown", "side_effects": "possible",
        "data": {"persisted": "unknown", "remote_receipt": True}, "remote_receipt": True,
    })
    assert unknown["status"] == unknown["persistent"] == "unknown"
    assert unknown["side_effects"] == "possible" and unknown["remote_receipt"]


@pytest.mark.parametrize("tool,data", [
    ("list_js_deployments", {"deployments": [{"status": "ready", "hits": 4}], "schema": 1}),
    ("list_js_subscriptions", {
        "entries": [], "instances": [], "schedules": [], "size": None, "truncated": True,
    }),
])
def test_public_list_prefix_survives_replay(tool: str, data: dict[str, Any]) -> None:
    receipt = DynamicCodeOutcome(
        DynamicCodeStatus.EXECUTED,
        data=data,
        value_type="deployment" if "deployments" in data else "subscriptions",
        message="hits 是派发次数" if "deployments" in data else "",
    ).as_tool_result()
    live = model_result(tool, receipt)
    replay = model_result(tool, list_history(tool, receipt))
    assert json.dumps(live) == json.dumps(replay)
    assert live["data"] == list_history(tool, receipt)["data"]
    failed = DynamicCodeOutcome(DynamicCodeStatus.FAILED, message="查询失败").as_tool_result()
    assert model_result(tool, failed)["message"] == "查询失败"


@pytest.mark.parametrize('tool', ['execute_js', 'run_workspace'])
@pytest.mark.parametrize(('kind', 'preview', 'truncated', 'decode'), [
    ('array', '[false,0,null,{},[]]', False, True),
    ('object', '{"execution_id":0,"queue_ms":null,"ok":false}', False, True),
    ('array', '[]', True, False), ('string', '{}', False, False),
    ('object', '[]', False, False), ('array', '[1,', False, False),
    ('object', '{"a":1,"a":2}', False, False), ('array', '[NaN]', False, False),
    ('array', '[1.234567890123456789]', False, False),
])
def test_preview_conversion(tool, kind, preview, truncated, decode):
    raw = {'value_type': kind, 'value_preview': preview, 'status': 'cancelled',
           'execution_phase': 'running', 'side_effects': 'possible', 'reason': 'CANCELLED',
           'data': {'truncated': truncated, 'execution_id': 'a'}}
    view = model_result(tool, raw)
    assert view == model_result(tool, view)
    assert view['status'] == 'cancelled' and view['data'] == raw['data']
    if decode:
        assert view['value'] == json.loads(preview)
        assert 'value_preview' not in view and 'value_type' not in view
    else:
        assert view == raw


def test_warning_locations_and_distinct_truncations_survive_reprojection():
    warnings = [{'message': 'same', 'line': line} for line in (1, 2)]
    raw = {'preflight_status': 'succeeded', 'truncated': True, 'diagnostics': warnings,
           'data': {'truncated': True, 'diagnostics': warnings}}
    view = model_result('run_workspace', raw)
    assert view == model_result('run_workspace', view)
    assert view == {'truncated': True, 'diagnostics': warnings, 'data': {'truncated': True}}


def test_preview_depth_and_workspace_diagnostic_truncation():
    preview = '[' * 300 + '0' + ']' * 300
    deep = {'value_type': 'array', 'value_preview': preview}
    assert model_result('execute_js', deep) == deep
    checked = {'value_type': 'object', 'value_preview': '{"qty":0}', 'truncated': True,
               'preflight_status': 'succeeded', 'data': {'truncated': False}}
    assert model_result('run_workspace', checked) == {
        'truncated': True, 'data': {'truncated': False}, 'value': {'qty': 0},
    }


def test_registration_and_diagnostics_keep_execution_facts() -> None:
    raw = {"ok": True, "status": "executed", "execution_phase": "registered",
           "data": {"deployment_id": "snake", "execution_id": "x", "execution_ms": 0}}
    view = model_result("execute_js", raw)
    assert view["lifecycle"] == "schedule" and view["deployment_id"] == "snake"
    assert view["execution_phase"] == "registered" and view["data"] == {"execution_id": "x"}
    assert raw["data"]["execution_ms"] == 0
    failure = {"ok": False, "status": "rejected", "reason": "TYPECHECK_FAILED",
               "message": "string | Block", "execution_phase": "not_started",
               "diagnostics": [{"file": "a.ts", "line": 3, "column": 2, "code": "TS2339",
                                "actual": "string | Block", "expected": "Block"}]}
    assert model_result("run_workspace", {**failure, "compile_ms": 0, "typecheck_ms": 3}) == failure


async def test_runtime_list_preserves_partial_failure_and_scrubs_nested_history() -> None:
    from services.agent.tools import list_js_runtime

    gateway = AsyncMock()
    gateway.list_subscriptions.return_value = DynamicCodeOutcome(
        DynamicCodeStatus.UNKNOWN, reason="TIMEOUT",
    )
    gateway.list_deployments.return_value = DynamicCodeOutcome(
        DynamicCodeStatus.EXECUTED,
        data={"deployment_storage_bytes": 2816, "storage_limit_bytes": 24576,
              "storage_remaining_bytes": 21760,
              "deployments": [{"kind": "workspace", "entry": "players/A/pong.ts",
                               "version": 1, "storage_bytes": 2800}],
              "errors": [{"message": "PRIVATE"}]},
    )
    deps = AgentDeps(
        connection_id=uuid4(), player_name="A", snapshots=SnapshotBinding(),
        world=WorldBinding(), wiki=UnavailableWikiGateway(), capabilities=lambda: frozenset(NODES),
        dynamic_js=gateway, conversation_id="abc",
    )
    ctx = AsyncMock(deps=deps)
    result = await list_js_runtime(ctx)
    assert result["ok"] is False
    gateway.list_subscriptions.assert_awaited_once_with(
        deps.connection_id, "A", conversation_id="abc",
    )
    gateway.list_deployments.assert_awaited_once_with(
        deps.connection_id, "A", conversation_id="abc",
    )
    timeout = {"ok": False, "status": "timeout", "reason": "TOOL_TIMEOUT"}
    assert model_result("list_js_runtime", timeout) == timeout
    step = model_result("list_js_runtime", result)
    assert step["data"]["schedule"]["reason"] == "TIMEOUT"
    assert "PRIVATE" in str(step)
    history = list_history("list_js_runtime", result)
    assert "PRIVATE" not in str(history)
    world = history["data"]["world"]["data"]
    assert world["deployment_storage_bytes"] == 2816
    assert world["storage_remaining_bytes"] == 21760
    assert world["deployments"][0]["entry"] == "players/A/pong.ts"
