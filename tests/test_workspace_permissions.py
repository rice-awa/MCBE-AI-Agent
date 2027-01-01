"""在真实文件提交、快照与编译边界撤权。"""

import asyncio
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_workspace_execution import _context
from test_workspace_execution import binary as binary

from services.agent import workspace as workspace_module
from services.agent.contracts import DynamicCodeOutcome, DynamicCodeStatus
from services.agent.export import service
from services.agent.progress import ProgressStore
from services.agent.progress.guard import ProgressGuard
from services.agent.tools.export import export_workspace
from services.agent.tools.run_workspace import run_workspace
from services.agent.tools.workspace import workspace_status
from services.agent.workspace import WorkspacePermissionDenied

WORKSPACE = "mcai.workspace"
SCRIPT = "mcai.script"
DEPLOY = "mcai.script.deploy"
EXPORT = "mcai.workspace.export"


@pytest.fixture
def project(tmp_path, binary):
    ctx = _context(tmp_path / "project", str(binary))
    deps = ctx.deps
    deps.nodes = {WORKSPACE, SCRIPT, DEPLOY, EXPORT}
    deps.allows = lambda *nodes: deps.nodes.issuperset(nodes)
    deps.workspace_draft = deps.workspace_runtime.new_draft(allows=deps.allows)
    return ctx


async def _invoke(name, args, ctx, tool):
    return await run_workspace(ctx, **args)


@pytest.mark.parametrize(("args", "missing"), [
    ({}, WORKSPACE), ({}, SCRIPT), ({"deployment_id": "mine"}, SCRIPT),
    ({"deployment_id": "world", "lifecycle": "persistent"}, DEPLOY),
    ({"deployment_id": "world", "lifecycle": "persistent"}, SCRIPT),
    ({"deployment_id": "world", "lifecycle": "persistent"}, WORKSPACE),
])
async def test_precompile_denial_retains_draft(project, tmp_path, args, missing):
    deps = project.deps
    draft = deps.workspace_draft
    await draft.write_bytes("new.ts", b"pending")
    deps.progress = await ProgressStore(tmp_path / "progress.db").bind(
        world_id="world", player_name="Alice", conversation_id="c", prompt="运行",
        capabilities=lambda: frozenset(deps.nodes),
    )
    guard = ProgressGuard(wrapped=SimpleNamespace(call_tool=_invoke))
    deps.nodes.remove(missing)
    result = await guard.call_tool("run_workspace", args, project, None)
    assert result["reason"] == "FORBIDDEN" and missing in result["message"]
    assert result["compile_status"] == "not_started" and not result["source_published"]
    deps.nodes.add(missing)
    with pytest.raises(WorkspacePermissionDenied):
        await draft.publish()
    assert (draft.directory / "new.ts").read_bytes() == b"pending"
    assert not (draft.root / "new.ts").exists()
    deps.dynamic_js.execute.assert_not_awaited()


async def test_only_workspace_can_check_without_listing_or_publishing(project):
    deps = project.deps
    deps.nodes = {WORKSPACE}
    deps.workspace_list_allowed = True
    deps.workspace_persist_allowed = False
    draft = deps.workspace_draft
    await draft.write_bytes("demo.ts", b"console.log(1)")
    status = await workspace_status(project, entry="demo.ts")
    assert status["list_status"] == "disabled" and "deployments" not in status
    checked = await run_workspace(
        project, check_only=True, entry="demo.ts", lifecycle="persistent", deployment_id="demo",
    )
    assert checked["status"] == "checked" and not checked["source_published"]
    assert draft.pending and not (draft.root / "demo.ts").exists()
    deps.dynamic_js.execute.assert_not_awaited()


@pytest.mark.parametrize("op", ["read", "write", "publish", "run", "export"])
async def test_revoked_while_waiting_for_files(project, make_exporter, monkeypatch, op):
    deps = project.deps
    runtime, draft = deps.workspace_runtime, deps.workspace_draft
    await draft.write_bytes("demo.ts", b"console.log(1)")
    deps.export_service = make_exporter(root=runtime.root, snapshot=runtime.snapshot)
    entered = threading.Event()
    reserve = runtime.files.reserve

    @contextmanager
    def waiting(*paths):
        entered.set()
        with reserve(*paths):
            yield

    monkeypatch.setattr(runtime.files, "reserve", waiting)
    with reserve(Path(".")):
        if op == "read":
            action = draft.read_bytes("demo.ts")
        elif op == "write":
            action = draft.write_bytes("demo.ts", b"wrong")
        elif op == "publish":
            action = draft.publish()
        elif op == "run":
            action = run_workspace(project, entry="demo.ts")
        else:
            action = export_workspace(project, entry="demo.ts")
        task = asyncio.create_task(action)
        assert await asyncio.to_thread(entered.wait, 5)
        deps.nodes.remove({"run": SCRIPT, "export": EXPORT}.get(op, WORKSPACE))
    if op in {"run", "export"}:
        result = await task
        assert result["reason"] == "FORBIDDEN" and not result["source_published"]
    else:
        with pytest.raises(WorkspacePermissionDenied):
            await task
    assert (draft.directory / "demo.ts").read_bytes() == b"console.log(1)"
    assert not (draft.root / "demo.ts").exists()
    deps.dynamic_js.execute.assert_not_awaited()


@pytest.mark.parametrize("progress", [True, False])
async def test_revoke_during_compile_with_and_without_cached_artifact(
    project, tmp_path, monkeypatch, progress,
):
    deps = project.deps
    if progress:
        deps.progress = await ProgressStore(tmp_path / "progress.db").bind(
            world_id="world", player_name="Alice", conversation_id="c", prompt="运行",
            capabilities=lambda: frozenset(deps.nodes),
        )
    draft = deps.workspace_draft
    await draft.write_bytes("demo.ts", b"console.log(1)")
    entered, release = asyncio.Event(), asyncio.Event()
    original = workspace_module.check_workspace

    async def pause(*args, **kwargs):
        entered.set()
        await release.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(workspace_module, "check_workspace", pause)
    guard = ProgressGuard(wrapped=SimpleNamespace(call_tool=_invoke))
    task = asyncio.create_task(guard.call_tool("run_workspace", {"entry": "demo.ts"}, project, None))
    await asyncio.wait_for(entered.wait(), 5)
    deps.nodes.remove(SCRIPT)
    release.set()
    result = await task
    assert result["reason"] == "FORBIDDEN" and result["source_published"]
    assert result["compile_status"] == "succeeded" and result["run_status"] == "not_started"
    assert (draft.root / "demo.ts").exists() and not draft.pending
    deps.dynamic_js.execute.assert_not_awaited()


@pytest.mark.parametrize("mode", ["runtime", "dev"])
@pytest.mark.parametrize("missing", [WORKSPACE, EXPORT])
async def test_export_rechecks_just_before_rename(project, make_exporter, monkeypatch, mode, missing):
    deps = project.deps
    runtime, draft = deps.workspace_runtime, deps.workspace_draft
    exporter = make_exporter(root=runtime.root, snapshot=runtime.snapshot)
    await draft.write_bytes("demo.ts", b"console.log(1)")
    original = service._directory_stats
    staging, release = threading.Event(), threading.Event()

    def pause(path):
        staging.set()
        assert release.wait(5)
        return original(path)

    monkeypatch.setattr(service, "_directory_stats", pause)
    task = asyncio.create_task(exporter.export(
        connection_id=uuid4(), player_name="Alice", entry="demo.ts", mode=mode,
        draft=draft, allows=deps.allows,
    ))
    assert await asyncio.to_thread(staging.wait, 10)
    deps.nodes.remove(missing)
    release.set()
    outcome = await task
    assert outcome.reason == "FORBIDDEN" and outcome.source_published
    assert not outcome.export_dir and not list(exporter.output_root.iterdir())
    assert (draft.root / "demo.ts").exists()


async def test_revoke_after_dispatch_keeps_unknown_receipt(project):
    deps = project.deps
    await deps.workspace_draft.write_bytes("demo.ts", b"console.log(1)")

    async def dispatch(*args, **kwargs):
        deps.nodes.clear()
        return DynamicCodeOutcome(DynamicCodeStatus.UNKNOWN, reason="TIMEOUT", side_effects="possible")

    deps.dynamic_js.execute.side_effect = dispatch
    result = await run_workspace(project, entry="demo.ts")
    assert result["run_status"] == "unknown" and result["source_published"], result
    deps.dynamic_js.execute.assert_awaited_once()
    assert deps.dynamic_js.execute.await_args.kwargs["command_allowed"] is False
