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
from services.agent.workspace_lock import WorkspaceLock
from services.agent.workspace_maps import SourceMap, WorkspaceCode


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
        is_admin=True, prompt="测试",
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
        world=WorldBinding(), wiki=UnavailableWikiGateway(), progress=run, is_admin=True,
        request_id="turn", workspace_runtime=workspace, workspace_lock=WorkspaceLock(),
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
    fields = {"status", "message", "code_bytes"}
    if warnings:
        fields.update({"diagnostics", "truncated"})
        assert checked["diagnostics"] == [warning] and checked["truncated"] is True
    assert set(checked) == fields
    assert checked["status"] == "checked" and checked["code_bytes"] == 3
    assert "未下发" in checked["message"]
    assert saved["status"] == "failed" and saved["side_effects"] == "possible"
    assert saved["remote_receipt"] and saved["persistent"] and saved["version"] == 2
    assert "list_js_deployments" in saved["message"] and "勿盲目重试" in saved["message"]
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
