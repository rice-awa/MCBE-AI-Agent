"""工作区产物只在同一规则下复用 Host 的准入结果。"""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from test_dynamic_js_gateway import FakeBridge, _gateway
from test_workspace_execution import _context
from test_workspace_execution import binary as binary

from services.agent.contracts import DynamicCodeBinding, DynamicCodeStatus
from services.agent.dynamic_js import guards
from services.agent.progress import ProgressStore
from services.agent.progress.guard import ProgressGuard
from services.agent.tools.run_workspace import run_workspace
from services.agent.workspace_maps import SourceMap, WorkspaceCode
from services.gateway import dynamic_code


@pytest.fixture
def host(tmp_path: Path, binary: Path) -> Any:
    ctx = _context(tmp_path / "ws", str(binary))
    ctx.deps.player_name = "Admin"
    (tmp_path / "ws/nested/src/main.ts").write_text("console.log(1);")
    bridge = FakeBridge()
    gateway = _gateway(bridge, tmp_path)
    ctx.deps.dynamic_js = DynamicCodeBinding()
    ctx.deps.dynamic_js.bind(gateway)
    return ctx, gateway, bridge


@pytest.mark.parametrize(("progress", "args"), [
    (False, {"check_only": True}),
    (False, {}),
    (True, {}),
    (True, {"deployment_id": "match"}),
    (True, {"deployment_id": "project", "lifecycle": "persistent"}),
])
@pytest.mark.parametrize("offline", [False, True])
async def test_workspace_scanned_once(
    host: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, offline: bool,
    progress: bool, args: dict[str, Any],
) -> None:
    ctx, _, bridge = host
    if offline:
        monkeypatch.setattr("services.agent.script_preflight._NODE", tmp_path / "missing")
        monkeypatch.setattr(dynamic_code, "check_js", AsyncMock(side_effect=AssertionError))

    async def receipt(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "eval_execute":
            return {"result": {"ok": True}}
        return {"result": {
            "ok": True, "deployment_id": "project", "version": 1, "status": "ready",
            "persistent": True, "restore_on_reload": True,
            "runtime": {"target": "world", "version": 1, "deployment_id": "project",
                        "instance_id": "first", "execution_id": params["execution_id"],
                        "state": "registered"},
        }}

    bridge.handler = receipt
    if progress:
        ctx.deps.progress = await ProgressStore(tmp_path / "progress.db").bind(
            world_id="world", player_name="Admin", conversation_id="origin", is_admin=True,
            prompt="测试",
        )

    async def invoke(name: str, args: dict[str, Any], ctx: Any, tool: Any) -> Any:
        return await run_workspace(ctx, **args)

    guard = ProgressGuard(wrapped=cast(Any, SimpleNamespace(call_tool=invoke)))
    scans = Mock(wraps=guards.tokenize)
    monkeypatch.setattr(guards, "tokenize", scans)
    result = await guard.call_tool("run_workspace", args, ctx, cast(Any, None))
    if offline:
        assert result["typecheck_status"] == "unavailable" and result["ok"]
        assert "reason" not in result
    if args.get("check_only"):
        assert result["status"] == "checked"
        assert not bridge.calls
    else:
        assert result["status"] == "executed", result
        (_, method, params), = bridge.calls
        expected = "eval_deployment_put" if args.get("lifecycle") else "eval_execute"
        assert method == expected
        if expected == "eval_deployment_put":
            assert params["entry"] == "nested/src/main.ts" and params["compile_hash"] == result["compile_hash"]
        assert type(params["code"]) is str
        assert scans.call_args.args[0] == params["code"]
    assert scans.call_count == 1


async def test_workspace_recheck_and_local_denials(
    host: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx, gateway, bridge = host
    connection = ctx.deps.connection_id
    code = (await ctx.deps.workspace_runtime.compile_execution_target()).code
    assert isinstance(code, WorkspaceCode)
    scans = Mock(wraps=guards.tokenize)
    monkeypatch.setattr(guards, "tokenize", scans)

    async def reject(gate: Any, reason: str, player: str = "Admin", **kwargs: Any) -> None:
        outcome = await gate.execute(
            connection, player, code=code, mode="function", turn_id="turn", **kwargs,
        )
        assert outcome.reason == reason
        await gate.cleanup(player, "turn")
        assert not bridge.calls

    await reject(gateway, "FORBIDDEN", player="Bob")
    with monkeypatch.context() as patch:
        patch.setattr(gateway._settings.auth, "admins", [])
        await reject(gateway, "FORBIDDEN")
    await reject(_gateway(bridge, tmp_path, enabled=False), "DISABLED")
    await reject(_gateway(bridge, tmp_path, max_code_bytes=1), "CODE_TOO_LARGE")
    await reject(gateway, "INVALID_DEPLOYMENT_ID", deployment_id=" ")
    scans.assert_not_called()
    gateway._rules = replace(
        gateway._rules, banned_identifiers=gateway._rules.banned_identifiers | {"console"},
    )
    await reject(gateway, "GUARD_REJECTED")
    scans.assert_called_once_with(code)

    original = _gateway(bridge, tmp_path)
    forged = WorkspaceCode("while(true){}", code.source_map, code.preflight)
    forged._admission = code._admission
    outcome = await original.execute(connection, "Admin", code=forged, mode="function")
    assert outcome.reason == "GUARD_REJECTED"
    assert not bridge.calls

    code.preflight = dict(code.preflight)
    checker = AsyncMock(return_value={
        "typecheck_status": "failed", "reason": "CHECK_FAILED", "status": "rejected",
    })
    monkeypatch.setattr(dynamic_code, "check_js", checker)
    await reject(original, "CHECK_FAILED")
    checker.assert_awaited_once()
    assert scans.call_count == 3


async def test_plain_js_and_untrusted_wrapper(tmp_path: Path) -> None:
    bridge = FakeBridge()
    gateway = _gateway(bridge, tmp_path)
    report = {"typecheck_status": "passed"}
    for code in ("while(true){}", WorkspaceCode("while(true){}", SourceMap(()), report),
                 WorkspaceCode("return >= 3", SourceMap(()), report)):
        outcome = await gateway.execute(
            uuid4(), "Admin", code=code, mode="function", turn_id="turn",
        )
        await gateway.cleanup("Admin", "turn")
        assert outcome.status == DynamicCodeStatus.REJECTED
        assert not bridge.calls


def test_rules_detach_mutable_input() -> None:
    source = {"console"}
    rules = guards.GuardRules(frozenset(), cast(Any, source))
    source.clear()
    assert rules.banned_identifiers == {"console"}
