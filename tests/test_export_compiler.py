"""每次导出独立编译，产物标识与交付字节一致。"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest

from services.agent.export.compiler import compile_workspace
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
    artifact = await compile_workspace(
        workspace_root, "src/main.ts", esbuild_path=str(binary.resolve()), timeout_seconds=10
    )
    bundle = artifact.js.decode()
    assert "@minecraft/agent" not in artifact.modules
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
async def test_compile_workspace_builds_each_time(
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

    assert second.js == first.js
    assert second.compile_hash == first.compile_hash
    assert len(first.compile_hash) == 16
    assert first.compile_hash == hashlib.sha256(first.js).hexdigest()[:16]
    calls = _calls(esbuild_log)
    assert len(calls) == 2
    # 入口以工作区相对路径传给 esbuild，产物里的路径注释不会泄露主机路径。
    assert calls[0]["argv"][0] == "./src/main.ts"

    assert not (workspace_root / "build").exists()


@pytest.mark.asyncio
async def test_compile_uses_requested_entry(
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
    assert first_again.js == first.js
    assert len(_calls(esbuild_log)) == 3


@pytest.mark.asyncio
async def test_runtime_export_ships_compiled_bytes(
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
        allows=lambda *nodes: True,
        mode="runtime",
    )

    assert outcome.ok is True
    assert outcome.compile_hash == artifact.compile_hash
    assert len(_calls(esbuild_log)) == 2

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
    assert not (workspace_root / "build").exists()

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
        allows=lambda *nodes: True,
        mode="runtime",
    )
    dev = await exporter.export(
        connection_id=uuid4(),
        player_name="Admin",
        allows=lambda *nodes: True,
        mode="dev",
    )

    assert runtime.ok is True and dev.ok is True
    assert runtime.compile_hash == dev.compile_hash
    assert len(_calls(esbuild_log)) == 2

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
