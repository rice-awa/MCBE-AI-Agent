"""从待测版本根目录运行：PYTHONPATH=.:tests python /绝对路径/bench.py。"""

import asyncio
import platform
import sys
import tempfile
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

from test_agent_minimal import (
    AgentApplication,
    Collector,
    FakeSnapshotGateway,
    RunCompleted,
    _model_factory,
    _settings,
)

from services.agent.export import service
from services.agent.script_preflight import _checker, check_workspace
from services.agent.workspace import build_workspace
from services.agent.workspace_compiler import VERSION

# 只统计 Python 端的显式目录遍历与源文件读打开；不含 esbuild 子进程。
counts = Counter()
counting = False


def observe(event, args):
    if not counting:
        return
    if event == "os.walk":
        counts["walk"] += 1
    if event == "open" and str(args[0]).endswith(".ts") and args[1] == "r":
        counts["read"] += 1


async def benchmark(base, players):
    global counting
    root = base / "workspace"
    for n in range(players):
        folder = root / f"p{n}"
        folder.mkdir(parents=True)
        for i in range(25):
            (folder / f"x{i}.ts").write_text(f"export const x={i}; //" + "x" * 1000)
        (folder / "main.ts").write_text('import {x} from "./x0"; console.log(x);')

    async def stream(messages, info):
        yield "你好"

    app = AgentApplication(_settings(base), FakeSnapshotGateway(), model_factory=_model_factory(stream))
    binary = next(Path("MCBE-AI-Agent-addon/node_modules/.pnpm").glob(
        f"esbuild@{VERSION}/node_modules/@esbuild/*/bin/esbuild"
    )).resolve()
    settings = _settings(base, workspace={
        "enabled": True, "root_dir": str(root),
        "export": {"enabled": True, "entry": "p0/main.ts", "esbuild_path": str(binary),
                   "output_dir": str(base / "exports")},
    }, dynamic_js={"audit_file": str(base / "audit.jsonl")})
    workspace = build_workspace(settings)
    workspace.ensure_root()
    times = {}
    compile_workspace = service.compile_workspace

    @contextmanager
    def snapshot():
        start = perf_counter()
        with workspace.snapshot() as source:
            times["snapshot"] = perf_counter() - start
            yield source

    async def compile_timed(*args, **kwargs):
        start = perf_counter()
        result = await compile_workspace(*args, **kwargs)
        times["compile"] = perf_counter() - start
        return result

    exporter = service.WorkspaceExporter(
        settings.agent.workspace.export, root=root, lock=workspace.lock,
        audit_file=base / "audit.jsonl", snapshot=snapshot,
    )

    async def export():
        start = perf_counter()
        outcome = await exporter.export(connection_id=uuid4(), player_name="Alex", is_admin=True)
        assert outcome.ok, outcome
        return perf_counter() - start

    async def chat(sink, start):
        await sink.wait_terminal(1)
        assert isinstance(sink.terminals()[0], RunCompleted)
        return perf_counter() - start

    samples = []
    with patch.object(service, "compile_workspace", compile_timed):
        for n in range(11):
            (root / "p0/x0.ts").write_text(f"export const x={n}; //" + "x" * 1000)
            sink = Collector()
            start = perf_counter()
            app.submit(connection_id=uuid4(), player_name="Alice", conversation_id=None,
                       text="你好", sink=sink)
            chatting = asyncio.create_task(chat(sink, start))
            counts.clear()
            counting = n == 0
            first = await export()
            counting = False
            if n == 0:
                print(players, dict(counts))
            snapshot_ms, compile_ms = times["snapshot"], times["compile"]
            repeated = await export()
            async with workspace.async_snapshot() as source:
                start = perf_counter()
                report = await check_workspace(source, workspace.entry)
                checked = perf_counter() - start
                assert report["typecheck_status"] == "passed", report
            samples.append((snapshot_ms, checked, compile_ms, first, repeated, await chatting))
    print(players, [round(median(col)*1000, 2) for col in zip(*samples[1:], strict=True)])
    await app.shutdown()


async def main():
    sys.addaudithook(observe)
    print(platform.platform(), platform.python_version(), VERSION)
    print("projects snapshot preflight compile changed-export repeated-export chat (ms)")
    try:
        for players in (1, 20):
            with tempfile.TemporaryDirectory() as tmp:
                await benchmark(Path(tmp), players)
    finally:
        await _checker.close_async()


if __name__ == "__main__":
    asyncio.run(main())
