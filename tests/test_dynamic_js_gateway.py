"""动态 JS 网关：门禁、协议调用、异常映射与审计。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from mcbe_ws_sdk import (
    CapabilityContext,
    FrameTooLargeError,
    NegotiationError,
    RemoteCallError,
    RequestClosedError,
    RequestTimeoutError,
)

from config.settings import Settings
from services.agent.contracts import (
    CommandExecutor,
    CommandOutcome,
    CommandStatus,
    DynamicCodeStatus,
)
from services.agent.dynamic_js.guards import GuardRulesError
from services.agent.dynamic_js.public import list_history, model_result
from services.agent.progress import ProgressStore
from services.agent.progress.guard import ProgressGuard
from services.agent.tools.dynamic_js import (
    disable_js_deployment,
    execute_js,
    list_js_runtime,
    list_js_subscriptions,
    put_js_deployment,
    unsubscribe_js,
)
from services.agent.workspace_maps import SourceMap, WorkspaceCode, artifact_version
from services.gateway import dynamic_code
from services.gateway.business import HostBusiness
from services.gateway.dynamic_code import V2DynamicCodeGateway
from services.gateway.events import EventBusRegistry
from services.gateway.session_store import HostSessionStore
from services.gateway.settings_map import build_gateway_settings

ROOT = Path(__file__).resolve().parents[1]
GUARDS_FILE = (
    ROOT
    / "MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json"
)


class FakeBridge:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, str, dict[str, Any]]] = []
        self.handler: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None

    async def request(
        self, connection_id: Any, method: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        self.calls.append((connection_id, method, params))
        if self.handler is not None:
            return await self.handler(method, params)
        return {"result": {"ok": True, "value_preview": "3", "value_type": "number"}}


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    dynamic: dict[str, object] = {
        "enabled": True,
        "guards_file": str(GUARDS_FILE),
        "audit_file": str(tmp_path / "dynamic_js_audit.jsonl"),
    }
    dynamic.update(overrides)
    return Settings.model_validate(
        {
            "auth": {"admins": ["Admin"]},
            "permissions": {"file": str(tmp_path / "permissions.json")},
            "agent": {"dynamic_js": dynamic, "workspace": {"enabled": True}},
        }
    )


def _gateway(
    bridge: FakeBridge, tmp_path: Path, **overrides: object
) -> V2DynamicCodeGateway:
    return V2DynamicCodeGateway(bridge, _settings(tmp_path, **overrides))


def _world_gateway(bridge: FakeBridge, tmp_path: Path) -> V2DynamicCodeGateway:
    world = str(uuid4())
    return V2DynamicCodeGateway(bridge, _settings(tmp_path), world_id_nowait=lambda _: world)


def _audit(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


@pytest.mark.parametrize("target", ["world", "schedule"])
async def test_stop_receipt_keeps_original_world_and_owner(tmp_path, target):
    bridge = FakeBridge()
    gateway = _gateway(bridge, tmp_path)
    registry = gateway.scripts
    cid = uuid4()
    registry.bind(cid, "original")
    owner = "Other" if target == "world" else "Admin"
    old = registry.begin(cid, owner, "a", target, "key", "old")
    other = registry.begin(cid, "Other", "b", "schedule", "key", "other")
    entered, release = asyncio.Event(), asyncio.Event()

    async def handler(method, params):
        entered.set()
        await release.wait()
        return {"result": {"ok": True, "deployment_id": "key", "target": target,
                           "removed": True, "stopped_execution_id": "old"}}

    bridge.handler = handler
    task = asyncio.create_task(gateway.delete_deployment(
        cid, "Admin", deployment_id="key", target=target))
    await asyncio.wait_for(entered.wait(), 2)
    pending = registry.begin(cid, owner, "c", target, "key", "candidate")
    registry.disconnect(cid)
    registry.bind(cid, "different")
    foreign = registry.begin(cid, owner, "d", target, "key", "old")
    release.set()
    result = await task
    assert result.status is DynamicCodeStatus.EXECUTED
    assert "stopped_execution_id" not in result.data
    assert old.superseded and not any(r.superseded for r in (other, pending, foreign))
    assert not registry.confirm(old, {"target": target, "deployment_id": "key",
                                      "execution_id": "old", "instance_id": "stale"})


@pytest.mark.parametrize("response", ["INVALID_PARAMS", "timeout", "closed", "legacy"])
async def test_unattested_stop_does_not_retire(tmp_path, response):
    bridge = FakeBridge()
    gateway = _world_gateway(bridge, tmp_path)
    cid = uuid4()
    old = gateway.scripts.begin(cid, "Admin", "a", "world", "key", "old")

    async def handler(method, params):
        if response == "timeout":
            raise RequestTimeoutError("p.stop.1")
        if response == "closed":
            raise RequestClosedError()
        if response == "legacy":
            return {"result": {"ok": True, "deployment_id": "key", "enabled": False}}
        return {"result": {"ok": False, "reason": response}}

    bridge.handler = handler
    result = await gateway.disable_deployment(cid, "Admin", deployment_id="key")
    assert result.status is {"legacy": DynamicCodeStatus.EXECUTED,
                             "INVALID_PARAMS": DynamicCodeStatus.REJECTED}.get(
                                 response, DynamicCodeStatus.UNKNOWN)
    assert not old.superseded


@pytest.mark.asyncio
async def test_disabled_does_not_touch_the_bridge(tmp_path: Path) -> None:
    bridge = FakeBridge()
    audit_path = tmp_path / "dynamic_js_audit.jsonl"
    gateway = _gateway(bridge, tmp_path, enabled=False)

    outcome = await gateway.execute(uuid4(), "Admin", code="return 1", mode="function")

    assert outcome.status is DynamicCodeStatus.DISABLED
    assert bridge.calls == []
    assert not audit_path.exists()


@pytest.mark.asyncio
async def test_non_admin_is_rejected_without_a_request(tmp_path: Path) -> None:
    bridge = FakeBridge()
    audit_path = tmp_path / "dynamic_js_audit.jsonl"
    gateway = _gateway(bridge, tmp_path)

    outcome = await gateway.execute(uuid4(), "Bob", code="return 1", mode="function")

    assert outcome.status is DynamicCodeStatus.REJECTED
    assert outcome.reason == "FORBIDDEN"
    assert bridge.calls == []
    [line] = _audit(audit_path)
    assert line["kind"] == "reject"
    assert line["player"] == "Bob"
    assert line["ok"] is False
    assert line["reason"] == "FORBIDDEN"


@pytest.mark.asyncio
async def test_oversized_code_is_rejected_without_a_request(tmp_path: Path) -> None:
    bridge = FakeBridge()
    audit_path = tmp_path / "dynamic_js_audit.jsonl"
    gateway = _gateway(bridge, tmp_path, max_code_bytes=8)

    outcome = await gateway.execute(
        uuid4(), "Admin", code="return 1234567", mode="function"
    )

    assert outcome.status is DynamicCodeStatus.REJECTED
    assert outcome.reason == "CODE_TOO_LARGE"
    assert bridge.calls == []
    [line] = _audit(audit_path)
    assert line["reason"] == "CODE_TOO_LARGE"
    assert line["bytes"] > 8


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["while (true) {}", "for(let i=0;i<257;i++){}"])
async def test_guard_rejection_never_reaches_the_bridge(tmp_path: Path, code: str) -> None:
    bridge = FakeBridge()
    audit_path = tmp_path / "dynamic_js_audit.jsonl"
    gateway = _gateway(bridge, tmp_path)

    outcome = await gateway.execute(
        uuid4(), "Admin", code=code, mode="function"
    )

    assert outcome.status is DynamicCodeStatus.REJECTED
    assert outcome.reason == "GUARD_REJECTED"
    assert outcome.message.startswith("1:1 ")
    assert bridge.calls == []
    [line] = _audit(audit_path)
    assert line["kind"] == "reject"
    assert line["reason"] == "GUARD_REJECTED"


@pytest.mark.asyncio
async def test_successful_execute_forwards_grants_and_audits(tmp_path: Path) -> None:
    bridge = FakeBridge()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert method == "eval_execute"
        return {
            "result": {
                "ok": True,
                "value_preview": "3",
                "value_type": "number",
                "ticks": 2,
                "logs": ["a"],
                "frames": [],
            }
        }

    bridge.handler = handler
    audit_path = tmp_path / "dynamic_js_audit.jsonl"
    gateway = _gateway(bridge, tmp_path)
    connection_id = uuid4()
    code = "return 1 + 2;"

    outcome = await gateway.execute(connection_id, "Admin", code=code, mode="function")

    assert outcome.status is DynamicCodeStatus.EXECUTED
    assert outcome.message == ""
    assert outcome.value_preview == "3"
    assert outcome.value_type == "number"
    assert outcome.logs == ("a",)

    _, method, params = bridge.calls[0]
    assert method == "eval_execute"
    assert params["code"] == code
    assert params["mode"] == "function"
    assert params["grants"] == ["world_write", "command"]
    assert params["player"] == "Admin"
    assert params["timeout_ms"] == 3000
    assert params["notify_risk"] is True

    [line] = _audit(audit_path)
    assert line["kind"] == "execute"
    assert line["player"] == "Admin"
    assert line["connection_id"] == str(connection_id)
    assert len(line["code_hash"]) == 16
    assert line["mode"] == "function"
    assert line["grants"] == ["world_write", "command"]
    assert line["ok"] is True
    assert line["reason"] is None
    assert line["ticks"] == 2
    assert line["bytes"] == len(code.encode("utf-8"))
    assert line["frames"] == 0


@pytest.mark.asyncio
async def test_allow_commands_false_omits_the_command_grant(tmp_path: Path) -> None:
    bridge = FakeBridge()
    gateway = _gateway(bridge, tmp_path, allow_commands=False)

    await gateway.execute(uuid4(), "Admin", code="return 1", mode="function")

    assert bridge.calls[0][2]["grants"] == ["world_write"]


@pytest.mark.asyncio
async def test_request_timeout_maps_to_unknown_and_cancels(tmp_path: Path) -> None:
    bridge = FakeBridge()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "eval_execute":
            raise RequestTimeoutError("p.x.7")
        return {"result": {"ok": True, "cancelled": True}}

    bridge.handler = handler
    audit_path = tmp_path / "dynamic_js_audit.jsonl"
    gateway = _gateway(bridge, tmp_path)

    outcome = await gateway.execute(uuid4(), "Admin", code="return 1", mode="function")

    assert outcome.status is DynamicCodeStatus.UNKNOWN
    assert outcome.reason == "TIMEOUT"
    assert bridge.calls[0][1] == "eval_execute"
    execution_id = bridge.calls[0][2]["request_id"]
    assert isinstance(execution_id, str) and execution_id
    assert bridge.calls[1][1] == "eval_cancel"
    assert bridge.calls[1][2] == {"id": "p.x.7", "request_id": execution_id}

    kinds = [line["kind"] for line in _audit(audit_path)]
    assert set(kinds) == {"execute", "cancel"}


@pytest.mark.asyncio
async def test_disconnect_after_dispatch_differs_from_failed_negotiation(tmp_path: Path) -> None:
    for error, status in (
        (RequestClosedError(), DynamicCodeStatus.UNKNOWN),
        (NegotiationError("UNSUPPORTED_PROTOCOL", "no v2"), DynamicCodeStatus.UNAVAILABLE),
    ):
        bridge = FakeBridge()

        async def handler(
            method: str, params: dict[str, Any], error: Exception = error
        ) -> dict[str, Any]:
            raise error

        bridge.handler = handler
        gateway = _gateway(bridge, tmp_path)
        outcome = await gateway.execute(
            uuid4(), "Admin", code="return 1", mode="function"
        )
        assert outcome.status is status


@pytest.mark.asyncio
async def test_remote_call_codes_map_to_expected_statuses(tmp_path: Path) -> None:
    cases = {
        "TIMEOUT": DynamicCodeStatus.UNKNOWN,
        "UNSUPPORTED_METHOD": DynamicCodeStatus.UNAVAILABLE,
        "INVALID_PARAMS": DynamicCodeStatus.REJECTED,
    }
    for code, expected in cases.items():
        bridge = FakeBridge()

        async def handler(
            method: str, params: dict[str, Any], code: str = code
        ) -> dict[str, Any]:
            raise RemoteCallError("p.x.1", code=code, message="remote failure")

        bridge.handler = handler
        gateway = _gateway(bridge, tmp_path)
        outcome = await gateway.execute(
            uuid4(), "Admin", code="return 1", mode="function"
        )
        assert outcome.status is expected, code


@pytest.mark.asyncio
async def test_frame_too_large_is_rejected(tmp_path: Path) -> None:
    bridge = FakeBridge()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        raise FrameTooLargeError("frame too large")

    bridge.handler = handler
    gateway = _gateway(bridge, tmp_path)

    outcome = await gateway.execute(uuid4(), "Admin", code="return 1", mode="function")

    assert outcome.status is DynamicCodeStatus.REJECTED
    assert outcome.reason == "FRAME_TOO_LARGE"
    [line] = _audit(tmp_path / "dynamic_js_audit.jsonl")
    assert line["reason"] == outcome.reason and line["status"] == outcome.status.value
    assert "receipt" not in line and "response_bytes" not in line


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "expected"),
    [("CANCELLED", DynamicCodeStatus.CANCELLED), ("HANDLER_FAILED", DynamicCodeStatus.FAILED)],
)
async def test_execute_preserves_addon_error_after_start(
    tmp_path: Path, code: str, expected: DynamicCodeStatus
) -> None:
    bridge = FakeBridge()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {"result": {
            "ok": False, "phase": "running",
            "error": {"code": code, "message": "stopped"},
        }}

    bridge.handler = handler
    outcome = await _gateway(bridge, tmp_path).execute(
        uuid4(), "Admin", code="return 1", mode="function"
    )
    assert outcome.status is expected
    assert outcome.message == "stopped"


@pytest.mark.asyncio
async def test_envelope_failures_are_classified(tmp_path: Path) -> None:
    cases = {
        "WORLD_NOT_READY": DynamicCodeStatus.UNAVAILABLE,
        "EVAL_UNAVAILABLE": DynamicCodeStatus.UNAVAILABLE,
        "RUNTIME_ERROR": DynamicCodeStatus.REJECTED,
        "SYNTAX_ERROR": DynamicCodeStatus.REJECTED,
    }
    for reason, expected in cases.items():
        bridge = FakeBridge()

        async def handler(
            method: str, params: dict[str, Any], reason: str = reason
        ) -> dict[str, Any]:
            return {
                "result": {
                    "ok": False,
                    "reason": reason,
                    "error": {"code": "HANDLER_FAILED", "message": "boom"},
                    "frames": ["at <input>:2"],
                    "logs": ["partial"],
                }
            }

        bridge.handler = handler
        gateway = _gateway(bridge, tmp_path)
        outcome = await gateway.execute(
            uuid4(), "Admin", code="return 1", mode="function"
        )
        assert outcome.status is expected, reason
        assert outcome.message == "boom"
        assert outcome.reason == reason
        assert outcome.frames == ("at <input>:2",)
        assert outcome.logs == ("partial",)


@pytest.mark.asyncio
async def test_audit_write_failure_does_not_change_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = FakeBridge()
    gateway = _gateway(bridge, tmp_path)

    def boom(payload: dict[str, object]) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(gateway, "_append_audit_line", boom)

    outcome = await gateway.execute(uuid4(), "Admin", code="return 1", mode="function")

    assert outcome.status is DynamicCodeStatus.EXECUTED


@pytest.mark.asyncio
async def test_subscribe_forces_the_player_owner(tmp_path: Path) -> None:
    bridge = FakeBridge()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {
            "result": {
                "ok": True,
                "key": params["key"],
                "signal": params["signal"],
                "active": True,
            }
        }

    bridge.handler = handler
    audit_path = tmp_path / "dynamic_js_audit.jsonl"
    gateway = _gateway(bridge, tmp_path)

    outcome = await gateway.subscribe(
        uuid4(),
        "Admin",
        key="demo",
        signal="world.afterEvents.itemUse",
        code="ctx.log(__ev)",
    )

    assert outcome.status is DynamicCodeStatus.EXECUTED
    assert outcome.data and isinstance(outcome.data["typecheck_ms"], int)
    assert outcome.data == {
        "typecheck_ms": outcome.data["typecheck_ms"],
        "key": "demo",
        "signal": "world.afterEvents.itemUse",
        "active": True,
    }
    assert bridge.calls[0][2]["owner"] == "player:Admin"
    assert bridge.calls[0][2]["max_subscriptions"] == 32
    [line] = _audit(audit_path)
    assert line["kind"] == "subscribe"
    assert line["grants"] == ["world_write"]


@pytest.mark.asyncio
async def test_before_events_subscription_reaches_the_addon(
    tmp_path: Path,
) -> None:
    bridge = FakeBridge()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {
            "result": {
                "ok": True,
                "key": params["key"],
                "signal": params["signal"],
                "active": True,
            }
        }

    bridge.handler = handler
    audit_path = tmp_path / "dynamic_js_audit.jsonl"
    gateway = _gateway(bridge, tmp_path)

    outcome = await gateway.subscribe(
        uuid4(),
        "Admin",
        key="demo",
        signal="world.beforeEvents.playerBreakBlock",
        code='if (__ev.player.name === "Admin") __ev.cancel = true;',
    )

    assert outcome.status is DynamicCodeStatus.EXECUTED
    assert bridge.calls[0][1] == "eval_subscribe"
    assert bridge.calls[0][2]["signal"] == "world.beforeEvents.playerBreakBlock"
    assert bridge.calls[0][2]["owner"] == "player:Admin"
    [line] = _audit(audit_path)
    assert line["kind"] == "subscribe"
    assert line["reason"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("signal", "reason"),
    [
        ("system.beforeEvents.startup", "BEFORE_EVENTS_UNSUPPORTED"),
        ("world.beforeEvents.doesNotExist", "UNKNOWN_SIGNAL"),
        ("world.beforeEvents.item-use", "UNKNOWN_SIGNAL"),
        ("world.afterEvents", "UNKNOWN_SIGNAL"),
        ("dimension.beforeEvents.foo", "UNKNOWN_SIGNAL"),
    ],
)
async def test_unsupported_subscription_signals_are_rejected_without_a_request(
    tmp_path: Path, signal: str, reason: str
) -> None:
    bridge = FakeBridge()
    audit_path = tmp_path / "dynamic_js_audit.jsonl"
    gateway = _gateway(bridge, tmp_path)

    outcome = await gateway.subscribe(
        uuid4(), "Admin", key="demo", signal=signal, code="ctx.log(__ev)"
    )

    assert outcome.status is DynamicCodeStatus.REJECTED
    assert outcome.reason == reason
    assert bridge.calls == []
    [line] = _audit(audit_path)
    assert line["reason"] == reason


@pytest.mark.asyncio
async def test_preflight_rejects_wrong_before_events_fields_without_a_request(
    tmp_path: Path,
) -> None:
    bridge = FakeBridge()
    audit_path = tmp_path / "dynamic_js_audit.jsonl"
    gateway = _gateway(bridge, tmp_path)

    outcome = await gateway.subscribe(
        uuid4(),
        "Admin",
        key="demo",
        signal="world.beforeEvents.playerBreakBlock",
        code="ctx.log(__ev.doesNotExist)",
    )

    assert outcome.status is DynamicCodeStatus.REJECTED
    assert outcome.reason == "SAPI_TYPE_ERROR"
    assert bridge.calls == []
    [line] = _audit(audit_path)
    assert line["reason"] == "SAPI_TYPE_ERROR"


@pytest.mark.asyncio
async def test_before_events_deployment_reaches_the_addon(tmp_path: Path) -> None:
    bridge = FakeBridge()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {
            "result": {
                "ok": True,
                "deployment_id": params["deployment_id"],
                "version": 1,
                "status": "ready",
            }
        }

    bridge.handler = handler
    gateway = _world_gateway(bridge, tmp_path)

    outcome = await gateway.put_deployment(
        uuid4(),
        "Admin",
        deployment_id="guard",
        signal="world.beforeEvents.playerBreakBlock",
        code='if (__ev.player.name === "Admin") __ev.cancel = true;',
    )

    assert outcome.status is DynamicCodeStatus.EXECUTED
    assert bridge.calls[0][1] == "eval_deployment_put"
    assert bridge.calls[0][2]["signal"] == "world.beforeEvents.playerBreakBlock"


@pytest.mark.asyncio
async def test_unsupported_before_events_deployment_is_rejected_without_a_request(
    tmp_path: Path,
) -> None:
    bridge = FakeBridge()
    gateway = _world_gateway(bridge, tmp_path)

    outcome = await gateway.put_deployment(
        uuid4(),
        "Admin",
        deployment_id="guard",
        signal="system.beforeEvents.startup",
        code="return;",
    )

    assert outcome.status is DynamicCodeStatus.REJECTED
    assert outcome.reason == "BEFORE_EVENTS_UNSUPPORTED"
    assert bridge.calls == []


@pytest.mark.parametrize("capacity", [{}, {
    "deployment_storage_bytes": 21_000, "storage_limit_bytes": 24_576,
    "storage_remaining_bytes": 3_576,
}])
async def test_world_capacity_from_bridge_to_model(tmp_path, capacity):
    raw = {"ok": True, "storage_bytes": 23_508, **capacity, "deployments": [
        {"deployment_id": kind, "kind": kind, "storage_bytes": 250, "code": "PRIVATE",
         "runtime_status": "failed:PRIVATE", "runtime": {"instance_id": "PRIVATE"}}
        for kind in ("event", "workspace")
    ]}
    bridge = FakeBridge()
    bridge.handler = lambda *_: asyncio.sleep(0, result={"result": raw})
    gateway = _world_gateway(bridge, tmp_path)
    ctx = SimpleNamespace(deps=SimpleNamespace(
        allows=lambda *nodes: True, tool_enabled=lambda name: True,
        connection_id=uuid4(), player_name="Admin", conversation_id="a", dynamic_js=gateway,
    ))
    result = await list_js_runtime(ctx, target="world")
    assert [call[1] for call in bridge.calls] == ["eval_deployment_list"]
    for view in (result, model_result("list_js_runtime", result), list_history("list_js_runtime", result)):
        world = view["data"]["world"]["data"]
        assert {k: v for k, v in world.items() if k.endswith("_bytes")} == {"storage_bytes": 23_508, **capacity}
        assert [row["storage_bytes"] for row in world["deployments"]] == [250, 250]
        assert "PRIVATE" not in str(view) and "1068" not in str(view)


@pytest.mark.parametrize("action", ["put", "disable"])
async def test_world_storage_failure_exposes_only_capacity(tmp_path, action):
    capacity = {"deployment_storage_bytes": 20_000, "storage_limit_bytes": 24_576,
                "storage_remaining_bytes": 4_576, "storage_required_bytes": 24_577,
                "storage_shortfall_bytes": 1}
    raw = {"ok": False, "reason": "STORAGE_BUDGET_EXCEEDED", **capacity,
           "error": {"message": "PRIVATE"}, "details": {"code": "PRIVATE"},
           "runtime": {"instance_id": "PRIVATE"}, "logs": ["PRIVATE"], "errors": ["PRIVATE"]}
    bridge = FakeBridge()
    bridge.handler = lambda *_: asyncio.sleep(0, result={"result": raw})
    ctx = SimpleNamespace(deps=SimpleNamespace(
        allows=lambda *nodes: True, tool_enabled=lambda name: True,
        connection_id=uuid4(), player_name="Admin", dynamic_js=_world_gateway(bridge, tmp_path), request_id="req",
    ))
    if action == "put":
        result = await put_js_deployment(ctx, "game", "world.afterEvents.itemUse", "return;", "gameplay")
    else:
        result = await disable_js_deployment(ctx, "game")
    view = model_result(f"{action}_js_deployment", result)
    assert capacity.items() <= view["data"].items()
    assert view["message"].count("空间不足") == 1 and "PRIVATE" not in str(view)
    assert ("仍在运行" in view["message"]) == (action == "disable")


@pytest.mark.parametrize(("action", "reason", "status"), [
    ("world", "STORAGE_BUDGET_EXCEEDED", "rejected"),
    ("put", "STORAGE_BUDGET_EXCEEDED", "rejected"),
    ("schedule", "STORAGE_BUDGET_EXCEEDED", "rejected"),
    ("world", "STORAGE_WRITE_FAILED", "rejected"),
    ("world", "STORAGE_STATE_UNKNOWN", "unknown"),
])
async def test_only_full_world_disable_explains_running_tasks(
    tmp_path: Path, action: str, reason: str, status: str,
) -> None:
    receipts = json.loads((ROOT / "tests/fixtures/deployment-stop.json").read_text(encoding="utf-8"))
    receipt = receipts["disable_full"] if reason == "STORAGE_BUDGET_EXCEEDED" else {
        "ok": False, "reason": reason, "error": "private storage error",
    }

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {"result": receipt}

    bridge = FakeBridge()
    bridge.handler = handler
    gateway = _world_gateway(bridge, tmp_path)
    cid = uuid4()
    old = gateway.scripts.begin(cid, "Admin", "a", "world", "keep", "old")
    ctx: Any = SimpleNamespace(deps=SimpleNamespace(
        allows=lambda *nodes: True, tool_enabled=lambda name: True,
        connection_id=cid, player_name="Admin", dynamic_js=gateway, request_id="req",
    ))
    if action == "put":
        result = await put_js_deployment(ctx, "keep", "world.afterEvents.itemUse", "return;", "gameplay")
    else:
        result = await disable_js_deployment(ctx, "keep", "schedule" if action == "schedule" else "world")
    assert result["ok"] is False and result["status"] == status
    assert result["reason"] == reason and result["remote_receipt"] is True
    assert len(bridge.calls) == 1 and old is not None and not old.superseded
    assert receipt["error"] not in str(result)
    if action == "schedule":
        assert "世界持久部署" not in result["message"]
    if action == "world" and reason == "STORAGE_BUDGET_EXCEEDED":
        assert result["message"] == "存储空间不足，停用状态未保存，原任务仍在运行。"
    else:
        assert "仍在运行" not in str(result["message"])


@pytest.mark.parametrize(("kind", "mode"), [("event", "deployment"), ("workspace", "function")])
async def test_invalid_world_id_rejected_before_typecheck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, mode: str,
) -> None:
    bridge = FakeBridge()
    gateway = _world_gateway(bridge, tmp_path)
    check = AsyncMock(return_value={"typecheck_status": "passed"})
    monkeypatch.setattr(dynamic_code, "check_js", check)
    cid = uuid4()
    outcome = await gateway.put_deployment(
        cid, "Admin", deployment_id="烟花", signal="world.afterEvents.itemUse", code="return;", kind=kind,
    )
    assert outcome.status is DynamicCodeStatus.REJECTED
    assert outcome.reason == "INVALID_DEPLOYMENT_ID" and "fireworks-1" in outcome.message
    check.assert_not_called()
    assert bridge.calls == []
    [entry] = _audit(tmp_path / "dynamic_js_audit.jsonl")
    assert entry["kind"] == "reject" and entry["ok"] is False
    assert entry["reason"] == outcome.reason and entry["mode"] == mode
    assert entry["player"] == "Admin" and entry["connection_id"] == str(cid)
    assert "return;" not in str(entry)


@pytest.mark.parametrize("key", ["烟花", "计 时", "时" * 128])
async def test_schedule_id_matches_registration_list_and_stop(tmp_path: Path, key: str) -> None:
    bridge = FakeBridge()
    gateway = _gateway(bridge, tmp_path)
    cid = uuid4()
    ctx: Any = SimpleNamespace(deps=SimpleNamespace(
        allows=lambda *nodes: True, tool_enabled=lambda name: True,
        connection_id=cid, player_name="Admin", dynamic_js=gateway, progress=None,
        request_id="turn", conversation_id="chat",
    ))
    await gateway.script_inbox(cid, "world", "Admin", "turn", 1500, conversation_id="chat")
    runtime = {"target": "schedule", "instance_id": "timer", "state": "running"}

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "eval_execute":
            runtime.update(deployment_id=params["deployment_id"].strip(),
                           execution_id=params["execution_id"])
            return {"result": {"ok": True, "runtime": runtime}}
        if method == "eval_registry":
            return {"result": {"ok": True, "schedules": [
                {"owner": "player:Admin", "deployment_id": runtime["deployment_id"]},
            ]}}
        assert method == "eval_deployment_disable"
        return {"result": {"ok": True, "removed": True, "target": params["target"],
                           "deployment_id": params["deployment_id"],
                           "stopped_execution_id": runtime["execution_id"]}}

    bridge.handler = handler
    result = await execute_js(ctx, "ctx.every('tick', 20, () => 1)", deployment_id=f" {key} ")
    assert result["status"] == "executed", result
    assert isinstance(result["data"], dict) and result["data"]["deployment_id"] == key
    (publication,) = gateway.scripts.records_for(cid, "Admin", "chat")
    assert (publication.key, publication.instance) == (key, "timer")
    await gateway.cleanup("Admin", "turn")
    listed = await list_js_subscriptions(ctx)
    assert isinstance(listed["data"], dict)
    (schedule,) = listed["data"]["schedules"]
    assert schedule["deployment_id"] == key
    stopped = await disable_js_deployment(ctx, key, target="schedule")
    assert stopped["ok"] and isinstance(stopped["data"], dict)
    assert stopped["data"]["removed"] and publication.superseded
    assert [(method, params["player"], params.get("deployment_id"))
            for _, method, params in bridge.calls] == [
        ("eval_execute", "Admin", key), ("eval_registry", "Admin", None),
        ("eval_deployment_disable", "Admin", key),
    ]


async def test_schedule_invalid_omitted_and_mismatched_ids(tmp_path: Path) -> None:
    bridge = FakeBridge()
    gateway = _gateway(bridge, tmp_path)
    ctx: Any = SimpleNamespace(deps=SimpleNamespace(
        allows=lambda *nodes: True, tool_enabled=lambda name: True,
        connection_id=uuid4(), player_name="Admin", dynamic_js=gateway, progress=None,
        request_id="turn",
    ))
    code = "ctx.every('tick', 20, () => 1)"
    for key in (" \t ", "时" * 129):
        result = await execute_js(ctx, code, deployment_id=key)
        assert result["status"] == "rejected" and result["reason"] == "INVALID_DEPLOYMENT_ID"
    assert not bridge.calls
    assert (await execute_js(ctx, code))["status"] == "executed"
    assert "deployment_id" not in bridge.calls[0][2]
    await gateway.cleanup("Admin", "turn")
    assert [method for _, method, _ in bridge.calls] == ["eval_execute", "eval_cleanup"]

    async def mismatch(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {"result": {"ok": True, "runtime": {
            "target": "schedule", "deployment_id": "计时", "instance_id": "other",
            "execution_id": "wrong", "state": "running",
        }}}

    bridge.handler = mismatch
    result = await execute_js(ctx, code, deployment_id=" 计时 ")
    assert result["status"] == "unknown" and result["reason"] == "UNCORRELATED_RUNTIME"
    assert len(bridge.calls) == 3


@pytest.mark.asyncio
async def test_unsubscribe_exact_owner_and_late_receipt(tmp_path: Path) -> None:
    bridge = FakeBridge()
    gateway = _gateway(bridge, tmp_path)
    cid = uuid4()
    gateway.scripts.bind(cid, "world")
    key = "界" * 124 + "159"
    old = gateway.scripts.begin(cid, "Admin", "a", "subscription", key, "old")
    other = gateway.scripts.begin(cid, "Other", "b", "subscription", key, "other")
    records = {"player:Admin": "old", "player:Other": "other"}
    pending: list[Any] = []

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "eval_registry":
            return {"result": {"ok": True, "size": 160, "truncated": True, "entries": []}}
        assert method == "eval_unsubscribe"
        assert params == {"key": key, "owner": "player:Admin"}
        removed = records.pop(params["owner"], None)
        if removed:
            pending.append(gateway.scripts.begin(cid, "Admin", "c", "subscription", key, "new"))
        return {"result": {"ok": True, **params, "removed": bool(removed),
                           **({"stopped_execution_id": removed} if removed else {})}}

    async def invoke(name: str, args: dict[str, Any], ctx: Any, tool: Any) -> dict[str, object]:
        return await unsubscribe_js(ctx, **args)

    guard = ProgressGuard(wrapped=cast(Any, SimpleNamespace(call_tool=invoke)))
    store = ProgressStore(tmp_path / "progress.sqlite3")

    async def cancel(player: str, state: str) -> dict[str, Any]:
        run = await store.bind(world_id="world", player_name=player, conversation_id="a",
                               capabilities=lambda: frozenset({"mcai.script"}) if player == "Admin" else frozenset(),
                               prompt="取消订阅")
        ctx: Any = SimpleNamespace(tool_call_id="test", deps=SimpleNamespace(
            allows=lambda *nodes: player == "Admin", tool_enabled=lambda name: True,
            dynamic_js=gateway, connection_id=cid, player_name=player, progress=run,
            request_id="req", tool_timings={}, notify_execution=None,
        ))
        result = await guard.call_tool("unsubscribe_js", {"key": key}, ctx, cast(Any, None))
        assert isinstance(result, dict)
        op = run.task.operations[-1]
        assert op["state"] == state and op.get("reason") == result.get("reason")
        return result

    bridge.handler = handler
    denied = await cancel("Other", "not_sent")
    assert denied["status"] == "rejected" and denied["reason"] == "FORBIDDEN" and not bridge.calls
    outcome = await cancel("Admin", "acknowledged")
    assert outcome["status"] == "executed" and len(bridge.calls) == 1
    assert outcome["data"] == {"key": key, "removed": True}
    assert old is not None and other is not None
    assert old.superseded and not other.superseded and not pending[0].superseded
    again = await cancel("Admin", "failed")
    assert again["status"] == "rejected" and again["reason"] == "NOT_FOUND"
    assert again["remote_receipt"] is True
    assert records == {"player:Other": "other"} and not pending[0].superseded
    assert [call[1] for call in bridge.calls] == ["eval_unsubscribe"] * 2
    assert _audit(tmp_path / "dynamic_js_audit.jsonl")[-1]["reason"] == "NOT_FOUND"


@pytest.mark.asyncio
async def test_another_admin_cannot_unsubscribe_someone_elses_key(tmp_path: Path) -> None:
    bridge = FakeBridge()
    settings = _settings(tmp_path)
    settings.auth.admins = ["Admin", "Bob"]
    gateway = V2DynamicCodeGateway(bridge, settings)

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {"result": {"ok": True, **params, "removed": params["owner"] == "player:Admin"}}

    bridge.handler = handler
    cid = uuid4()
    outcome = await gateway.unsubscribe(cid, "Bob", key="demo")
    assert outcome.reason == "NOT_FOUND"
    assert bridge.calls == [(cid, "eval_unsubscribe", {"key": "demo", "owner": "player:Bob"})]


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["SAPI_TYPE_ERROR", "TYPECHECK_UNAVAILABLE", "SCRIPT_REGISTRY_LIMIT"])
async def test_no_cleanup_before_dispatch(tmp_path, monkeypatch, reason):
    bridge = FakeBridge()
    gateway = _gateway(bridge, tmp_path)
    async def check(*args, **kwargs):
        return {"typecheck_status": "passed" if reason == "SCRIPT_REGISTRY_LIMIT" else "failed",
                "reason": reason}
    monkeypatch.setattr("services.gateway.dynamic_code.check_js", check)
    monkeypatch.setattr(gateway.scripts, "begin", lambda *args, **kwargs: None)
    connection = uuid4()
    result = await gateway.execute(connection, "Admin", code="return 1", mode="function", turn_id="t")
    assert result.reason == reason
    result = await gateway.subscribe(connection, "Admin", key="k", signal="world.afterEvents.itemUse",
                                     code="return 1", temporary=True, request_id="t")
    assert result.reason == reason
    await gateway.cleanup("Admin", "t")
    assert not bridge.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [True, False])
async def test_mixed_turn_keeps_one_cleanup_after_rejection(tmp_path, monkeypatch, cancel):
    bridge = FakeBridge()
    gateway = _gateway(bridge, tmp_path)
    connection = uuid4()
    dispatched = asyncio.Event()
    finish = asyncio.Event()

    async def check(code, **kwargs):
        return ({"typecheck_status": "passed"} if code == "return 1" else
                {"typecheck_status": "failed", "reason": "SAPI_TYPE_ERROR"})

    async def handler(method, params):
        if method == "eval_execute":
            dispatched.set()
            await finish.wait()
        return {"result": {"ok": True}}

    monkeypatch.setattr(dynamic_code, "check_js", check)
    bridge.handler = handler
    await gateway.subscribe(connection, "Admin", key="k", signal="world.afterEvents.itemUse",
                            code="return 1", temporary=True, request_id="t")
    task = asyncio.create_task(gateway.execute(
        connection, "Admin", code="return 1", mode="function", turn_id="t"))
    await asyncio.wait_for(dispatched.wait(), 2)
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finish.set()
    if not cancel:
        await task
    rejected = await gateway.execute(connection, "Admin", code="return 2", mode="function", turn_id="t")
    assert rejected.reason == "SAPI_TYPE_ERROR"
    await gateway.cleanup("Admin", "t")
    await gateway.cleanup("Admin", "t")
    assert [method for _, method, _ in bridge.calls if method != "eval_cancel"] == [
        "eval_subscribe", "eval_execute", "eval_cleanup",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("size,count,schedules", [(0, 0, 0), (3, 1, 0), (3, 0, 0), (0, 0, 1)])
async def test_registry_preserves_scoped_totals(tmp_path, size, count, schedules):
    bridge = FakeBridge()
    async def handler(method, params):
        return {"result": {"ok": True, "owner": "player:Admin", "size": size,
                           "entries": [{"owner": "player:Admin", "key": "a"}] * count,
                           "schedule_size": schedules, "schedules": [],
                           "truncated": size > count or bool(schedules)}}
    bridge.handler = handler
    data = (await _gateway(bridge, tmp_path).list_subscriptions(uuid4(), "Admin")).data
    assert data["size"] == size and len(data["entries"]) == count
    assert data["schedule_size"] == schedules and data["schedules"] == []
    assert data.get("truncated", False) == (size > count or bool(schedules))


@pytest.mark.asyncio
async def test_list_subscriptions_filters_by_owner(tmp_path: Path) -> None:
    bridge = FakeBridge()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {
            "result": {
                "ok": True,
                "size": 2,
                "entries": [
                    {"key": "mine", "signal": "s1", "owner": "player:Admin", "hits": 2},
                    {"key": "theirs", "signal": "s2", "owner": "player:Other", "hits": 4},
                ],
            }
        }

    bridge.handler = handler
    gateway = _gateway(bridge, tmp_path)
    connection_id = uuid4()

    outcome = await gateway.list_subscriptions(connection_id, "Admin")

    assert outcome.status is DynamicCodeStatus.EXECUTED
    assert outcome.data == {
        "size": 1,
        "entries": [
            {"key": "mine", "signal": "s1", "owner": "player:Admin", "hits": 2}
        ],
    }
    assert bridge.calls[0][1] == "eval_registry"


@pytest.mark.parametrize("hit", [True, False])
async def test_cancel_in_flight_when_sdk_times_out(tmp_path, monkeypatch, hit):
    bridge = FakeBridge()
    gateway = _gateway(bridge, tmp_path)
    monkeypatch.setattr(dynamic_code, "DEADLINE_SECONDS", 0.01)
    started = asyncio.Event()
    timed_out = asyncio.Event()
    release = asyncio.Event()

    async def handler(method, params):
        if method == "eval_execute":
            await started.wait()
            timed_out.set()
            raise RequestTimeoutError("p.epoch.42")
        if not started.is_set():
            started.set()
            await release.wait()
            return {"result": {"ok": True, "cancelled": hit}}
        return {"result": {"ok": True, "cancelled": True}}

    bridge.handler = handler
    task = asyncio.create_task(gateway.execute(uuid4(), "Admin", code="return 1", mode="function"))
    await asyncio.wait_for(timed_out.wait(), timeout=10)
    await asyncio.sleep(0)  # 让迟到观察者接收 SDK 超时
    release.set()
    result = await task
    assert result.status == DynamicCodeStatus.UNKNOWN
    await asyncio.gather(*gateway._transport._watchers)
    execution = bridge.calls[0][2]["execution_id"]
    cancels = [params for _, method, params in bridge.calls if method == "eval_cancel"]
    expected = [{"id": execution, "request_id": execution}]
    if not hit:
        expected.append({"id": "p.epoch.42", "request_id": execution})
    assert cancels == expected
    lines = _audit(tmp_path / "dynamic_js_audit.jsonl")
    assert [line["cancel_outcome"] for line in lines if line["kind"] == "cancel"] == (
        ["hit"] if hit else ["miss", "hit"]
    )
    [execute] = [line for line in lines if line["kind"] == "execute"]
    assert execute["cancel_outcome"] == ("hit" if hit else "miss")


@pytest.mark.parametrize(("reply", "status", "reason", "receipt"), [
    ({"ok": 1}, "unknown", "INVALID_RESPONSE", "invalid"),
    ({"ok": False}, "unknown", "INVALID_RESPONSE", "invalid"),
    ({"ok": True, "business_ok": False}, "failed", "BUSINESS_FAILED", "handled"),
    ({"ok": True, "runtime": {}}, "unknown", "UNCORRELATED_RUNTIME", "handled"),
    ({"ok": False, "reason": "GUARD_REJECTED"}, "rejected", "GUARD_REJECTED", "handled"),
])
async def test_execute_audits_classified_outcome(tmp_path, reply, status, reason, receipt):
    bridge = FakeBridge()
    bridge.handler = lambda *_: asyncio.sleep(0, result={"result": reply})
    gateway = _gateway(bridge, tmp_path)
    result = await gateway.execute(uuid4(), "Admin", code="return 1", mode="function")
    assert (result.status.value, result.reason) == (status, reason)
    [line] = _audit(tmp_path / "dynamic_js_audit.jsonl")
    assert (line["status"], line["reason"], line["receipt"]) == (status, reason, receipt)
    assert line["ok"] is False and len(bridge.calls) == 1


@pytest.mark.asyncio
async def test_outer_deadline_returns_unknown_and_cancels_by_correlation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = FakeBridge()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "eval_execute":
            await asyncio.sleep(0.05)
            raise RequestTimeoutError("p.epoch.42")
        return {"result": {"ok": True, "cancelled": True}}

    bridge.handler = handler
    audit_path = tmp_path / "dynamic_js_audit.jsonl"
    gateway = _gateway(bridge, tmp_path)
    monkeypatch.setattr(dynamic_code, "DEADLINE_SECONDS", 0.01)

    outcome = await gateway.execute(uuid4(), "Admin", code="return 1", mode="function")

    assert outcome.status is DynamicCodeStatus.UNKNOWN
    assert outcome.reason == "TIMEOUT"

    await asyncio.sleep(0.15)
    execution_id = bridge.calls[0][2]["request_id"]
    cancels = [call for call in bridge.calls if call[1] == "eval_cancel"]
    assert cancels, bridge.calls
    assert cancels[0][2] == {"id": execution_id, "request_id": execution_id}
    kinds = [line["kind"] for line in _audit(audit_path)]
    assert set(kinds) == {"execute", "cancel"}


@pytest.mark.asyncio
async def test_missing_receipt_is_audited_as_timeout_with_one_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = FakeBridge()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "eval_execute":
            await asyncio.sleep(0.2)
            return {"result": {"ok": True}}
        return {"result": {"ok": True, "cancelled": False}}

    bridge.handler = handler
    audit_path = tmp_path / "dynamic_js_audit.jsonl"
    gateway = _gateway(bridge, tmp_path)
    monkeypatch.setattr(dynamic_code, "DEADLINE_SECONDS", 0.02)

    outcome = await gateway.execute(uuid4(), "Admin", code="return 1", mode="function")

    assert outcome.status is DynamicCodeStatus.UNKNOWN
    assert outcome.reason == "TIMEOUT"
    assert outcome.execution_phase == "unknown"
    assert outcome.side_effects == "possible"

    [execute] = [line for line in _audit(audit_path) if line["kind"] == "execute"]
    assert execute["receipt"] == "timeout"
    assert execute["status"] == "unknown"
    assert execute["cancel_outcome"] == "miss"
    assert isinstance(execute["cancel_ms"], float)
    assert isinstance(execute["request_bytes"], int) and execute["request_bytes"] > 0
    assert "response_bytes" not in execute

    execution_id = bridge.calls[0][2]["request_id"]
    cancels = [call for call in bridge.calls if call[1] == "eval_cancel"]
    assert len(cancels) == 1
    assert cancels[0][2] == {"id": execution_id, "request_id": execution_id}

    await asyncio.sleep(0.25)


@pytest.mark.asyncio
async def test_late_receipt_before_the_deadline_is_executed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = FakeBridge()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "eval_execute":
            await asyncio.sleep(0.05)
            return {
                "result": {
                    "ok": True,
                    "value_preview": "1",
                    "value_type": "number",
                }
            }
        return {"result": {"ok": True, "cancelled": True}}

    bridge.handler = handler
    audit_path = tmp_path / "dynamic_js_audit.jsonl"
    gateway = _gateway(bridge, tmp_path)
    monkeypatch.setattr(dynamic_code, "DEADLINE_SECONDS", 0.5)

    outcome = await gateway.execute(uuid4(), "Admin", code="return 1", mode="function")

    assert outcome.status is DynamicCodeStatus.EXECUTED
    assert outcome.value_preview == "1"
    [execute] = _audit(audit_path)
    assert execute["kind"] == "execute"
    assert execute["receipt"] == "handled"
    assert execute["ok"] is True
    assert execute["round_trip_ms"] >= 40
    assert outcome.data and execute["typecheck_ms"] == outcome.data["typecheck_ms"]
    assert isinstance(execute["response_bytes"], int) and execute["response_bytes"] > 0
    assert "cancel_outcome" not in execute
    assert not any(call[1] == "eval_cancel" for call in bridge.calls)


@pytest.mark.asyncio
async def test_execution_timeout_receipt_is_unknown_and_not_replayed(
    tmp_path: Path,
) -> None:
    bridge = FakeBridge()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {
            "result": {
                "ok": False,
                "reason": "EXECUTION_TIMEOUT",
                "phase": "running",
                "error": {"code": "EXECUTION_TIMEOUT", "message": "execution timed out"},
            }
        }

    bridge.handler = handler
    audit_path = tmp_path / "dynamic_js_audit.jsonl"
    gateway = _gateway(bridge, tmp_path)

    outcome = await gateway.execute(uuid4(), "Admin", code="return 1", mode="function")

    assert outcome.status is DynamicCodeStatus.UNKNOWN
    assert outcome.reason == "EXECUTION_TIMEOUT"
    assert outcome.execution_phase == "unknown"
    assert outcome.side_effects == "possible"
    assert outcome.message == "execution timed out"

    [execute] = _audit(audit_path)
    assert execute["receipt"] == "handled"
    assert execute["status"] == "unknown"
    assert execute["ok"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("acknowledged", "expected"), [(True, "hit"), (False, "miss")]
)
async def test_cancel_hit_and_miss_are_recorded_separately(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    acknowledged: bool,
    expected: str,
) -> None:
    bridge = FakeBridge()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "eval_execute":
            await asyncio.sleep(0.2)
            return {"result": {"ok": True}}
        return {"result": {"ok": True, "cancelled": acknowledged}}

    bridge.handler = handler
    audit_path = tmp_path / "dynamic_js_audit.jsonl"
    gateway = _gateway(bridge, tmp_path)
    monkeypatch.setattr(dynamic_code, "DEADLINE_SECONDS", 0.02)

    outcome = await gateway.execute(uuid4(), "Admin", code="return 1", mode="function")
    assert outcome.status is DynamicCodeStatus.UNKNOWN

    lines = _audit(audit_path)
    [execute] = [line for line in lines if line["kind"] == "execute"]
    [cancel] = [line for line in lines if line["kind"] == "cancel"]
    assert execute["cancel_outcome"] == expected
    assert cancel["cancel_outcome"] == expected
    assert cancel["cancelled"] is acknowledged
    assert cancel["ok"] is True
    assert isinstance(cancel["cancel_ms"], float)

    assert len([c for c in bridge.calls if c[1] == "eval_cancel"]) == 1

    await asyncio.sleep(0.25)


@pytest.mark.asyncio
async def test_cancel_request_failure_is_audited_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = FakeBridge()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "eval_execute":
            await asyncio.sleep(0.2)
            return {"result": {"ok": True}}
        raise RuntimeError("cancel transport gone")

    bridge.handler = handler
    audit_path = tmp_path / "dynamic_js_audit.jsonl"
    gateway = _gateway(bridge, tmp_path)
    monkeypatch.setattr(dynamic_code, "DEADLINE_SECONDS", 0.02)

    outcome = await gateway.execute(uuid4(), "Admin", code="return 1", mode="function")
    assert outcome.status is DynamicCodeStatus.UNKNOWN

    lines = _audit(audit_path)
    [execute] = [line for line in lines if line["kind"] == "execute"]
    [cancel] = [line for line in lines if line["kind"] == "cancel"]
    assert execute["cancel_outcome"] == "failed"
    assert cancel["cancel_outcome"] == "failed"
    assert cancel["ok"] is False
    assert cancel["reason"] == "RuntimeError"
    assert "cancelled" not in cancel

    await asyncio.sleep(0.25)


@pytest.mark.asyncio
async def test_tool_cancellation_sends_an_immediate_targeted_cancel(
    tmp_path: Path,
) -> None:
    bridge = FakeBridge()
    release = asyncio.Event()
    execute_dispatched = asyncio.Event()
    cancel_dispatched = asyncio.Event()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "eval_execute":
            execute_dispatched.set()
            await release.wait()
            return {"result": {"ok": True}}
        if method == "eval_cancel":
            cancel_dispatched.set()
        return {"result": {"ok": True, "cancelled": True}}

    bridge.handler = handler
    gateway = _gateway(bridge, tmp_path)

    run = asyncio.create_task(
        gateway.execute(uuid4(), "Admin", code="return 1", mode="function")
    )
    await asyncio.wait_for(execute_dispatched.wait(), timeout=5)
    execution_calls = [call for call in bridge.calls if call[1] == "eval_execute"]
    assert len(execution_calls) == 1
    execution_id = execution_calls[0][2]["request_id"]

    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run

    await asyncio.wait_for(cancel_dispatched.wait(), timeout=5)

    cancel_calls = [call for call in bridge.calls if call[1] == "eval_cancel"]
    assert len(cancel_calls) == 1
    cancel = cancel_calls[0]
    assert cancel[2] == {"id": execution_id, "request_id": execution_id}

    release.set()
    await asyncio.sleep(0.01)


# ---------------------------------------------------------------------------
# host.command.request (ctx.cmd reverse channel)
# ---------------------------------------------------------------------------


class FakeJWT:
    def restore(self, player_name: str) -> None:
        return None

    def verify(self, player_name: str, token: str) -> bool:
        return False

    def refresh(self, player_name: str) -> None:
        return None


class FakeWorld:
    def __init__(self, outcome: CommandOutcome | None = None) -> None:
        self.calls: list[dict[str, object]] = []
        self.outcome = outcome or CommandOutcome(
            status=CommandStatus.OK,
            executor=CommandExecutor.ADDON,
            command="say hi",
            output="hi",
            success_count=1,
        )

    async def run_command(
        self, connection_id: Any, player_name: str, *, command: str, executor: Any
    ) -> CommandOutcome:
        self.calls.append(
            {
                "connection_id": connection_id,
                "player_name": player_name,
                "command": command,
                "executor": executor,
            }
        )
        return self.outcome


def _command_business(
    settings: Settings,
    sessions: HostSessionStore,
    world: FakeWorld,
) -> HostBusiness:
    return HostBusiness(
        registry=SimpleNamespace(register=lambda *args, **kwargs: None),  # type: ignore[arg-type]
        streams=SimpleNamespace(register=lambda *args, **kwargs: None),  # type: ignore[arg-type]
        manager=None,
        sessions=sessions,
        buses=EventBusRegistry(),
        agent_app=SimpleNamespace(world_id_nowait=lambda _: None),
        settings=settings,
        jwt_handler=FakeJWT(),  # type: ignore[arg-type]
        flow=build_gateway_settings(settings).flow,
        world=world,
    )


def _command_settings() -> Settings:
    return Settings.model_validate({
        "auth": {"admins": ["Admin"]},
        "agent": {"dynamic_js": {"enabled": True, "allow_commands": True}},
    })


@pytest.mark.parametrize("switch", ["enabled", "allow_commands"])
async def test_host_command_request_respects_switches(switch: str) -> None:
    settings = _command_settings()
    setattr(settings.agent.dynamic_js, switch, False)
    sessions = HostSessionStore()
    cid = uuid4()
    sessions.create(cid)
    sessions.player(cid, "Admin").authenticated = True
    world = FakeWorld()
    result = await _command_business(settings, sessions, world)._handle_command_request(
        "host.command.request", {"command": "say hi", "player": "Admin"},
        CapabilityContext(connection_id=str(cid)),
    )
    assert world.calls == []
    assert not result["ok"] and result["reason"] == "DISABLED"


@pytest.mark.asyncio
async def test_host_command_request_runs_for_an_authenticated_admin() -> None:
    settings = _command_settings()
    sessions = HostSessionStore()
    connection_id = uuid4()
    sessions.create(connection_id)
    sessions.player(connection_id, "Admin").authenticated = True
    world = FakeWorld()
    business = _command_business(settings, sessions, world)
    context = CapabilityContext(connection_id=str(connection_id))

    result = await business._handle_command_request(  # noqa: SLF001
        "host.command.request",
        {"command": "say hi", "player": "Admin"},
        context,
    )

    assert result == {"ok": True, "output": "hi", "success_count": 1}
    assert world.calls == [
        {
            "connection_id": connection_id,
            "player_name": "Admin",
            "command": "say hi",
            "executor": CommandExecutor.ADDON,
        }
    ]


@pytest.mark.asyncio
async def test_host_command_request_rejects_non_admin() -> None:
    settings = _command_settings()
    sessions = HostSessionStore()
    connection_id = uuid4()
    sessions.create(connection_id)
    sessions.player(connection_id, "Bob").authenticated = True
    world = FakeWorld()
    business = _command_business(settings, sessions, world)
    context = CapabilityContext(connection_id=str(connection_id))

    result = await business._handle_command_request(  # noqa: SLF001
        "host.command.request",
        {"command": "say hi", "player": "Bob"},
        context,
    )

    assert result["ok"] is False
    assert result["reason"] == "FORBIDDEN"
    assert world.calls == []


@pytest.mark.asyncio
async def test_host_command_request_rejects_an_unknown_identity() -> None:
    settings = _command_settings()
    sessions = HostSessionStore()
    connection_id = uuid4()
    sessions.create(connection_id)
    sessions.player(connection_id, "Admin").authenticated = True
    world = FakeWorld()
    business = _command_business(settings, sessions, world)
    context = CapabilityContext(connection_id=str(connection_id))

    result = await business._handle_command_request(  # noqa: SLF001
        "host.command.request",
        {"command": "say hi", "player": "Mallory"},
        context,
    )

    assert result["ok"] is False
    assert result["reason"] == "UNAUTHORIZED"
    assert world.calls == []


@pytest.mark.asyncio
async def test_host_command_request_applies_the_denylist_before_the_world() -> None:
    settings = _command_settings()
    sessions = HostSessionStore()
    connection_id = uuid4()
    sessions.create(connection_id)
    sessions.player(connection_id, "Admin").authenticated = True
    world = FakeWorld()
    business = _command_business(settings, sessions, world)
    context = CapabilityContext(connection_id=str(connection_id))

    result = await business._handle_command_request(  # noqa: SLF001
        "host.command.request",
        {"command": "execute as @a run op @s", "player": "Admin"},
        context,
    )

    assert result["ok"] is False
    assert result["reason"] == "COMMAND_DENIED"
    assert "op" in str(result["message"])
    assert world.calls == []


@pytest.mark.asyncio
async def test_host_command_request_reports_an_unbound_world() -> None:
    settings = _command_settings()
    sessions = HostSessionStore()
    connection_id = uuid4()
    sessions.create(connection_id)
    sessions.player(connection_id, "Admin").authenticated = True
    business = HostBusiness(
        registry=SimpleNamespace(register=lambda *args, **kwargs: None),  # type: ignore[arg-type]
        streams=SimpleNamespace(register=lambda *args, **kwargs: None),  # type: ignore[arg-type]
        manager=None,
        sessions=sessions,
        buses=EventBusRegistry(),
        agent_app=SimpleNamespace(world_id_nowait=lambda _: None),
        settings=settings,
        jwt_handler=FakeJWT(),  # type: ignore[arg-type]
        flow=build_gateway_settings(settings).flow,
    )
    context = CapabilityContext(connection_id=str(connection_id))

    result = await business._handle_command_request(  # noqa: SLF001
        "host.command.request",
        {"command": "say hi", "player": "Admin"},
        context,
    )

    assert result["ok"] is False
    assert result["reason"] == "UNAVAILABLE"


# ---------------------------------------------------------------------------
# Startup validation (independent of the enabled switch)
# ---------------------------------------------------------------------------


def test_gateway_requires_the_guards_file_even_when_disabled(tmp_path: Path) -> None:
    settings = Settings.model_validate(
        {
            "agent": {
                "dynamic_js": {
                    "enabled": False,
                    "guards_file": str(tmp_path / "missing-guards.json"),
                    "audit_file": str(tmp_path / "audit.jsonl"),
                }
            }
        }
    )

    with pytest.raises(GuardRulesError, match="missing-guards.json"):
        V2DynamicCodeGateway(FakeBridge(), settings)


def test_gateway_rejects_a_malformed_guards_file_even_when_disabled(
    tmp_path: Path,
) -> None:
    broken = tmp_path / "guards.json"
    broken.write_text("{not json", encoding="utf-8")
    settings = Settings.model_validate(
        {
            "agent": {
                "dynamic_js": {
                    "enabled": False,
                    "guards_file": str(broken),
                    "audit_file": str(tmp_path / "audit.jsonl"),
                }
            }
        }
    )

    with pytest.raises(GuardRulesError, match="valid JSON"):
        V2DynamicCodeGateway(FakeBridge(), settings)


def test_gateway_requires_the_audit_parent_even_when_disabled(
    tmp_path: Path,
) -> None:
    settings = Settings.model_validate(
        {
            "agent": {
                "dynamic_js": {
                    "enabled": False,
                    "guards_file": str(GUARDS_FILE),
                    "audit_file": str(tmp_path / "missing" / "audit.jsonl"),
                }
            }
        }
    )

    with pytest.raises(ValueError, match="parent directory"):
        V2DynamicCodeGateway(FakeBridge(), settings)


@pytest.mark.asyncio
async def test_deployment_capabilities_use_addon_contract_and_admin_gate(tmp_path: Path) -> None:
    bridge = FakeBridge()
    gateway = _world_gateway(bridge, tmp_path)
    connection_id = uuid4()

    put = await gateway.put_deployment(
        connection_id,
        "Admin",
        deployment_id="build_gate",
        signal="world.afterEvents.itemUse",
        code="ctx.log(__ev)",
    )
    listed = await gateway.list_deployments(connection_id, "Admin")
    disabled = await gateway.disable_deployment(
        connection_id, "Admin", deployment_id="build_gate"
    )
    deleted = await gateway.delete_deployment(
        connection_id, "Admin", deployment_id="build_gate"
    )

    assert put.status is DynamicCodeStatus.EXECUTED
    assert [call[1] for call in bridge.calls] == [
        "eval_deployment_put",
        "eval_deployment_list",
        "eval_deployment_disable",
        "eval_deployment_delete",
    ]
    assert bridge.calls[0][2] == {
        "deployment_id": "build_gate",
        "signal": "world.afterEvents.itemUse",
        "code": "ctx.log(__ev)",
        "player": "Admin",
        "execution_id": bridge.calls[0][2]["execution_id"],
    }
    assert bridge.calls[0][2]["execution_id"]
    assert bridge.calls[1][2] == {}
    expected = {"deployment_id": "build_gate", "player": "Admin", "target": "world"}
    assert bridge.calls[2][2] == bridge.calls[3][2] == expected
    for action in (gateway.disable_deployment, gateway.delete_deployment):
        stopped = await action(connection_id, "Admin", deployment_id="build_gate", target="schedule")
        assert bridge.calls[-1][2] == {**expected, "target": "schedule"}
        assert stopped.side_effects == "schedule_cleanup"
    assert listed.execution_phase == "persisted"
    assert disabled.side_effects == "deployment_state"
    assert "仍占用" in disabled.message
    assert deleted.status is DynamicCodeStatus.EXECUTED

    denied = await gateway.list_deployments(connection_id, "Guest")
    assert denied.status is DynamicCodeStatus.REJECTED
    assert len(bridge.calls) == 6


@pytest.mark.asyncio
async def test_temporary_subscription_cleanup_is_scoped_to_player_and_request(
    tmp_path: Path,
) -> None:
    bridge = FakeBridge()
    gateway = _gateway(bridge, tmp_path)
    connection_id = uuid4()

    outcome = await gateway.subscribe(
        connection_id,
        "Admin",
        key="probe",
        signal="world.afterEvents.itemUse",
        code="ctx.log(__ev)",
        temporary=True,
        request_id="turn-123",
    )
    cleaned = await gateway.cleanup("Admin", "turn-123")
    repeated = await gateway.cleanup("Admin", "turn-123")

    assert outcome.status is DynamicCodeStatus.EXECUTED
    assert bridge.calls[0][2]["temporary"] is True
    assert bridge.calls[0][2]["request_id"] == "turn-123"
    assert outcome.data and outcome.data["lifetime"] == "turn"
    assert outcome.data["expires_at"] == "turn_end"
    assert not outcome.message
    assert bridge.calls[1] == (
        connection_id,
        "eval_cleanup",
        {"owner": "player:Admin", "request_id": "turn-123"},
    )
    assert cleaned.data == {"removed": 0}
    assert repeated.data == {"removed": 0}
    assert len(bridge.calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [None, "players/A/game.ts", "/private/game.ts"])
async def test_workspace_deployment_uses_world_kind_payload_and_reports_persistence(
    tmp_path: Path, entry: str | None,
) -> None:
    bridge = FakeBridge()
    connection_id = uuid4()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert method == "eval_deployment_put"
        return {
            "result": {
                "ok": True,
                "kind": "workspace",
                "deployment_id": params["deployment_id"],
                "version": 3,
                "status": "ready",
                "persistent": True,
                "restore_on_reload": True,
                "runtime": {
                    "target": "world", "deployment_id": params["deployment_id"],
                    "version": 3, "instance_id": "i-workspace", "state": "registered",
                    "errors": ["PRIVATE_BODY"],
                    "execution_id": params["execution_id"],
                    "listeners": 1, "active_tasks": 2, "completed": 0,
                    "last_success_tick": None,
                },
            }
        }

    bridge.handler = handler
    gateway = _world_gateway(bridge, tmp_path)

    code = "ctx.log('workspace');"
    metadata = {}
    if entry is not None:
        code = WorkspaceCode(code, SourceMap(()), {
            "entry": entry, "typecheck_status": "passed", "diagnostics": ["PRIVATE_SOURCE"],
        })
        assert code._admit(gateway._rules) is None
        if entry == "players/A/game.ts":
            metadata = {"entry": entry, "compile_hash": artifact_version(code)}
    outcome = await gateway.put_workspace_deployment(
        connection_id,
        "Admin",
        deployment_id="project",
        code=code,
        request_id="turn-1",
    )

    assert outcome.status is DynamicCodeStatus.EXECUTED
    assert bridge.calls[0][1] == "eval_deployment_put"
    params = bridge.calls[0][2]
    assert params == {
        "deployment_id": "project",
        "kind": "workspace",
        "code": "ctx.log('workspace');",
        "player": "Admin",
        "execution_id": params["execution_id"],
        **metadata,
    }
    assert type(params["code"]) is str
    assert params["execution_id"]
    assert "signal" not in params
    assert outcome.data is not None
    assert outcome.data["persistent"] is True
    assert outcome.data["restore_on_reload"] is True
    assert outcome.data["lifecycle"] == "persistent"
    assert outcome.data["kind"] == "workspace"
    assert outcome.data["target"] == "world"
    assert outcome.data["version"] == 3
    assert outcome.data["runtime"]["instance_id"] == "i-workspace"
    assert "PRIVATE_BODY" not in str(outcome.data)
    assert outcome.execution_phase == "persisted"
    assert outcome.side_effects == "deployment_state"
    assert not outcome.message and outcome.data["effect_verified"] is False

    # Event deployments keep their existing payload shape without a kind field.
    bridge.calls.clear()
    bridge.handler = lambda method, params: asyncio.sleep(0, result={
        "result": {"ok": True, "deployment_id": params["deployment_id"], "version": 1, "status": "ready",
                   "code": "PRIVATE_BODY", "runtime": {"instance_id": "PRIVATE_BODY"}}
    })
    event = await gateway.put_deployment(
        connection_id, "Admin", deployment_id="event", signal="world.afterEvents.itemUse",
        code="ctx.log(__ev)",
    )
    assert event.status is DynamicCodeStatus.EXECUTED
    assert "PRIVATE_BODY" not in str(event.data)
    assert set(bridge.calls[0][2]) == {"deployment_id", "signal", "code", "player", "execution_id"}
    assert "kind" not in bridge.calls[0][2]


@pytest.mark.parametrize(("reply", "status", "expected"), [
    ({"reason": "STORAGE_STATE_UNKNOWN"}, "unknown", "STORAGE_STATE_UNKNOWN"),
    ({"reason": "ENTRY_FAILED", "phase": "running", "persisted": True}, "failed", "入口执行失败"),
    ({"reason": "ENTRY_FAILED", "phase": "running", "persisted": True,
      "error": {"message": "初始化失败：缺少记分板"}}, "failed", "初始化失败：缺少记分板"),
])
async def test_workspace_failure_message_matches_receipt(tmp_path, reply, status, expected):
    bridge = FakeBridge()
    bridge.handler = lambda *_: asyncio.sleep(0, result={"result": {"ok": False, **reply}})
    gateway = _world_gateway(bridge, tmp_path)
    result = await gateway.put_workspace_deployment(
        uuid4(), "Admin", deployment_id="project", code="ctx.log('workspace');",
    )
    assert result.status.value == status
    assert expected in result.message and "拒绝" not in result.message
    assert result.data["remote_receipt"] is True
    assert result.data.get("persisted") == reply.get("persisted")
    [line] = _audit(tmp_path / "dynamic_js_audit.jsonl")
    assert line["status"] == status and line["reason"] == reply["reason"] and not line["ok"]


@pytest.mark.asyncio
async def test_workspace_deployment_storage_unknown_is_reported_unknown(
    tmp_path: Path,
) -> None:
    bridge = FakeBridge()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {
            "result": {
                "ok": False,
                "reason": "STORAGE_STATE_UNKNOWN",
                "error": {"code": "STORAGE_STATE_UNKNOWN", "message": "storage state is unknown"},
            }
        }

    bridge.handler = handler
    gateway = _world_gateway(bridge, tmp_path)
    connection_id = uuid4()

    outcome = await gateway.put_workspace_deployment(
        connection_id, "Admin", deployment_id="project", code="ctx.log('workspace');"
    )

    assert outcome.status is DynamicCodeStatus.UNKNOWN
    assert outcome.reason == "STORAGE_STATE_UNKNOWN"
    assert outcome.execution_phase == "not_started"
    # Unknown keeps the publication for reconciliation; it is not discarded as rejected.
    assert len(gateway.scripts.owned(connection_id, "Admin")) == 1


@pytest.mark.asyncio
async def test_deployment_list_projects_workspace_fields_without_code(tmp_path: Path) -> None:
    bridge = FakeBridge()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return {
            "result": {
                "ok": True,
                "schema": 2,
                "deployments": [
                    {
                        "deployment_id": "project",
                        "schema": 1,
                        "kind": "workspace",
                        "version": 2,
                        "entry": "players/A/game.ts",
                        "compile_hash": "a" * 64,
                        "enabled": True,
                        "status": "ready",
                        "updated_at": 123,
                        "runtime_status": "ready",
                        "listeners": 2,
                        "active_tasks": 1,
                        "completed": 4,
                        "last_success_tick": 77,
                        "task_failures": 0,
                        "event_failures": 0,
                        "code": "SOURCE_MARKER",
                        "error": "private details",
                        "runtime": {
                            "target": "world", "instance_id": "i1", "state": "running",
                            "listeners": 2, "active_tasks": 1, "completed": 4,
                            "last_success_tick": 77, "task_failures": 0,
                            "event_failures": 0, "errors_truncated": False,
                            "private": "hidden",
                        },
                    }
                ],
            }
        }

    bridge.handler = handler
    gateway = _gateway(bridge, tmp_path)
    outcome = await gateway.list_deployments(uuid4(), "Admin")

    assert outcome.status is DynamicCodeStatus.EXECUTED
    assert outcome.data is not None
    [row] = outcome.data["deployments"]
    assert row["kind"] == "workspace"
    assert row["entry"] == "players/A/game.ts" and row["compile_hash"] == "a" * 64
    assert row["listeners"] == 2 and row["active_tasks"] == 1
    assert row["last_success_tick"] == 77
    assert row["runtime"] == {
        "target": "world", "state": "running",
        "listeners": 2, "active_tasks": 1, "completed": 4,
        "last_success_tick": 77, "task_failures": 0,
        "event_failures": 0, "errors_truncated": False,
    }
    assert "code" not in row and "error" not in row
    assert "private" not in row["runtime"]


@pytest.mark.asyncio
async def test_restored_workspace_instance_fault_correlates_to_original_version(
    tmp_path: Path,
) -> None:
    bridge = FakeBridge()
    gateway = _gateway(bridge, tmp_path)
    connection_id = uuid4()
    gateway.scripts.bind(connection_id, "world-1")
    await gateway.script_inbox(connection_id, "world-1", "Admin", "origin", 512, conversation_id="c1")
    executions: list[str] = []

    async def deploy(method: str, params: dict[str, Any]) -> dict[str, Any]:
        executions.append(params["execution_id"])
        return {
            "result": {
                "ok": True,
                "kind": "workspace",
                "deployment_id": "project",
                "version": 1,
                "status": "ready", "persistent": True, "restore_on_reload": True,
                "runtime": {
                    "target": "world", "deployment_id": "project", "version": 1,
                    "execution_id": params["execution_id"], "instance_id": "i1",
                    "state": "registered", "listeners": 1, "active_tasks": 0,
                },
            }
        }

    bridge.handler = deploy
    put = await gateway.put_workspace_deployment(
        connection_id, "Admin", deployment_id="project", code="ctx.log('workspace');", request_id="origin"
    )
    assert put.status is DynamicCodeStatus.EXECUTED
    assert len(executions) == 1
    execution_id = executions[0]

    fault = {
        "target": "world", "deployment_id": "project", "execution_id": execution_id,
        "version": 1, "seq": 1, "phase": "run", "tick": 5,
        "error": {"name": "Error", "message": "restored boom", "frames": [{"line": 1}]},
        "faulted_task_stopped": True, "occurrences": 1,
    }
    old_version = {
        **fault, "version": 0, "seq": 2, "instance_id": "i-old",
        "error": {"name": "Error", "message": "old version boom", "frames": [{"line": 1}]},
    }

    async def recover(method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert method == "eval_registry"
        assert params == {"player": "Admin", "execution_id": execution_id}
        return {
            "result": {
                "ok": True,
                "instances": [{
                    "target": "world", "deployment_id": "project", "execution_id": execution_id,
                    "version": 1, "instance_id": "i2", "state": "registered",
                }],
                "errors": [{**fault, "instance_id": "i2"}, {**old_version, "instance_id": "i2"}],
            }
        }

    bridge.handler = recover
    inbox = await gateway.script_inbox(connection_id, "world-1", "Admin", "req-1", 512, conversation_id="c1")
    assert inbox is not None
    pending = gateway.scripts.pending_for(connection_id, "Admin", "c1")
    assert len(pending) == 1
    assert pending[0].payload["instance_id"] == "i2"
    assert pending[0].payload["version"] == 1
    assert pending[0].payload["message"] == "restored boom"
    assert pending[0].payload["deployment_id"] == "project"
    assert pending[0].payload["execution_id"] == execution_id


@pytest.mark.parametrize("mode", ["original", "foreign", "changed", "world", "missing", "rebound"])
async def test_scoped_lists_keep_public_status_and_drop_foreign_faults(tmp_path, mode):
    original = mode == "original"
    access = True
    from services.agent.contracts import DynamicCodeBinding
    from services.agent.tools.dynamic_js import list_js_deployments
    bridge = FakeBridge()
    gateway = _gateway(bridge, tmp_path)
    gateway.set_fault_listener(lambda *args: None, access=lambda *args: access)
    binding = DynamicCodeBinding()
    binding.bind(gateway)
    cid = uuid4()
    gateway.scripts.bind(cid, "WorldA")
    faults = []
    for target, key in [("world","project"),("schedule","pong")]:
        entry = gateway.scripts.begin(cid,"Admin","req",target,key,"execute"+key,conversation="A")
        runtime = {"target":target,"deployment_id":key,"execution_id":"execute"+key,"instance_id":"i"+key,
                   "version":1,"state":"registered"}
        assert gateway.scripts.confirm(entry,runtime)
        event = {**runtime,"seq":1,"occurrences":1,"tick":1,"phase":"interval","faulted_task_stopped":True,
                 "error":{"name":"TypeError","message":"Private diagnostic:"+key}}
        assert gateway.receive_runtime_error(cid,event)
        faults.append({**runtime, "error": "Raw private stack"})
    async def handler(method, args):
        nonlocal access
        if args.get("execution_id"):
            if mode == "changed":
                access = False  # auth/active session changed while bridge read was pending
            return {"result":{"ok":True,"instances":[]}}
        if mode == "rebound":
            gateway.scripts.bind(cid, "WorldA")
        if method == "eval_deployment_list":
            return {"result":{"ok":True, "deployments":[{"deployment_id":"project","status":"ready","version":1,
                "error":"PRIVATE_TEST_TOKEN","runtime":{"target":"world","instance_id":"iproject","state":"registered"}},
                {"deployment_id":"project","version":2,"runtime":{"target":"world","instance_id":"ireplacement","state":"running"}}]}}
        return {"result":{"ok":True,"entries":[{"owner":"player:Admin","key":"events","last_error":"Raw private stack"}],
            "schedules":[{"deployment_id":"pong","owner":"player:Admin","request_id":"executepong","turn_id":"req",
                          "instance_id":"ipong","status":"running","error":"Raw private stack"}], "instances":faults}}
    bridge.handler = handler
    if mode == "world":
        gateway.scripts.bind(cid, "WorldB")
    if mode == "missing":
        gateway.disconnect(cid)
    deps = SimpleNamespace(allows=lambda *nodes: True, tool_enabled=lambda name: True,
                           dynamic_js=binding,connection_id=cid,player_name="Admin",conversation_id="B" if mode == "foreign" else "A")
    ctx = SimpleNamespace(deps=deps)
    for read, key in [(list_js_deployments,"project"),(list_js_subscriptions,"pong")]:
        access = True
        if mode == "rebound":
            gateway.scripts.bind(cid, "WorldB")
        out = await read(ctx)
        assert out["ok"] and key in str(out)
        assert "ireplacement" not in str(out)
        assert ("Private diagnostic:"+key in str(out)) == original
        assert ("execute"+key in str(out)) == original
        assert "PRIVATE_TEST_TOKEN" not in str(out)
        assert "Raw private stack" not in str(out)
    deps.player_name = "Guest"
    assert not (await list_js_deployments(ctx))["ok"]
    assert not (await list_js_subscriptions(ctx))["ok"]

@pytest.mark.asyncio
async def test_pending_recovery_does_not_silence_other_player(tmp_path):
    bridge = FakeBridge()
    gateway = _gateway(bridge, tmp_path)
    cid = uuid4()
    gateway.scripts.bind(cid, "A")
    wake = []
    gateway.set_fault_listener(lambda c, player: wake.append((c, player)))
    entered, release = asyncio.Event(), asyncio.Event()
    async def handler(method, args):
        assert method == "eval_registry" and args == {"player":"Admin", "execution_id":"p1"}
        entered.set()
        await release.wait()
        return {"result":{"ok":True, "instances":[], "errors":[packets["Admin"]]}}
    packets = {}
    for p, i in (("Admin","1"),("Bob","2")):
        runtime = {"target":"schedule","deployment_id":"court","execution_id":"p"+i,"instance_id":"i"+i}
        pub = gateway.scripts.begin(cid,p,"turn"+i,"schedule","court","p"+i,conversation=p+"-c")
        assert gateway.scripts.confirm(pub,runtime,connection=cid)
        packets[p] = {**runtime,"seq":1,"occurrences":1,"tick":4,"phase":"interval","faulted_task_stopped":True,
                      "error":{"name":"Error","message":"offline fixture"}}
    bridge.handler = handler
    recovery = asyncio.create_task(gateway.reconcile_faults(cid,"A","Admin","Admin-c"))
    try:
        await asyncio.wait_for(entered.wait(),5)
        assert gateway.receive_runtime_error(cid,packets["Bob"])
        assert wake == [(cid,"Bob")]
    finally:
        release.set()
        await recovery
    assert wake == [(cid,"Bob"),(cid,"Admin")]
    assert gateway.receive_runtime_error(cid,packets["Bob"])
    assert len(wake) == 2 and len(bridge.calls) == 1

@pytest.mark.parametrize("case", ["stopped", "count", "loop", "listener"])
async def test_registration_requires_current_runtime(tmp_path: Path, case: str) -> None:
    bridge = FakeBridge()
    gateway = _gateway(bridge, tmp_path)
    cid = uuid4()
    previous = gateway.scripts.begin(cid, "Admin", "first", "schedule", "ball", "old")
    assert previous is not None
    runtime = {"target": "schedule", "deployment_id": "ball", "state": "running"}
    assert gateway.scripts.confirm(previous, {**runtime, "execution_id": "old", "instance_id": "a"})
    registered = case in ("loop", "listener")

    async def respond(method: str, params: dict[str, Any]) -> dict[str, Any]:
        receipt: dict[str, Any] = {"ok": True, "phase": "completed"}
        if registered:
            receipt["runtime"] = {**runtime, "execution_id": params["execution_id"],
                                  "instance_id": "b", "state": "waiting_event" if case == "listener" else "running"}
        if case == "count":
            receipt["scheduled_count"] = 1
        elif case != "listener":
            receipt["schedules"] = [{"key": "ball", "status": "scheduled" if registered else "stopped"}]
        return {"result": receipt}

    bridge.handler = respond
    result = await gateway.execute(cid, "Admin", mode="function", code="return 1;", deployment_id="ball")
    assert result.execution_phase == ("registered" if registered else "completed")
    assert result.data and isinstance(result.data["typecheck_ms"], int)
    assert previous.superseded is registered
    if registered:
        assert result.data and isinstance(result.data["runtime"], dict)
        assert result.data["runtime"]["state"] == ("waiting_event" if case == "listener" else "running")
        assert "instances" not in result.message and "list_js_subscriptions" not in result.message
    if not registered:
        assert "未替换" in result.message


@pytest.mark.parametrize("target", ["schedule", "temporary"])
async def test_explicitly_foreign_runtime_is_not_a_registration(tmp_path, target):
    bridge = FakeBridge()
    gw = _gateway(bridge,tmp_path)
    cid = uuid4()
    cid_key = "court" if target == "schedule" else ""
    existing = gw.scripts.begin(cid,"Admin","previous",target,cid_key,"prior",conversation="c")
    def runtime(execution, instance):
        return {"target":target, "deployment_id":cid_key, "execution_id":execution, "instance_id":instance, "state":"running"}
    assert gw.scripts.confirm(existing,runtime("prior","before"))
    async def handler(method, params):
        assert method == "eval_execute"
        return {"result":{"ok":True, "phase":"completed", "runtime":runtime("foreign","mismatch")}}
    bridge.handler = handler
    out = await gw.execute(cid,"Admin", mode="function", code="ctx.log('ok');", execution_id="next",
                           **({"deployment_id":cid_key} if cid_key else {}))
    assert out.status is DynamicCodeStatus.UNKNOWN and out.execution_phase == "unknown"
    assert out.side_effects == "possible" and out.message == "运行回执无法关联本次执行。" and len(bridge.calls) == 1
    assert existing.instance == "before" and not existing.superseded
    assert "foreign" not in str(out.data)


@pytest.mark.parametrize("restored", [False, True])
async def test_unseen_world_instance_requires_authoritative_confirmation(tmp_path, restored):
    bridge = FakeBridge()
    gw = _gateway(bridge,tmp_path)
    cid = uuid4()
    gw.scripts.bind(cid,"test-world")
    wake = []
    gw.set_fault_listener(lambda *key: wake.append(key), access=lambda *args: True)
    record = gw.scripts.begin(cid,"Admin","origin","world","court","e",conversation="c")
    def runtime(i, state="running"):
        return {"target":"world","deployment_id":"court","execution_id":"e","instance_id":i,
                "version":2,"state":state}
    assert gw.scripts.confirm(record,runtime("C"),connection=cid)
    packet = {**runtime("B"), "seq":1,"tick":1,"occurrences":1,"phase":"run","faulted_task_stopped":True,
              "error":{"name":"Error","message":"offline fixture"}}
    entered, release = asyncio.Event(), asyncio.Event()
    async def handler(method, params):
        assert method == "eval_registry" and params == {"player":"Admin","execution_id":"e"}
        entered.set()
        await release.wait()
        return {"result":{"ok":True,"instances":([runtime("C","stopped"),runtime("B")] if restored else [runtime("C")]),
                          "errors":[packet] if restored else []}}
    bridge.handler = handler
    assert gw.receive_runtime_error(cid,packet)
    await asyncio.wait_for(entered.wait(),5)
    assert gw.receive_runtime_error(cid,packet)
    if restored:
        for count in (1, 5, 2):
            assert gw.receive_runtime_error(cid, {**packet, "seq": 2, "occurrences": count})
    assert not wake and not record.superseded
    release.set()
    await asyncio.gather(*gw._instance_checks.values())
    active, = gw.scripts.records_for(cid,"Admin","c")
    assert active.instance == ("B" if restored else "C") and len(wake) == 2 * int(restored)
    assert len(bridge.calls) == 1
    gw.receive_runtime_error(cid,packet)
    assert not gw._instance_checks and len(wake) == 2 * int(restored)
    if restored:
        assert {k: v.payload["occurrences"] for k, v in active.errors.items()} == {1: 1, 2: 5}


@pytest.mark.parametrize("code", ["REGISTRATION_FAILED", "HANDLER_RETURNED_FALSE", "HANDLER_THROW", "HANDLER_REJECTED"])
def test_public_event_codes_are_still_visible(code):
    result = dynamic_code.public_deployments({"deployments":[{"kind":"event","error":code,"last_error":"PRIVATE_BODY"}]})
    assert result["deployments"] == [{"kind":"event","error":code}]


async def test_unstarted_instance_check_is_released_on_immediate_disconnect(tmp_path):
    bridge = FakeBridge()
    gw = _gateway(bridge,tmp_path)
    cid = uuid4()
    gw.scripts.bind(cid,"test-world")
    gw.set_fault_listener(lambda *args: None, access=lambda *args: True)
    pub = gw.scripts.begin(cid,"Admin","req","world","court","e",conversation="c")
    entry = {"target":"world","deployment_id":"court","execution_id":"e","version":1}
    assert gw.scripts.confirm(pub,{**entry,"instance_id":"A","state":"running"},connection=cid)
    assert gw.receive_runtime_error(cid,{**entry,"instance_id":"B","seq":1,"phase":"run","tick":1,
        "occurrences":1,"faulted_task_stopped":True,"error":{"name":"Error","message":"offline fixture"}})
    task, = gw._instance_checks.values()
    # Intentionally no yield between scheduling and connection closure.
    gw.disconnect(cid)
    assert not gw._instance_checks
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled() and not bridge.calls


@pytest.mark.parametrize("order", ["ordinary_first", "verification_first", "terminal", "disconnect"])
@pytest.mark.parametrize("count", [1, 2])
async def test_ordinary_reconcile_overlaps_instance_check(tmp_path, order, count):
    bridge = FakeBridge()
    gw = _gateway(bridge, tmp_path)
    cid = uuid4()
    gw.scripts.bind(cid, "test-world")
    wake = []
    gw.set_fault_listener(lambda *args: wake.append(args), access=lambda *args: True)
    pub = gw.scripts.begin(cid, "Admin", "req", "world", "court", "e", conversation="c")
    entry = {"target": "world", "deployment_id": "court", "execution_id": "e", "version": 1}
    old = {**entry, "instance_id": "A", "state": "running"}
    assert gw.scripts.confirm(pub, old, connection=cid)
    event = {
        **entry, "instance_id": "B", "seq": 1, "phase": "run", "tick": 1, "occurrences": 1,
        "faulted_task_stopped": True, "error": {"name": "Error", "message": "offline fixture"},
    }
    ordinary_started, check_started = asyncio.Event(), asyncio.Event()
    release_ordinary, release_check = asyncio.Event(), asyncio.Event()

    async def recover(method, params):
        if len(bridge.calls) == 1:
            ordinary_started.set()
            await release_ordinary.wait()
        else:
            check_started.set()
            await release_check.wait()
            if order != "terminal":
                live = {**entry, "instance_id": "B", "state": "running"}
                return {"result": {"ok": True, "instances": [live], "errors": [event]}}
        return {"result": {
            "ok": True, "instances": [{**old, "state": "stopped"}],
            "errors": [{**event, "instance_id": "A"}],
        }}

    bridge.handler = recover
    ordinary = asyncio.create_task(gw.reconcile_faults(cid, "test-world", "Admin", "c"))
    await asyncio.wait_for(ordinary_started.wait(), 5)
    assert gw.receive_runtime_error(cid, event)
    await asyncio.wait_for(check_started.wait(), 5)
    if count == 2:
        assert gw.receive_runtime_error(cid, {**event, "seq": 2})
    check, = gw._instance_checks.values()
    if order == "disconnect":
        gw.disconnect(cid)
        gw.scripts.bind(cid, "test-world")
    if order == "verification_first":
        release_check.set()
        await check
    release_ordinary.set()
    await ordinary
    release_check.set()
    await asyncio.gather(check, return_exceptions=order == "disconnect")

    assert not gw._instance_checks and not gw._checking_events
    assert len(bridge.calls) == (3 if order == "terminal" and count == 2 else 2)
    records = gw.scripts.records_for(cid, "Admin", "c")
    if order == "terminal":
        assert not records and not wake
    elif order == "disconnect":
        assert records == [pub] and not pub.superseded and not wake
    else:
        current, = records
        assert current.instance == "B" and set(current.errors) == set(range(1, count + 1))
        assert wake == [(cid, "Admin")] * count


@pytest.mark.parametrize("during", [False, True, "early", "disconnect", "late", "successor"])
async def test_unavailable_instance_check_dedupes_only_that_signal(tmp_path, during):
    bridge = FakeBridge()
    gw = _gateway(bridge,tmp_path)
    cid = uuid4()
    gw.scripts.bind(cid,"test-world")
    wake = []
    gw.set_fault_listener(lambda *args: wake.append(args), access=lambda *args: True)
    pub = gw.scripts.begin(cid,"Admin","req","world","court","e",conversation="c")
    entry = {"target":"world","deployment_id":"court","execution_id":"e","version":1}
    assert gw.scripts.confirm(pub,{**entry,"instance_id":"A","state":"running"},connection=cid)
    event = {**entry,"instance_id":"B","seq":1,"phase":"run","tick":1,"occurrences":1,
             "faulted_task_stopped":True,"error":{"name":"Error","message":"offline fixture"}}
    entered, release = asyncio.Event(), asyncio.Event()

    async def recover(method, params):
        if len(bridge.calls) == 1:
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                if during != "late":
                    raise
                return {"result":{"ok":True, "instances":[{**event, "state":"running"}], "errors":[event]}}
            if during == "early":
                return {"result": {"ok": True, "instances": [{**entry, "instance_id": "A", "state": "stopped"}]}}
            if during == "successor":
                return {"result": {"ok": True, "instances": [{**entry, "instance_id": "B", "state": "running"}]}}
            raise TimeoutError
        return {"result":{"ok":True,"instances":[{**entry,"instance_id":latest,"state":"running"}],"errors":[]}}
    bridge.handler = recover
    latest = "C" if during == "successor" else "B"
    assert gw.receive_runtime_error(cid,event)
    await asyncio.wait_for(entered.wait(), 5)
    if during:
        for count in (1, 5, 2):
            assert gw.receive_runtime_error(cid, {**event, "instance_id":latest, "seq": 2, "occurrences": count})
        assert gw.receive_runtime_error(cid, {**event, "instance_id": "foreign"})
    if during in ("disconnect", "late"):
        tasks = tuple(gw._instance_checks.values())
        gw.disconnect(cid)
        if during == "late":
            gw.scripts.bind(cid, "test-world")
        await asyncio.gather(*tasks, return_exceptions=True)
        assert not gw._instance_checks and not gw._checking_events and not wake and not pub.superseded
        return
    release.set()
    await asyncio.gather(*gw._instance_checks.values())
    if during:
        assert len(bridge.calls) == 2 and len(wake) == 2
        current, = gw.scripts.records_for(cid, "Admin", "c")
        assert current.instance == latest and current.errors[2].payload["occurrences"] == 5
        if during == "successor":
            assert set(current.errors) == {2}
        assert not gw._instance_checks and not gw._instance_slots.locked()
        return
    assert not gw.receive_runtime_error(cid,event)
    assert not wake and pub.instance == "A"
    assert gw.receive_runtime_error(cid,{**event,"seq":2})
    await asyncio.gather(*gw._instance_checks.values())
    assert len(bridge.calls) == 2 and len(wake) == 1
    assert gw.scripts.records_for(cid,"Admin","c")[0].instance == "B"


async def test_other_publication_waits_for_a_verification_slot(tmp_path):
    gw = _gateway(bridge := FakeBridge(), tmp_path)
    gw._instance_slots = asyncio.Semaphore(1)
    cid = uuid4()
    gw.scripts.bind(cid,"test-world")
    wake = []
    gw.set_fault_listener(lambda *args: wake.append(args), access=lambda *args: True)
    events = {}
    for number in (1, 2):
        key = f"e{number}"
        pub = gw.scripts.begin(cid,"Admin",f"turn{number}","world",key,key,conversation="c")
        base = {"target":"world","deployment_id":key,"execution_id":key,"version":1}
        assert gw.scripts.confirm(pub,{**base,"instance_id":"old"+key,"state":"running"},connection=cid)
        events[key] = {**base,"instance_id":"new"+key,"seq":1,"phase":"run","tick":1,"occurrences":1,
                       "faulted_task_stopped":True,"error":{"name":"Error","message":"fixture"}}
    entered, release = asyncio.Event(), asyncio.Event()
    async def recover(method,params):
        event = events[params["execution_id"]]
        if event is events["e1"]:
            entered.set()
            await release.wait()
        return {"result":{"ok":True,"instances":[{**event,"state":"running"}],"errors":[event]}}
    bridge.handler = recover
    assert gw.receive_runtime_error(cid,events["e1"])
    await asyncio.wait_for(entered.wait(),5)
    assert gw.receive_runtime_error(cid,events["e2"])
    assert gw.receive_runtime_error(cid,events["e2"])
    assert len(bridge.calls) == 1
    release.set()
    await asyncio.gather(*gw._instance_checks.values())
    assert len(wake) == 2 and len(bridge.calls) == 2
    assert not gw._instance_checks


@pytest.mark.parametrize("node", ["mcai.script", "mcai.command", "mcai.script.deploy"])
async def test_preflight_rechecks_live_policy_before_registration(tmp_path, monkeypatch, node):
    from services.permissions import PermissionService

    settings = _settings(tmp_path)
    permissions = PermissionService(settings)
    world, cid = str(uuid4()), uuid4()
    await permissions.update("Admin", "Alex", "role", role="developer", guard=lambda: True)
    await permissions.update("Admin", "Alex", "set", node="mcai.script.deploy", value=True, guard=lambda: True)
    bridge = FakeBridge()
    gateway = V2DynamicCodeGateway(bridge, settings, permissions=permissions, world_id_nowait=lambda _: world)
    started, resume = asyncio.Event(), asyncio.Event()

    async def check(*args, **kwargs):
        started.set()
        await resume.wait()
        return {"typecheck_status": "passed"}

    monkeypatch.setattr(dynamic_code, "check_js", check)
    if node == "mcai.script.deploy":
        request = gateway.put_deployment(cid, "Alex", deployment_id="same", code="return;",
                                         signal="world.afterEvents.itemUse")
    else:
        request = gateway.execute(cid, "Alex", code="return 1", mode="function", turn_id="turn")
    task = asyncio.create_task(request)
    await asyncio.wait_for(started.wait(), 2)
    await permissions.update("Admin", "Alex", "set", world_id=world, node=node, value=False, guard=lambda: True)
    resume.set()
    result = await task
    if node == "mcai.command":
        assert result.status is DynamicCodeStatus.EXECUTED
        assert bridge.calls[0][2]["grants"] == ["world_write"]
    else:
        assert result.reason == "FORBIDDEN" and not gateway.scripts.owned(cid, "Alex")
        await gateway.cleanup("Alex", "turn")
        assert not bridge.calls


@pytest.mark.parametrize("timeout", [False, True])
async def test_revocation_after_dispatch_preserves_receipt_and_cleanup(tmp_path, timeout):
    from services.agent.contracts import DynamicCodeBinding
    from services.permissions import PermissionService

    settings = _settings(tmp_path)
    permissions = PermissionService(settings)
    await permissions.update("Admin", "Alex", "role", role="developer", guard=lambda: True)
    bridge = FakeBridge()
    gateway = V2DynamicCodeGateway(bridge, settings, permissions=permissions)
    binding = DynamicCodeBinding()
    binding.bind(gateway)
    started, resume = asyncio.Event(), asyncio.Event()

    async def handler(method, params):
        if method == "eval_execute":
            started.set()
            await resume.wait()
            if timeout:
                raise RequestTimeoutError("wire")
        return {"result": {"ok": True}}

    bridge.handler = handler
    cid = uuid4()
    inbox = await gateway.script_inbox(cid, "world", "Alex", "turn", 512, conversation_id="chat")
    assert inbox and inbox.still_owned()
    code = WorkspaceCode("return 1", SourceMap(()), {"typecheck_status": "passed"})
    assert code._admit(gateway._rules) is None
    request = asyncio.create_task(binding.execute(
        cid, "Alex", code=code, mode="function", turn_id="turn", command_allowed=False,
    ))
    await asyncio.wait_for(started.wait(), 2)
    await permissions.update("Admin", "Alex", "reset", guard=lambda: True)
    resume.set()
    outcome = await request
    assert outcome.status is (DynamicCodeStatus.UNKNOWN if timeout else DynamicCodeStatus.EXECUTED)
    assert not inbox.still_owned()
    assert await gateway.script_inbox(cid, "world", "Alex", "next", 512, conversation_id="chat") is None
    assert (await gateway.list_deployments(cid, "Alex")).reason == "FORBIDDEN"
    await gateway.cleanup("Alex", "turn")
    assert bridge.calls[0][2]["grants"] == ["world_write"]
    assert [m for _, m, _ in bridge.calls] == ["eval_execute", *(["eval_cancel"] if timeout else []), "eval_cleanup"]


@pytest.mark.parametrize("disabled", ["run_workspace", "put_js_deployment", None])
async def test_workspace_deployment_requires_both_switches_and_known_world(tmp_path, disabled):
    bridge = FakeBridge()
    settings = _settings(tmp_path)
    settings.agent.disabled_tools = [disabled] if disabled else []
    gateway = V2DynamicCodeGateway(bridge, settings, world_id_nowait=lambda _: "world" if disabled else None)
    outcome = await gateway.put_workspace_deployment(uuid4(), "Admin", deployment_id="game", code="return;")
    assert outcome.reason == ("DISABLED" if disabled else "WORLD_NOT_READY")
    assert not bridge.calls


@pytest.mark.parametrize("method", ["list_deployments", "list_subscriptions"])
async def test_list_failure_does_not_expose_raw_runtime_diagnostics(tmp_path, method):
    bridge = FakeBridge()
    bridge.handler = AsyncMock(return_value={"result": {
        "ok": False, "reason": "INVALID_PARAMS", "logs": ["private"], "frames": ["private"],
        "message": "private", "instances": [{"execution_id": "private"}],
    }})
    gateway = _gateway(bridge, tmp_path)
    result = await getattr(gateway, method)(uuid4(), "Admin")
    assert result.reason == "INVALID_PARAMS" and result.data == {"remote_receipt": True}
    assert "private" not in str(result.as_tool_result())
