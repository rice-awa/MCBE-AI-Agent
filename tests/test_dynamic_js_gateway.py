"""动态 JS 网关：门禁、协议调用、异常映射与审计。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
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
        self.handler = None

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
            "agent": {"dynamic_js": dynamic},
        }
    )


def _gateway(
    bridge: FakeBridge, tmp_path: Path, **overrides: object
) -> V2DynamicCodeGateway:
    return V2DynamicCodeGateway(bridge, _settings(tmp_path, **overrides))


def _audit(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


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
async def test_guard_rejection_never_reaches_the_bridge(tmp_path: Path) -> None:
    bridge = FakeBridge()
    audit_path = tmp_path / "dynamic_js_audit.jsonl"
    gateway = _gateway(bridge, tmp_path)

    outcome = await gateway.execute(
        uuid4(), "Admin", code="while (true) {}", mode="function"
    )

    assert outcome.status is DynamicCodeStatus.REJECTED
    assert outcome.reason == "GUARD_REJECTED"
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
    assert outcome.data == {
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
    gateway = _gateway(bridge, tmp_path)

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
    gateway = _gateway(bridge, tmp_path)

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


@pytest.mark.asyncio
async def test_unsubscribe_requires_ownership(tmp_path: Path) -> None:
    bridge = FakeBridge()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "eval_registry":
            return {
                "result": {
                    "ok": True,
                    "entries": [
                        {"key": "demo", "signal": "s", "owner": "player:Other", "hits": 1}
                    ],
                }
            }
        return {"result": {"ok": True, "key": "demo", "removed": True}}

    bridge.handler = handler
    audit_path = tmp_path / "dynamic_js_audit.jsonl"
    gateway = _gateway(bridge, tmp_path)

    outcome = await gateway.unsubscribe(uuid4(), "Admin", key="demo")

    assert outcome.status is DynamicCodeStatus.REJECTED
    assert outcome.reason == "NOT_FOUND"
    assert [call[1] for call in bridge.calls] == ["eval_registry"]
    [line] = _audit(audit_path)
    assert line["kind"] == "unsubscribe"
    assert line["reason"] == "NOT_FOUND"


@pytest.mark.asyncio
async def test_unsubscribe_removes_an_owned_entry(tmp_path: Path) -> None:
    bridge = FakeBridge()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "eval_registry":
            return {
                "result": {
                    "ok": True,
                    "entries": [
                        {"key": "demo", "signal": "s", "owner": "player:Admin", "hits": 1}
                    ],
                }
            }
        return {"result": {"ok": True, "key": "demo", "removed": True}}

    bridge.handler = handler
    gateway = _gateway(bridge, tmp_path)

    outcome = await gateway.unsubscribe(uuid4(), "Admin", key="demo")

    assert outcome.status is DynamicCodeStatus.EXECUTED
    assert outcome.data == {"key": "demo", "removed": True}
    assert [call[1] for call in bridge.calls] == [
        "eval_registry",
        "eval_unsubscribe",
    ]
    assert bridge.calls[1][2] == {"key": "demo", "owner": "player:Admin"}


@pytest.mark.asyncio
async def test_another_admin_cannot_unsubscribe_someone_elses_key(
    tmp_path: Path,
) -> None:
    bridge = FakeBridge()
    audit_path = tmp_path / "dynamic_js_audit.jsonl"

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "eval_registry":
            return {
                "result": {
                    "ok": True,
                    "entries": [
                        {
                            "key": "demo",
                            "signal": "s",
                            "owner": "player:Admin",
                            "hits": 1,
                        }
                    ],
                }
            }
        return {"result": {"ok": True, "key": "demo", "removed": True}}

    bridge.handler = handler
    settings = Settings.model_validate(
        {
            "auth": {"admins": ["Admin", "Bob"]},
            "agent": {
                "dynamic_js": {
                    "enabled": True,
                    "guards_file": str(GUARDS_FILE),
                    "audit_file": str(audit_path),
                }
            },
        }
    )
    gateway = V2DynamicCodeGateway(bridge, settings)

    outcome = await gateway.unsubscribe(uuid4(), "Bob", key="demo")

    assert outcome.status is DynamicCodeStatus.REJECTED
    assert outcome.reason == "NOT_FOUND"
    assert [call[1] for call in bridge.calls] == ["eval_registry"]
    [line] = _audit(audit_path)
    assert line["kind"] == "unsubscribe"
    assert line["reason"] == "NOT_FOUND"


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
    # A miss is not treated as a hit: the timeout watcher may still retry it.
    assert execution_id not in gateway._cancelled_executions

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
    assert "不要原样重放写操作" in outcome.message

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

    execution_id = bridge.calls[0][2]["request_id"]
    assert (execution_id in gateway._cancelled_executions) is acknowledged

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
        agent_app=SimpleNamespace(),
        settings=settings,
        jwt_handler=FakeJWT(),  # type: ignore[arg-type]
        flow=build_gateway_settings(settings).flow,
        world=world,
    )


def _command_settings() -> Settings:
    return Settings.model_validate({"auth": {"admins": ["Admin"]}})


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
        agent_app=SimpleNamespace(),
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
    gateway = _gateway(bridge, tmp_path)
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
    assert "put_js_deployment" in outcome.message
    assert bridge.calls[1] == (
        connection_id,
        "eval_cleanup",
        {"owner": "player:Admin", "request_id": "turn-123"},
    )
    assert cleaned.data == {"removed": 0}
    assert repeated.data == {"removed": 0}
    assert len(bridge.calls) == 2


@pytest.mark.asyncio
async def test_workspace_deployment_uses_world_kind_payload_and_reports_persistence(
    tmp_path: Path,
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
                    "listeners": 1, "active_tasks": 2, "completed": 0,
                    "last_success_tick": None,
                },
            }
        }

    bridge.handler = handler
    gateway = _gateway(bridge, tmp_path)

    outcome = await gateway.put_workspace_deployment(
        connection_id,
        "Admin",
        deployment_id="project",
        code="ctx.log('workspace');",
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
    }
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
    assert outcome.execution_phase == "persisted"
    assert outcome.side_effects == "deployment_state"
    assert "重载" in outcome.message and "尚未验证" in outcome.message

    # Event deployments keep their existing payload shape without a kind field.
    bridge.calls.clear()
    bridge.handler = lambda method, params: asyncio.sleep(0, result={
        "result": {"ok": True, "deployment_id": params["deployment_id"], "version": 1, "status": "ready"}
    })
    event = await gateway.put_deployment(
        connection_id, "Admin", deployment_id="event", signal="world.afterEvents.itemUse",
        code="ctx.log(__ev)",
    )
    assert event.status is DynamicCodeStatus.EXECUTED
    assert set(bridge.calls[0][2]) == {"deployment_id", "signal", "code", "player", "execution_id"}
    assert "kind" not in bridge.calls[0][2]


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
    gateway = _gateway(bridge, tmp_path)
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
    assert row["listeners"] == 2 and row["active_tasks"] == 1
    assert row["last_success_tick"] == 77
    assert row["runtime"] == {
        "target": "world", "instance_id": "i1", "state": "running",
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
    executions: list[str] = []

    async def deploy(method: str, params: dict[str, Any]) -> dict[str, Any]:
        executions.append(params["execution_id"])
        return {
            "result": {
                "ok": True,
                "kind": "workspace",
                "deployment_id": "project",
                "version": 1,
                "status": "ready",
                "runtime": {
                    "target": "world", "deployment_id": "project", "version": 1,
                    "execution_id": params["execution_id"], "instance_id": "i1",
                    "state": "registered", "listeners": 1, "active_tasks": 0,
                },
            }
        }

    bridge.handler = deploy
    put = await gateway.put_workspace_deployment(
        connection_id, "Admin", deployment_id="project", code="ctx.log('workspace');"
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
    inbox = await gateway.script_inbox(connection_id, "world-1", "Admin", "req-1", 512)
    assert inbox is not None
    pending = gateway.scripts.pending_for(connection_id, "Admin", "")
    assert len(pending) == 1
    assert pending[0].payload["instance_id"] == "i2"
    assert pending[0].payload["version"] == 1
    assert pending[0].payload["message"] == "restored boom"
    assert pending[0].payload["deployment_id"] == "project"
    assert pending[0].payload["execution_id"] == execution_id
