"""导出工具：注册/强制禁用、管理员门禁、审计与工具结果形状。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from structlog.testing import capture_logs

from config.settings import AgentConfig
from services.agent.contracts import DynamicCodeBinding
from services.agent.export.service import WorkspaceExporter
from services.agent.tools import AgentDeps, ToolManager, export_workspace
from services.agent.wiki import UnavailableWikiGateway
from services.agent.workspace_lock import WorkspaceLock

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "config" / "templates" / "addon"


def _agent_config(*, export_enabled: bool, workspace_enabled: bool = True, **extra):
    values: dict[str, object] = {
        "workspace": {
            "enabled": workspace_enabled,
            "export": {
                "enabled": export_enabled,
                "template_dir": str(TEMPLATES),
            },
        }
    }
    values.update(extra)
    return AgentConfig.model_validate(values)


def _deps(
    exporter: WorkspaceExporter | None,
    *,
    admin: bool,
    lease_token: str | None = None,
    request_id: str = "",
) -> SimpleNamespace:
    deps = AgentDeps(
        connection_id=uuid4(),
        player_name="Alice" if admin else "Bob",
        snapshots=DynamicCodeBinding(),
        world=SimpleNamespace(),
        wiki=UnavailableWikiGateway(),
        is_admin=admin,
        request_id=request_id,
        export_service=exporter,
        workspace_lease_token=lease_token,
    )
    return SimpleNamespace(deps=deps)


def test_disabled_export_is_not_registered_by_default() -> None:
    manager = ToolManager.from_settings(AgentConfig())

    assert "export_workspace" not in [spec.name for spec in manager.enabled]
    assert "export_workspace" in manager.disabled_names()


def test_disabled_export_forces_the_tool_off_even_when_listed() -> None:
    with capture_logs() as logs:
        manager = ToolManager.from_settings(
            _agent_config(
                export_enabled=False,
                enabled_tools=["export_workspace"],
            )
        )

    assert manager.functions() == []
    assert "export_workspace" in manager.disabled_names()
    assert any(
        entry.get("event") == "export_tools_forced_disabled"
        for entry in logs
    )


def test_enabled_export_registers_the_tool_in_registry_order() -> None:
    manager = ToolManager.from_settings(
        _agent_config(
            export_enabled=True,
            enabled_tools=["wiki_search", "export_workspace"],
        )
    )

    assert [spec.name for spec in manager.enabled] == [
        "wiki_search",
        "export_workspace",
    ]


@pytest.mark.asyncio
async def test_tool_reports_disabled_without_a_service() -> None:
    result = await export_workspace(_deps(None, admin=True))

    assert result["ok"] is False
    assert result["status"] == "disabled"
    assert result["reason"] == "DISABLED"


@pytest.mark.asyncio
async def test_non_admin_is_rejected_before_the_service(
    make_exporter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exporter = make_exporter()
    calls: list[object] = []

    async def _record(**kwargs: object):
        calls.append(kwargs)
        raise AssertionError("非管理员不应调用导出 service")

    monkeypatch.setattr(exporter, "export", _record)

    result = await export_workspace(_deps(exporter, admin=False))

    assert result["ok"] is False
    assert result["status"] == "rejected"
    assert result["reason"] == "NOT_ADMIN"
    assert result["export_dir"] == ""
    assert calls == []
    assert not exporter.output_root.exists()
    assert not (tmp_path / "export_audit.jsonl").exists()


@pytest.mark.asyncio
async def test_service_audits_non_admin_direct_calls(
    make_exporter, tmp_path: Path
) -> None:
    exporter = make_exporter()

    outcome = await exporter.export(
        connection_id=uuid4(),
        player_name="Bob",
        is_admin=False,
        mode="runtime",
    )

    assert outcome.reason == "NOT_ADMIN"
    [line] = (
        (tmp_path / "export_audit.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    )
    audit = json.loads(line)
    assert audit["kind"] == "export"
    assert audit["ok"] is False
    assert audit["reason"] == "NOT_ADMIN"
    assert audit["player"] == "Bob"
    assert "sendMessage" not in line
    assert "import" not in line


@pytest.mark.asyncio
async def test_invalid_mode_is_rejected_before_the_service(
    make_exporter,
) -> None:
    exporter = make_exporter()

    result = await export_workspace(_deps(exporter, admin=True), mode="ops")

    assert result["status"] == "rejected"
    assert result["reason"] == "INVALID_PARAMS"
    assert not exporter.output_root.exists()


@pytest.mark.asyncio
async def test_admin_export_returns_structured_tool_result(
    make_exporter, tmp_path: Path
) -> None:
    exporter = make_exporter()
    exporter.ensure_output_root()

    result = await export_workspace(_deps(exporter, admin=True))

    assert result["ok"] is True
    assert result["status"] == "exported"
    assert result["mode"] == "runtime"
    assert result["reason"] == ""
    assert result["file_count"] == 6
    assert Path(str(result["mcaddon_path"])).is_file()
    assert result["bytes"] > 0
    assert result["compile_hash"]
    assert result["warnings"] == []
    assert Path(str(result["export_dir"])).is_dir()
    assert "diagnostics" not in result

    audit = json.loads(
        (tmp_path / "export_audit.jsonl").read_text(encoding="utf-8")
    )
    assert audit["ok"] is True
    assert audit["compile_hash"] == result["compile_hash"]


@pytest.mark.asyncio
async def test_tool_passes_name_and_description_to_manifest(
    make_exporter,
) -> None:
    exporter = make_exporter()
    exporter.ensure_output_root()

    result = await export_workspace(
        _deps(exporter, admin=True),
        name="Clock Tower Controller",
        description="Adds a command-driven clock tower.",
    )

    assert result["ok"] is True
    manifest = json.loads(
        (
            Path(str(result["export_dir"]))
            / "payload"
            / "behavior_packs"
            / json.loads(
                (
                    Path(str(result["export_dir"])) / "export_meta.json"
                ).read_text(encoding="utf-8")
            )["pack_name"]
            / "manifest.json"
        ).read_text(encoding="utf-8")
    )
    assert manifest["header"]["name"] == "Clock Tower Controller"
    assert (
        manifest["header"]["description"]
        == "Adds a command-driven clock tower."
    )


@pytest.mark.asyncio
async def test_tool_forwards_workspace_lease_token(make_exporter) -> None:
    lock = WorkspaceLock(300)
    request_id = "response-for-export"
    lease = await lock.acquire("Alice", request_id=request_id)
    assert lease.state.lease_token is not None
    exporter = make_exporter(lock=lock)
    exporter.ensure_output_root()

    result = await export_workspace(
        _deps(
            exporter,
            admin=True,
            lease_token=lease.state.lease_token,
            request_id=request_id,
        )
    )

    assert result["ok"] is True
    assert await lock.held_by("Alice", lease.state.lease_token, request_id)
    assert (await lock.status()).request_id == request_id
