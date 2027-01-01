"""真实工作区产物与 Addon 准入的离线联测。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from config.settings import Settings
from services.agent.contracts import DynamicCodeOutcome, DynamicCodeStatus
from services.agent.dynamic_js.public import model_result
from services.agent.progress import ProgressStore
from services.agent.progress.guard import ProgressGuard
from services.agent.tools.run_workspace import run_workspace
from services.agent.tools.workspace import workspace_status
from services.agent.workspace import build_workspace
from services.agent.workspace_compiler import VERSION

ADDON = Path(__file__).resolve().parents[1] / "MCBE-AI-Agent-addon"


@pytest.fixture
def binary() -> Path:
    path = ADDON / "node_modules" / ".pnpm" / f"esbuild@{VERSION}" / "node_modules"
    for candidate in (path / "@esbuild").glob("*/**/esbuild*"):
        if candidate.is_file() and candidate.name in {"esbuild", "esbuild.exe"}:
            return candidate.resolve()
    pytest.skip("需要 Addon 的本地 esbuild 依赖")


def _context(root: Path, compiler: str = "esbuild") -> Any:
    runtime = build_workspace(Settings.model_validate({
        "agent": {
            "workspace": {
                "enabled": True,
                "root_dir": str(root),
                "export": {"entry": "nested/src/main.ts", "esbuild_path": compiler},
            },
        },
    }))
    assert runtime is not None
    runtime.ensure_root()
    return SimpleNamespace(tool_call_id="test", deps=SimpleNamespace(
        tool_timings={}, workspace_runtime=runtime, is_admin=True,
        workspace_draft=None,
        connection_id=uuid4(), player_name="Alice", request_id="turn-a",
        dynamic_js=SimpleNamespace(execute=AsyncMock()), progress=None, notify_execution=None,
    ))


@pytest.mark.asyncio
async def test_compiler_offline_and_explicit_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("PATH", "")
    root = tmp_path / "ws"
    ctx = _context(root)
    result = await workspace_status(ctx)
    assert not result["compiler_available"]
    assert "npm" in str(result["compiler_error"])
    assert result["entry"] == "nested/src/main.ts"
    source = root / "nested/src/main.ts"
    source.write_text("original", encoding="utf-8")
    ctx = _context(root, str(tmp_path / "missing"))
    result = await workspace_status(ctx)
    assert "指定" in str(result["compiler_error"])
    assert source.read_text(encoding="utf-8") == "original"
    assert (await run_workspace(ctx))["reason"] == "ESBUILD_MISSING"
    ctx.deps.dynamic_js.execute.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("offline", [False, True])
async def test_real_snapshot_through_both_guards(
    tmp_path: Path, binary: Path, monkeypatch: pytest.MonkeyPatch, offline: bool,
) -> None:
    if offline:
        monkeypatch.setattr("services.agent.script_preflight._NODE", tmp_path / "missing")
    node = shutil.which("node")
    if not node:
        pytest.skip("需要 Node 运行 Addon guards")
    root = tmp_path / "ws"
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("PATH", "")

    def install(folder: Path) -> Path:
        assert not folder.is_relative_to(root)
        target = folder / binary.name
        shutil.copy2(binary, target)
        return target

    with monkeypatch.context() as patch:
        patch.setattr("services.agent.workspace_compiler._install", install)
        assert (await workspace_status(_context(root)))["compiler_version"] == VERSION
    ctx = _context(root)
    assert (await workspace_status(ctx))["compiler_available"]
    src = root / "nested/src"
    (src / "main.ts").write_text(
        'import { send } from "./lib"; import { ctx } from "@minecraft/agent";'
        'ctx.after(2, () => send("球"));', encoding="utf-8",
    )
    (src / "lib.ts").write_text(
        'import { world as game, } from "@minecraft/server";'
        'export function send(text: string) { for(let i=0;i<1;i+=1){ game.sendMessage(text); } }', encoding="utf-8",
    )
    execute = ctx.deps.dynamic_js.execute
    checked = await run_workspace(ctx, check_only=True)
    assert checked["status"] == "checked", checked
    if offline:
        assert model_result("run_workspace", checked)["typecheck_status"] == "unavailable"
    execute.assert_not_awaited()
    execute.return_value = DynamicCodeOutcome(
        DynamicCodeStatus.UNKNOWN, execution_phase="unknown", side_effects="unknown",
    )
    result = await run_workspace(ctx, deployment_id="match")
    assert result["run_status"] == "unknown"
    assert not result["ok"] and not result["effect_verified"]
    args = execute.await_args.kwargs
    assert args["turn_id"] == "turn-a" and args["deployment_id"] == "match"
    code = args["code"]
    assert "for (let" in code
    assert checked["code_bytes"] == len(code.encode("utf-8"))
    module = ADDON / "scripts/bridge/capabilities/eval"
    for name in ("guards", "runtime"):
        subprocess.run(
            [str(binary), str(module / f"{name}.ts"), "--bundle", "--format=cjs", "--external:@minecraft/server",
             "--external:@minecraft/server-gametest", f"--outfile={tmp_path / name}.cjs"], check=True, cwd=tmp_path,
        )
    # Engine module tarballs intentionally ship declarations only. Keep them external
    # like the live Addon imports, then provide empty host-side stubs to load the bundle.
    for module in ("server", "server-gametest"):
        package = tmp_path / "node_modules" / "@minecraft" / module
        package.mkdir(parents=True)
        (package / "index.js").write_text("module.exports = {};\n", encoding="utf-8")
    subprocess.run(
        [node, "-e", """
        const code = require('fs').readFileSync(0, 'utf8');
        const check = require('./guards.cjs').checkCode(code);
        if (!check.ok) throw Error(check.message);
        const messages = [];
        const mc = {world: {sendMessage: text => messages.push(text)}};
        const run = require('./runtime.cjs').compileRunner(mc, code, 'function');
        run({after: (ticks, f) => f()}, mc, {}).then(() => {
            require('assert').deepStrictEqual(messages, ['球']);
        });
        """],
        check=True, input=code.encode("utf-8"), cwd=tmp_path,
    )


@pytest.mark.asyncio
async def test_default_accepts_bundle_over_16_kib(tmp_path: Path, binary: Path) -> None:
    root = tmp_path / "ws"
    ctx = _context(root, str(binary))
    (root / "nested/src/main.ts").write_text("console.log('" + "x" * 20000 + "');", encoding="utf-8")
    checked = await run_workspace(ctx, check_only=True)
    assert checked["status"] == "checked"
    assert 16384 < checked["code_bytes"] <= 32768


@pytest.mark.asyncio
@pytest.mark.parametrize(("source", "reason"), [
    ("globalThis.value = 1;", "GUARD_REJECTED"),
    ("for(let i=0;i<257;i++){console.log(i)}", "GUARD_REJECTED"),
    ("const broken: = ;", "COMPILE_FAILED"),
    ("console.log('" + "x" * 32768 + "');", "SIZE_EXCEEDED"),
])
async def test_rejected_snapshot_never_sent(
    tmp_path: Path, binary: Path, source: str, reason: str,
) -> None:
    root = tmp_path / "ws"
    ctx = _context(root, str(binary))
    src = root / "nested/src"
    (src / "main.ts").write_text('import "./lib";', encoding="utf-8")
    (src / "lib.ts").write_text(source, encoding="utf-8")
    result = await run_workspace(ctx)
    assert result["reason"] == reason
    if reason == "SIZE_EXCEEDED":
        view = model_result("run_workspace", result)
        assert "执行上限" in str(view["diagnostics"]) and "空间不足" not in str(view)
    else:
        assert "nested/src/lib.ts" in str(result["diagnostics"])
    if reason == "GUARD_REJECTED":
        diagnostic = cast(list[dict[str, object]], result["diagnostics"])[0]
        assert (diagnostic["line"], diagnostic["column"]) == (1, 1)
        assert result["compile_ms"] is not None
    assert result["run_status"] == "not_started"
    ctx.deps.dynamic_js.execute.assert_not_awaited()


@pytest.mark.parametrize("schedule", ['every("dance", 2', 'after(2'])
async def test_workspace_bundle_does_not_get_inline_callback_budget(
    tmp_path: Path, binary: Path, schedule: str,
) -> None:
    root = tmp_path / "ws"
    ctx = _context(root, str(binary))
    (root / "nested/src/main.ts").write_text(
        'import { ctx } from "@minecraft/agent";\n'
        f'ctx.{schedule}, () => {{\n'
        '  for (let i = 24; i > 0; i--) { console.log(i); }\n'
        '});', encoding="utf-8",
    )
    result = await run_workspace(ctx)
    assert result["reason"] == "GUARD_REJECTED"
    assert result["compile_ms"] is not None and result["run_status"] == "not_started"
    diagnostic = cast(list[dict[str, object]], result["diagnostics"])[0]
    assert (diagnostic["file"], diagnostic["line"], diagnostic["column"]) == (
        "nested/src/main.ts", 3, 3,
    )
    assert "回调次数未知" in str(diagnostic["message"])
    ctx.deps.dynamic_js.execute.assert_not_awaited()


async def test_workspace_without_progress_preserves_preflight_and_execution(
    tmp_path: Path, binary: Path,
) -> None:
    root = tmp_path / "ws"
    ctx = _context(root, str(binary))
    ctx.deps.progress = await ProgressStore(tmp_path / "progress.db").bind(
        world_id=None, player_name="Alice", conversation_id="c", is_admin=True, prompt="运行",
    )
    source = root / "nested/src/main.ts"
    execute = ctx.deps.dynamic_js.execute
    execute.return_value = DynamicCodeOutcome(
        DynamicCodeStatus.UNKNOWN, reason="TIMEOUT", execution_phase="unknown",
        side_effects="possible",
    )

    async def invoke(name: str, args: Any, context: Any, tool: Any) -> Any:
        return await run_workspace(context, **args)

    guard = ProgressGuard(wrapped=cast(Any, SimpleNamespace(call_tool=invoke)))
    tool = cast(Any, None)
    ctx.deps.is_admin = False
    denied = await guard.call_tool("run_workspace", {}, ctx, tool)
    assert denied["reason"] == "NOT_ADMIN"
    ctx.deps.is_admin = True
    source.write_text("const broken: = ;", encoding="utf-8")
    error = await guard.call_tool("run_workspace", {}, ctx, tool)
    assert error["reason"] == "COMPILE_FAILED" and error["run_status"] == "not_started"
    source.write_text("console.log('ok');", encoding="utf-8")
    check = await guard.call_tool("run_workspace", {"check_only": True}, ctx, tool)
    assert check["status"] == "checked"
    execute.assert_not_awaited()
    result = await guard.call_tool("run_workspace", {}, ctx, tool)
    execute.assert_awaited_once()
    assert result["run_status"] == "unknown" and result["side_effects"] == "possible"
    assert result["reason"] == "TIMEOUT" and execute.await_args.kwargs["execution_id"]
    assert ctx.deps.progress.workspace_code is None and ctx.deps.progress.execution_id == ""


async def test_resume_runs_requested_artifact_and_binds_exact_snapshot(
    tmp_path: Path, binary: Path,
) -> None:
    root = tmp_path / "ws"
    ctx = _context(root, str(binary))
    source = root / "ball.ts"
    source.write_text("console.log('v1');", encoding="utf-8")
    store = ProgressStore(tmp_path / "progress.db")

    async def bind(prompt: str) -> Any:
        return await store.bind(
            world_id="one", player_name="Alice", conversation_id="c",
            is_admin=True, prompt=prompt,
        )

    async def invoke(name: str, args: Any, context: Any, tool: Any) -> Any:
        if execute.await_count == 2:
            # 编译预检与下发之间再改文件，仍应执行预检的 v2。
            source.write_text("console.log('v3');", encoding="utf-8")
        return await run_workspace(context, **args)

    guard = ProgressGuard(wrapped=cast(Any, SimpleNamespace(call_tool=invoke)))
    execute = ctx.deps.dynamic_js.execute
    execute.return_value = DynamicCodeOutcome(
        DynamicCodeStatus.EXECUTED, execution_phase="registered",
    )
    ctx.deps.progress = await bind("做乒乓球")
    tool = cast(Any, None)
    args = {"deployment_id": "ball", "entry": "ball.ts"}
    old = await guard.call_tool("run_workspace", args, ctx, tool)
    assert old["ok"] and execute.await_count == 1
    assert ctx.deps.progress.workspace_code is None
    await ctx.deps.progress.finish(success=True)
    ctx.deps.progress = await bind("直接运行")
    first_id = execute.await_args.kwargs["execution_id"]
    duplicate = await guard.call_tool("run_workspace", {**args, "check_only": False}, ctx, tool)
    assert duplicate["ok"] and execute.await_count == 2
    assert duplicate["compile_hash"] == old["compile_hash"]
    assert execute.await_args.kwargs["execution_id"] != first_id
    source.write_text("console.log('v2');", encoding="utf-8")

    new = await guard.call_tool("run_workspace", args, ctx, tool)
    assert new["ok"] and execute.await_count == 3
    assert new["compile_hash"] != old["compile_hash"]
    sent = execute.await_args.kwargs
    assert "v2" in sent["code"] and "v3" not in sent["code"]
    operation = ctx.deps.progress.task.operations[-1]
    assert operation["compile_hash"] == new["compile_hash"]
    assert operation["execution_id"] == sent["execution_id"]


# ---------------------------------------------------------------------------
# B：工作区工程显式持久化到世界
# ---------------------------------------------------------------------------


class _FakePersistentDynamic:
    def __init__(self, outcome: DynamicCodeOutcome) -> None:
        self.outcome = outcome
        self.execute = AsyncMock()
        self.put_deployment = AsyncMock()
        self.put_workspace_deployment = AsyncMock(return_value=outcome)


def _persistent_ctx(root: Path, compiler: str, outcome: DynamicCodeOutcome) -> Any:
    ctx = _context(root, compiler)
    fake = _FakePersistentDynamic(outcome)
    ctx.deps.dynamic_js = fake
    ctx.deps.workspace_persist_allowed = True
    return ctx, fake


@pytest.mark.asyncio
async def test_persistent_workspace_deploys_checked_artifact_with_explicit_receipt(
    tmp_path: Path, binary: Path,
) -> None:
    root = tmp_path / "ws"
    (root / "nested/src").mkdir(parents=True)
    (root / "nested/src/main.ts").write_text(
        'import { ctx } from "@minecraft/agent"; ctx.every("loop", 40, () => {});',
        encoding="utf-8",
    )
    outcome = DynamicCodeOutcome(
        DynamicCodeStatus.EXECUTED,
        data={
            "deployment_id": "project",
            "version": 2,
            "status": "ready",
            "kind": "workspace",
            "target": "world",
            "lifecycle": "persistent",
            "persistent": True,
            "restore_on_reload": True,
            "runtime": {
                "target": "world", "deployment_id": "project", "version": 2,
                "instance_id": "i9", "state": "registered", "listeners": 1,
                "active_tasks": 1, "completed": 0, "last_success_tick": None,
            },
        },
    )
    ctx, fake = _persistent_ctx(root, str(binary), outcome)

    result = await run_workspace(ctx, deployment_id="project", lifecycle="persistent")

    fake.put_workspace_deployment.assert_awaited_once()
    fake.execute.assert_not_awaited()
    fake.put_deployment.assert_not_awaited()
    args = fake.put_workspace_deployment.await_args.kwargs
    assert args["deployment_id"] == "project"
    assert args["request_id"] == "turn-a"
    assert result["ok"] is True and result["status"] == "executed"
    assert result["run_status"] == "executed"
    assert result["persistent"] is True and result["restore_on_reload"] is True
    assert result["lifecycle"] == "persistent" and result["target"] == "world"
    assert result["kind"] == "workspace" and result["deployment_id"] == "project"
    assert result["version"] == 2 and result["instance_id"] == "i9"
    assert result["listeners"] == 1 and result["active_tasks"] == 1
    assert result["last_success_tick"] is None
    assert result["effect_verified"] is False
    assert result["compile_status"] == "succeeded" and result["preflight_status"] == "succeeded"
    assert not result["message"] and result["execution_phase"] == "persisted"


@pytest.mark.asyncio
async def test_check_only_never_persists_or_allocates_version(
    tmp_path: Path, binary: Path,
) -> None:
    root = tmp_path / "ws"
    (root / "nested/src").mkdir(parents=True)
    (root / "nested/src/main.ts").write_text(
        'import { ctx } from "@minecraft/agent"; ctx.every("loop", 40, () => {});', encoding="utf-8"
    )
    outcome = DynamicCodeOutcome(DynamicCodeStatus.EXECUTED, data={"version": 9})
    ctx, fake = _persistent_ctx(root, str(binary), outcome)

    result = await run_workspace(
        ctx, check_only=True, deployment_id="project", lifecycle="persistent"
    )

    fake.put_workspace_deployment.assert_not_awaited()
    fake.execute.assert_not_awaited()
    assert result["ok"] is True and result["status"] == "checked"
    assert result["lifecycle"] == "persistent"
    assert result["persistent"] is False and result["restore_on_reload"] is False
    assert "version" not in result and "instance_id" not in result
    assert result["run_status"] == "not_started"
    assert result["execution_phase"] == "not_started" and result["side_effects"] == "none"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"lifecycle": "temporary", "deployment_id": "project"}, "INVALID_PARAMS"),
        ({"lifecycle": "schedule"}, "INVALID_PARAMS"),
        ({"lifecycle": "persistent"}, "DEPLOYMENT_ID_REQUIRED"),
        ({"lifecycle": "persistent", "deployment_id": "   "}, "INVALID_DEPLOYMENT_ID"),
        ({"lifecycle": "persistent", "deployment_id": "bad/id"}, "INVALID_DEPLOYMENT_ID"),
        ({"lifecycle": "forever", "deployment_id": "project"}, "INVALID_PARAMS"),
    ],
)
async def test_invalid_lifecycle_combinations_never_dispatch(
    tmp_path: Path, kwargs: dict[str, Any], reason: str,
) -> None:
    ctx, fake = _persistent_ctx(tmp_path / "ws", "esbuild", DynamicCodeOutcome(DynamicCodeStatus.EXECUTED))

    result = await run_workspace(ctx, **kwargs)

    fake.execute.assert_not_awaited()
    fake.put_workspace_deployment.assert_not_awaited()
    fake.put_deployment.assert_not_awaited()
    assert result["ok"] is False and result["status"] == "rejected"
    assert result["reason"] == reason
    assert result["compile_status"] == "not_started"
    assert result["run_status"] == "not_started"
    assert result["persistent"] is False and result["restore_on_reload"] is False


@pytest.mark.asyncio
async def test_persistent_requires_tool_permission_and_preflight(
    tmp_path: Path, binary: Path,
) -> None:
    root = tmp_path / "ws"
    (root / "nested/src").mkdir(parents=True)
    source = root / "nested/src/main.ts"
    source.write_text(
        'import { ctx } from "@minecraft/agent"; ctx.every("loop", 40, () => {});', encoding="utf-8"
    )
    outcome = DynamicCodeOutcome(DynamicCodeStatus.EXECUTED, data={"version": 1})
    ctx, fake = _persistent_ctx(root, str(binary), outcome)
    ctx.deps.workspace_persist_allowed = False
    denied = await run_workspace(ctx, deployment_id="project", lifecycle="persistent")
    assert denied["reason"] == "PERSISTENCE_DISABLED"
    fake.put_workspace_deployment.assert_not_awaited()
    fake.execute.assert_not_awaited()

    ctx.deps.workspace_persist_allowed = True
    source.write_text("globalThis.value = 1;", encoding="utf-8")
    rejected = await run_workspace(ctx, deployment_id="project", lifecycle="persistent")
    assert rejected["reason"] == "GUARD_REJECTED"
    assert rejected["run_status"] == "not_started"
    fake.put_workspace_deployment.assert_not_awaited()
    fake.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_persistent_unknown_and_failed_receipts_stay_distinct(
    tmp_path: Path, binary: Path,
) -> None:
    root = tmp_path / "ws"
    (root / "nested/src").mkdir(parents=True)
    (root / "nested/src/main.ts").write_text(
        'import { ctx } from "@minecraft/agent"; ctx.every("loop", 40, () => {});', encoding="utf-8"
    )

    unknown_outcome = DynamicCodeOutcome(
        DynamicCodeStatus.UNKNOWN, reason="TIMEOUT", execution_phase="unknown", side_effects="possible"
    )
    ctx, _ = _persistent_ctx(root, str(binary), unknown_outcome)
    unknown = await run_workspace(ctx, deployment_id="project", lifecycle="persistent")
    assert unknown["ok"] is False and unknown["run_status"] == "unknown"
    assert unknown["persistent"] == "unknown" and unknown["restore_on_reload"] == "unknown"
    assert unknown["execution_phase"] == "unknown" and unknown["side_effects"] == "possible"
    assert unknown["deployment_id"] == "project"
    assert unknown["message"] == "TIMEOUT"

    failed_outcome = DynamicCodeOutcome(
        DynamicCodeStatus.REJECTED, reason="STORAGE_BUDGET_EXCEEDED", message="容量不足"
    )
    ctx, _ = _persistent_ctx(root, str(binary), failed_outcome)
    failed = await run_workspace(ctx, deployment_id="project", lifecycle="persistent")
    assert failed["ok"] is False and failed["run_status"] == "rejected"
    assert failed["persistent"] is False and failed["restore_on_reload"] is False
    assert failed["reason"] == "STORAGE_BUDGET_EXCEEDED"


@pytest.mark.asyncio
async def test_default_schedule_and_temporary_receipts_do_not_claim_persistence(
    tmp_path: Path, binary: Path,
) -> None:
    root = tmp_path / "ws"
    (root / "nested/src").mkdir(parents=True)
    (root / "nested/src/main.ts").write_text(
        'import { ctx } from "@minecraft/agent"; ctx.every("loop", 40, () => {});', encoding="utf-8"
    )
    outcome = DynamicCodeOutcome(
        DynamicCodeStatus.EXECUTED, execution_phase="registered", side_effects="possible",
        data={"runtime": {"target": "schedule", "deployment_id": "ball", "instance_id": "s1"}},
    )
    ctx, fake = _persistent_ctx(root, str(binary), outcome)
    fake.execute = AsyncMock(return_value=outcome)

    schedule = await run_workspace(ctx, deployment_id="ball")
    assert schedule["ok"] is True and schedule["lifecycle"] == "schedule"
    assert schedule["target"] == "schedule" and schedule["deployment_id"] == "ball"
    assert schedule["persistent"] is False and schedule["restore_on_reload"] is False
    assert not schedule["message"] and schedule["execution_phase"] == "registered"
    assert fake.execute.await_args.kwargs["deployment_id"] == "ball"
    fake.put_workspace_deployment.assert_not_awaited()

    temporary = await run_workspace(ctx)
    assert temporary["lifecycle"] == "temporary" and temporary["target"] == "temporary"
    assert temporary["persistent"] is False and temporary["restore_on_reload"] is False
    assert not temporary["message"]
    assert "deployment_id" not in fake.execute.await_args.kwargs
    fake.put_workspace_deployment.assert_not_awaited()


@pytest.mark.parametrize(("key", "allowed", "reason"), [
    (None, True, "DEPLOYMENT_ID_REQUIRED"),
    ("烟花", True, "INVALID_DEPLOYMENT_ID"),
    ("fireworks-1", False, "PERSISTENCE_DISABLED"),
])
async def test_guard_rejects_before_workspace_compilation(
    tmp_path: Path, key: str | None, allowed: bool, reason: str,
) -> None:
    ctx = _context(tmp_path / "ws")
    compile_target = AsyncMock(side_effect=AssertionError("unexpected compilation"))
    ctx.deps.workspace_runtime = SimpleNamespace(compile_execution_target=compile_target)
    ctx.deps.workspace_persist_allowed = allowed
    ctx.deps.notify_execution = AsyncMock()
    ctx.deps.progress = await ProgressStore(tmp_path / "progress.db").bind(
        world_id="one", player_name="Alice", conversation_id="c", is_admin=True, prompt="部署",
    )
    dispatch = AsyncMock()
    guard = ProgressGuard(wrapped=cast(Any, SimpleNamespace(call_tool=dispatch)))
    args = {"lifecycle": "persistent", "deployment_id": key}
    result = await guard.call_tool("run_workspace", args, ctx, cast(Any, None))
    assert result["reason"] == reason
    assert result["compile_status"] == result["run_status"] == "not_started"
    assert ctx.deps.progress.task.operations[-1]["state"] == "not_sent"
    compile_target.assert_not_called()
    dispatch.assert_not_called()
    ctx.deps.notify_execution.assert_not_awaited()


@pytest.mark.asyncio
async def test_persistent_workspace_runs_through_progress_guard(
    tmp_path: Path, binary: Path,
) -> None:
    root = tmp_path / "ws"
    (root / "nested/src").mkdir(parents=True)
    (root / "nested/src/main.ts").write_text(
        'import { ctx } from "@minecraft/agent"; ctx.every("loop", 40, () => {});', encoding="utf-8"
    )
    outcome = DynamicCodeOutcome(
        DynamicCodeStatus.EXECUTED,
        data={"version": 1, "runtime": {"instance_id": "i1", "listeners": 0, "active_tasks": 1}},
    )
    ctx, fake = _persistent_ctx(root, str(binary), outcome)
    ctx.deps.progress = await ProgressStore(tmp_path / "progress.db").bind(
        world_id="one", player_name="Alice", conversation_id="c", is_admin=True, prompt="部署到世界",
    )

    async def invoke(name: str, args: Any, context: Any, tool: Any) -> Any:
        return await run_workspace(context, **args)

    guard = ProgressGuard(wrapped=cast(Any, SimpleNamespace(call_tool=invoke)))
    result = await guard.call_tool(
        "run_workspace", {"deployment_id": "project", "lifecycle": "persistent"}, ctx, cast(Any, None)
    )

    assert result["ok"] is True and result["persistent"] is True
    fake.put_workspace_deployment.assert_awaited_once()
    fake.execute.assert_not_awaited()
    operation = ctx.deps.progress.task.operations[-1]
    assert operation["tool"] == "run_workspace"
    assert operation["execution_id"] == fake.put_workspace_deployment.await_args.kwargs["execution_id"]
    assert operation["compile_hash"] == result["compile_hash"]
    assert operation["state"] == "acknowledged"
    assert operation["execution_phase"] == "persisted"


@pytest.mark.parametrize(("lifecycle","key","valid"), [
    (None, "球场.v1", True), ("schedule", "球场.v1", True),
    ("schedule", "球"*128, True), ("schedule", "球"*129, False),
    ("persistent", "球场.v1", False), ("schedule", "  ", False),
])
async def test_schedule_id_compatibility(tmp_path, binary, lifecycle, key, valid):
    ctx = _context(tmp_path / "ws", str(binary))
    (tmp_path / "ws/nested/src/main.ts").write_text("console.log(1);")
    ctx.deps.dynamic_js.execute.return_value = DynamicCodeOutcome(
        DynamicCodeStatus.EXECUTED, execution_phase="completed")
    result = await run_workspace(ctx, lifecycle=lifecycle, deployment_id=key)
    assert result["ok"] is valid, result
    if valid:
        assert ctx.deps.dynamic_js.execute.await_args.kwargs["deployment_id"] == key
        assert "已登记" not in result["message"] and result["execution_phase"] == "completed"
    else:
        ctx.deps.dynamic_js.execute.assert_not_awaited()


_CAPACITY = {
    "deployment_storage_bytes": 20_000, "storage_limit_bytes": 24_576, "storage_remaining_bytes": 4_576,
    "storage_required_bytes": 24_577, "storage_shortfall_bytes": 1,
}


@pytest.mark.parametrize(("lifecycle", "receipt", "status", "state", "saved"), [
    ("temporary", {"ok":False,"reason":"INVALID_PARAMS"}, "rejected", "failed", False),
    ("temporary", {"ok":False,"reason":"EXECUTION_TIMEOUT","phase":"running"}, "unknown", "unknown", False),
    ("persistent", {"ok": False, "reason": "STORAGE_BUDGET_EXCEEDED", **_CAPACITY,
                    "phase": "not_started", "persisted": False}, "rejected", "failed", False),
    ("persistent", {"ok": False, "reason": "STORAGE_BUDGET_EXCEEDED", **_CAPACITY,
                    "phase": "completed", "persisted": False, "error": {"message": "PRIVATE"},
                    "code": "PRIVATE", "runtime": {"instance_id": "PRIVATE"}}, "failed", "partial", False),
    ("persistent", {"ok":False,"reason":"GUARD_REJECTED","phase":"not_started"}, "rejected", "failed",False),
    ("persistent", {"ok":False,"reason":"ENTRY_FAILED","phase":"running","persisted":False}, "failed","partial",False),
    ("persistent", {"ok":False,"reason":"ENTRY_TIMEOUT","phase":"running","persisted":False}, "unknown","unknown",False),
    ("persistent", {"ok":False,"reason":"STORAGE_WRITE_FAILED","phase":"completed","persisted":False}, "failed","partial",False),
    ("persistent", {"ok":False,"reason":"STORAGE_STATE_UNKNOWN","phase":"completed","persisted":"unknown"}, "unknown","unknown","unknown"),
    ("persistent", {"ok":False,"reason":"REQUEST_CLOSED","phase":"completed","persisted":True}, "failed","partial",True),
    ("persistent", {"ok":True}, "unknown","unknown","unknown"),
    ("persistent", None, "executed","acknowledged",True),
])
async def test_guard_binding_and_wire_receipt(tmp_path, binary, lifecycle, receipt, status, state, saved):
    from services.agent.contracts import DynamicCodeBinding
    from services.agent.workspace_maps import artifact_version
    from services.gateway.dynamic_code import V2DynamicCodeGateway

    ctx = _context(tmp_path / "ws", str(binary))
    (tmp_path / "ws/nested/src/main.ts").write_text("console.log(1);")
    if receipt and receipt.get("reason") == "STORAGE_BUDGET_EXCEEDED":
        draft = ctx.deps.workspace_draft = ctx.deps.workspace_runtime.new_draft()
        await draft.read_bytes("nested/src/main.ts")
        await draft.write_bytes("nested/src/main.ts", b"console.log(2);")
    calls = []
    class Bridge:
        async def request(self, connection, method, params):
            calls.append((method, params))
            assert method in {"eval_execute","eval_deployment_put"}
            return {"result": receipt if receipt is not None else {
                "ok":True, "kind":"workspace", "deployment_id":"project", "version":3, "status":"ready",
                "persistent":True, "restore_on_reload":True,
                "runtime":{"target":"world", "version":3, "deployment_id":"project", "instance_id":"i3",
                           "execution_id":params["execution_id"], "state":"registered"}}}
    settings = Settings.model_validate({"auth":{"admins":["Alice"]},"agent":{"dynamic_js":{
        "enabled":True, "audit_file":str(tmp_path/"audit.jsonl")}}})
    gateway = V2DynamicCodeGateway(Bridge(), settings)
    binding = DynamicCodeBinding()
    binding.bind(gateway)
    ctx.deps.dynamic_js = binding
    await binding.script_inbox(ctx.deps.connection_id, "world", "Alice", ctx.deps.request_id, 512,
                               conversation_id="origin")
    run = ctx.deps.progress = await ProgressStore(tmp_path/"progress.db").bind(
        world_id="world", player_name="Alice", conversation_id="origin", is_admin=True, prompt="测试")
    async def invoke(name, args, ctx, tool):
        from services.agent.tools.dynamic_js import execute_js
        if name == "execute_js":
            return await execute_js(ctx, **args)
        return await run_workspace(ctx, **args)
    guard = ProgressGuard(wrapped=cast(Any, SimpleNamespace(call_tool=invoke)))
    result = await guard.call_tool("run_workspace", {"lifecycle":lifecycle, **(
        {"deployment_id":"project"} if lifecycle == "persistent" else {})}, ctx, None)
    op = run.task.operations[-1]
    assert len(calls) == 1, result
    params = calls[0][1]
    assert op["execution_id"] == params["execution_id"] == result["execution_id"]
    assert op["compile_hash"] == artifact_version(params["code"]) == result["compile_hash"]
    assert (result["status"], op["state"], result["persistent"]) == (status, state, saved)
    if lifecycle == "persistent":
        import json
        line = json.loads(gateway._config.audit_file.read_text(encoding="utf-8").splitlines()[-1])
        assert (line["execution_id"], line["status"], line["ok"]) == (
            op["execution_id"], status, status == "executed")
    view = model_result("run_workspace", result)
    if receipt and "reason" in receipt:
        assert view["reason"] == receipt["reason"]
    if view.get("reason") == "STORAGE_BUDGET_EXCEEDED":
        assert view["source_published"] and view["persistent"] is False
        assert view["execution_phase"] == receipt["phase"]
        assert _CAPACITY.items() <= view["data"].items() and "PRIVATE" not in str(view)
        assert view["message"].count("空间不足") == 1 and "源码已保存" in view["message"]
        if receipt["phase"] == "completed":
            assert view["side_effects"] == "possible" and "入口已执行" in view["message"]
            assert "可能已修改世界" in view["message"] and "未启动" not in view["message"]
        else:
            assert view["side_effects"] == "none" and "未启动、未保存" in view["message"]
    elif view.get("reason") == "STORAGE_STATE_UNKNOWN":
        assert "持久化状态未知" in view["message"] and "未保存" not in view["message"]
    elif view.get("reason") == "REQUEST_CLOSED":
        assert "新版本已保存" in view["message"] and "激活失败" in view["message"]
    if receipt is None:
        record, = gateway.scripts.records_for(ctx.deps.connection_id, "Alice", "origin")
        assert (record.execution, record.version, record.instance) == (op["execution_id"], 3, "i3")
    if status == "unknown":
        assert "不会写入世界" not in result["message"]
        assert "可能" not in result["message"] and "结果未知" not in result["message"]
        if lifecycle == "temporary":
            assert result["message"] == "脚本执行超时。"

    if receipt and receipt.get("reason") == "INVALID_PARAMS":
        direct = await guard.call_tool("execute_js", {"code": "return 42;"}, ctx, None)
        assert len(calls) == 2 and direct["remote_receipt"] is True
        assert direct["status"] == "rejected" and direct["reason"] == "INVALID_PARAMS"
        assert run.task.operations[-1]["execution_id"] == calls[-1][1]["execution_id"]
        denied = await guard.call_tool("execute_js", {"code": "while(true){}"}, ctx, None)
        assert len(calls) == 2 and not denied.get("remote_receipt")
        await run.finish(success=False)
        restored = await ProgressStore(tmp_path/"progress.db").bind(
            world_id="world", player_name="Alice", conversation_id="origin", is_admin=True, prompt="核实")
        assert [item["state"] for item in restored.task.operations] == ["failed", "failed", "not_sent"]


@pytest.mark.parametrize("name", ["subscribe_js", "unsubscribe_js", "put_js_deployment",
                                  "delete_js_deployment", "disable_js_deployment"])
def test_remote_receipt_shared_state(name):
    from services.agent.progress.guard import _state
    rejection = {"status": "rejected", "remote_receipt": True}
    assert _state(rejection, name) == "failed"
    assert _state({**rejection, "side_effects": "possible"}, name) == "partial"
    assert _state({**rejection, "status": "unknown"}, name) == "unknown"
    assert _state({"status": "rejected", "data": rejection}, name) == "not_sent"


@pytest.mark.parametrize(("source", "reason"), [
    ('import "../../../outside";', "COMPILE_FAILED"),
    ('import "third-party";', "THIRD_PARTY_IMPORT"),
    ('const invalid: = 1;', "COMPILE_FAILED"),
    ('while(true) {}', "GUARD_REJECTED"),
])
async def test_offline_build_still_rejects_invalid_inputs(tmp_path, binary, monkeypatch, source, reason):
    monkeypatch.setattr("services.agent.script_preflight._NODE", tmp_path / "missing")
    ctx = _context(tmp_path / "ws", str(binary))
    (tmp_path / "ws/nested/src/main.ts").write_text(source)
    result = await run_workspace(ctx)
    assert result["reason"] == reason and result["typecheck_status"] == "unavailable"
    ctx.deps.dynamic_js.execute.assert_not_awaited()


async def test_checked_js_is_the_executed_module(tmp_path, binary):
    ctx = _context(tmp_path / "ws", str(binary))
    runtime = ctx.deps.workspace_runtime
    src = runtime.root / "nested/src"
    (src / "main.ts").write_text('import { x } from "./helper.js"; console.log(x);')
    (src / "helper.ts").write_text('export const x = "from-TS";')
    helper = src / "helper.js"
    helper.write_text('export const x = unknownName;')
    failed = await runtime.compile_execution_target()
    assert failed.reason == "SAPI_TYPE_ERROR" and failed.code is None
    assert failed.diagnostics[0]["file"] == "nested/src/helper.js"
    helper.write_text('export const x = "from-JS";')
    (src / "helper.ts").write_text("const invalid: = 1;")
    checked = await runtime.compile_execution_target()
    assert checked.code and "from-JS" in checked.code
    assert "helper.ts" not in checked.code
    (src / "data.json").write_text('{"title":"not executable"}')
    (src / "main.ts").write_text('import data from "./data.json"; console.log(data);')
    assert (await runtime.compile_execution_target()).code is None


async def test_invalid_entries_never_fall_back_to_config(
    tmp_path: Path, binary: Path, make_exporter: Any,
) -> None:
    root = tmp_path / "ws"
    ctx = _context(root, str(binary))
    (root / "nested/src/main.ts").write_text('console.log("main");')
    (tmp_path / "outside.ts").write_text('console.log("outside");')
    (root / "link.ts").symlink_to(tmp_path / "outside.ts")
    exporter = make_exporter(root=root, entry="nested/src/main.ts")
    for entry in ("", "  ", str(root / "nested/src/main.ts"), "../outside.ts", "link.ts", "missing.ts"):
        failed = await run_workspace(ctx, entry=entry)
        assert failed["reason"] in {"INVALID_ENTRY", "ENTRY_MISSING"}
        assert not failed["source_published"] and failed["compile_ms"] is None
        outcome = await exporter.export(
            connection_id=uuid4(), player_name="Alice", is_admin=True, entry=entry,
        )
        assert outcome.reason == "INVALID_PARAMS"
    ctx.deps.dynamic_js.execute.assert_not_awaited()
    assert not exporter.output_root.exists()


async def test_entry_draft_preview_publication_and_conflict(
    tmp_path: Path, binary: Path, make_exporter: Any,
) -> None:
    from services.agent.tools.export import export_workspace

    root = tmp_path / "ws"
    ctx = _context(root, str(binary))
    runtime = ctx.deps.workspace_runtime
    ctx.deps.export_service = make_exporter(root=root, snapshot=runtime.snapshot)
    draft = ctx.deps.workspace_draft = runtime.new_draft()
    entry = "players/A/snake.ts"
    other = runtime.new_draft()
    await other.write_bytes(entry, b'console.log("other");')
    await draft.write_bytes(entry, b'import "../../shared";')
    await draft.write_bytes("shared.ts", b'console.log("snake");')
    check = await run_workspace(ctx, check_only=True, entry=entry)
    assert check["status"] == "checked" and check["entry"] == entry, check
    assert check["compile_ms"] >= 0 and not check["source_published"]
    assert not (root / entry).exists()
    await draft.write_bytes("shared.ts", b'const name: string = 3;')
    failure = await run_workspace(ctx, entry=entry)
    assert failure["source_published"] and failure["entry"] == entry
    assert failure["diagnostics"][0]["file"] == "shared.ts"
    assert (root / "shared.ts").read_bytes() == b'const name: string = 3;'
    ctx.deps.workspace_draft = other
    conflict = {"ok": False, "reason": "FILE_CHANGED", "path": entry}
    assert await run_workspace(ctx, entry=entry) == conflict
    assert await export_workspace(ctx, entry=entry) == conflict
    ctx.deps.dynamic_js.execute.assert_not_awaited()


async def test_independent_schedule_entries(tmp_path: Path, binary: Path) -> None:
    from test_dynamic_js_gateway import FakeBridge, _gateway

    from services.agent.tools.dynamic_js import disable_js_deployment, list_js_subscriptions

    root = tmp_path / "ws"
    ctx = _context(root, str(binary))
    ctx.deps.player_name = "Admin"
    ctx.deps.conversation_id = "chat"
    bridge = FakeBridge()
    gateway = ctx.deps.dynamic_js = _gateway(bridge, tmp_path)
    await gateway.script_inbox(ctx.deps.connection_id, "world", "Admin", "turn-a", 1500,
                               conversation_id="chat")
    running: dict[str, str] = {}

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "eval_registry":
            return {"result": {"ok": True, "schedules": [
                {"owner": "player:Admin", "deployment_id": key} for key in running
            ]}}
        key = params["deployment_id"]
        if method == "eval_execute":
            running[key] = params["execution_id"]
            return {"result": {"ok": True, "runtime": {
                "target": "schedule", "deployment_id": key, "execution_id": running[key],
                "instance_id": running[key], "state": "running",
            }}}
        assert method == "eval_deployment_disable"
        return {"result": {"ok": True, "removed": True, "target": params["target"],
                           "deployment_id": key, "stopped_execution_id": running.pop(key)}}

    bridge.handler = handler
    main = root / "nested/src/main.ts"
    main.write_text("const incomplete = ;")
    for key, marker in (("snake", "green"), ("reflex", "red"), ("snake", "blue")):
        entry = f"players/{key}.ts"
        source = root / entry
        source.parent.mkdir(exist_ok=True)
        source.write_text('import {ctx} from "@minecraft/agent";\n'
                          f'ctx.every("tick", 20, () => console.log("{marker}"));')
        result = await run_workspace(ctx, entry=entry, lifecycle="schedule", deployment_id=key)
        assert result["ok"] and result["entry"] == entry, result
        code = bridge.calls[-1][2]["code"]
        assert marker in code and ("snake" if key == "reflex" else "reflex") not in code
    listed = await list_js_subscriptions(ctx)
    assert {s["deployment_id"] for s in listed["data"]["schedules"]} == {"snake", "reflex"}
    assert (await disable_js_deployment(ctx, "snake", target="schedule"))["ok"]
    assert list(running) == ["reflex"]
    assert [params["deployment_id"] for _, method, params in bridge.calls
            if method == "eval_execute"] == ["snake", "reflex", "snake"]
    assert main.read_text() == "const incomplete = ;"
