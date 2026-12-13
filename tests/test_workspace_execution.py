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
        tool_timings={}, workspace_runtime=runtime, workspace_lock=runtime.lock, is_admin=True,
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
async def test_real_snapshot_through_both_guards(
    tmp_path: Path, binary: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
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
        'export function send(text: string) { game.sendMessage(text); }', encoding="utf-8",
    )
    execute = ctx.deps.dynamic_js.execute
    checked = await run_workspace(ctx, check_only=True)
    assert checked["status"] == "checked"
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
@pytest.mark.parametrize(("source", "reason"), [
    ("globalThis.value = 1;", "GUARD_REJECTED"),
    ("const broken: = ;", "COMPILE_FAILED"),
    ("console.log('" + "x" * 16384 + "');", "SIZE_EXCEEDED"),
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
    if reason != "SIZE_EXCEEDED":
        assert "nested/src/lib.ts" in str(result["diagnostics"])
    assert result["run_status"] == "not_started"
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
    source = root / "nested/src/main.ts"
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
    args = {"deployment_id": "ball"}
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
