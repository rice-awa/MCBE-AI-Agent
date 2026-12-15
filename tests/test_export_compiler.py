"""编译缓存与导出复用缓存的断言。

导出调用 ``services.agent.export.compiler.compile_workspace``，产物固定落在
``<workspace>/build/<compile_hash>/main.js``；导出的 ``main.js`` 必须与它字节
相同，第二次导出命中缓存、不再启动 esbuild。运行时 ``eval_execute`` 直接执行
JS，不经过这份编译缓存。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest

from services.agent.export.compiler import compile_workspace, scan_workspace_imports
from services.agent.workspace_compiler import VERSION


def _calls(log: Path) -> list[dict[str, object]]:
    if not log.exists():
        return []
    return [
        json.loads(line)
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


@pytest.mark.asyncio
async def test_export_bundles_scheduler_with_only_native_system(workspace_root: Path) -> None:
    addon = Path(__file__).resolve().parents[1] / "MCBE-AI-Agent-addon"
    modules = addon / "node_modules" / ".pnpm" / f"esbuild@{VERSION}" / "node_modules"
    binary = next((modules / "@esbuild").glob("*/bin/esbuild"), None)
    node = shutil.which("node")
    if binary is None or not node:
        pytest.skip("需要 Addon 的本地 esbuild 和 node")
    (workspace_root / "src/main.ts").write_text(
        'import { ctx } from "@minecraft/agent";\n'
        'ctx.every("ball", 1, () => console.log("tick"));',
        encoding="utf-8",
    )
    assert "@minecraft/agent" not in scan_workspace_imports(workspace_root).minecraft_modules
    artifact = await compile_workspace(
        workspace_root, "src/main.ts", esbuild_path=str(binary.resolve()), timeout_seconds=10
    )
    bundle = artifact.js.decode()
    assert "@minecraft/agent" not in bundle and "__ctx" not in bundle
    simulation = bundle.replace(
        'import { system } from "@minecraft/server";',
        "let tick; const system = {runInterval(fn) {tick = fn; return 1;}};",
    )
    result = subprocess.run(
        [node, "--input-type=module"], input=simulation + "\ntick();", text=True,
        capture_output=True, timeout=10, check=True,
    )
    assert result.stdout.strip() == "tick"


@pytest.mark.asyncio
async def test_compile_workspace_reuses_cached_artifact(
    workspace_root: Path, fake_esbuild: str, esbuild_log: Path
) -> None:
    first = await compile_workspace(
        workspace_root,
        "src/main.ts",
        esbuild_path=fake_esbuild,
        timeout_seconds=5,
    )
    second = await compile_workspace(
        workspace_root,
        "src/main.ts",
        esbuild_path=fake_esbuild,
        timeout_seconds=5,
    )

    assert first.cached is False
    assert second.cached is True
    assert second.js == first.js
    assert second.compile_hash == first.compile_hash
    assert len(first.compile_hash) == 16
    assert first.compile_hash == hashlib.sha256(first.js).hexdigest()[:16]
    calls = _calls(esbuild_log)
    assert len(calls) == 1
    # 入口以工作区相对路径传给 esbuild，产物里的路径注释不会泄露主机路径。
    assert calls[0]["argv"][0] == "src/main.ts"

    cached = workspace_root / "build" / first.compile_hash / "main.js"
    assert cached.read_bytes() == first.js


@pytest.mark.asyncio
async def test_compile_cache_key_includes_entry(
    workspace_root: Path, fake_esbuild: str, esbuild_log: Path
) -> None:
    second_entry = workspace_root / "src" / "other.ts"
    second_entry.write_text('export const marker = "ENTRY_B";\n', encoding="utf-8")
    (workspace_root / "src" / "main.ts").write_text(
        'export const marker = "ENTRY_A";\n', encoding="utf-8"
    )

    first = await compile_workspace(
        workspace_root, "src/main.ts", esbuild_path=fake_esbuild, timeout_seconds=5
    )
    second = await compile_workspace(
        workspace_root, "src/other.ts", esbuild_path=fake_esbuild, timeout_seconds=5
    )
    first_again = await compile_workspace(
        workspace_root, "src/main.ts", esbuild_path=fake_esbuild, timeout_seconds=5
    )

    assert b"ENTRY_A" in first.js
    assert b"ENTRY_B" in second.js
    assert first_again.cached is True
    assert len(_calls(esbuild_log)) == 2


@pytest.mark.asyncio
async def test_runtime_export_ships_the_cached_compile_artifact(
    workspace_root: Path,
    fake_esbuild: str,
    esbuild_log: Path,
    make_exporter,
) -> None:
    artifact = await compile_workspace(
        workspace_root,
        "src/main.ts",
        esbuild_path=fake_esbuild,
        timeout_seconds=5,
    )
    exporter = make_exporter()
    exporter.ensure_output_root()

    outcome = await exporter.export(
        connection_id=uuid4(),
        player_name="Admin",
        is_admin=True,
        mode="runtime",
    )

    assert outcome.ok is True
    assert outcome.compile_hash == artifact.compile_hash
    # 编译已在导出前完成，导出直接复用缓存。
    assert len(_calls(esbuild_log)) == 1

    meta = json.loads(
        (Path(outcome.export_dir) / "export_meta.json").read_text(
            encoding="utf-8"
        )
    )
    exported = (
        Path(outcome.export_dir)
        / "payload"
        / "behavior_packs"
        / meta["pack_name"]
        / "scripts"
        / "main.js"
    )
    assert exported.read_bytes() == artifact.js
    assert (
        workspace_root / "build" / artifact.compile_hash / "main.js"
    ).read_bytes() == artifact.js

    assert meta["compile"]["hash"] == artifact.compile_hash


@pytest.mark.asyncio
async def test_runtime_and_dev_share_one_compile_hash(
    make_exporter, esbuild_log: Path
) -> None:
    exporter = make_exporter()
    exporter.ensure_output_root()

    runtime = await exporter.export(
        connection_id=uuid4(),
        player_name="Admin",
        is_admin=True,
        mode="runtime",
    )
    dev = await exporter.export(
        connection_id=uuid4(),
        player_name="Admin",
        is_admin=True,
        mode="dev",
    )

    assert runtime.ok is True and dev.ok is True
    assert runtime.compile_hash == dev.compile_hash
    assert len(_calls(esbuild_log)) == 1

    runtime_meta = json.loads(
        (Path(runtime.export_dir) / "export_meta.json").read_text(
            encoding="utf-8"
        )
    )
    dev_meta = json.loads(
        (Path(dev.export_dir) / "export_meta.json").read_text(
            encoding="utf-8"
        )
    )
    assert runtime_meta["compile"] == dev_meta["compile"]
    assert runtime_meta["compile_hash"] == dev_meta["compile_hash"]
