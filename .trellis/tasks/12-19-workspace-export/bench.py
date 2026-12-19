"""PYTHONPATH=.:tests python .trellis/tasks/12-19-workspace-export/bench.py"""

import asyncio
import platform
import statistics
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from test_agent_minimal import (
    AgentApplication,
    Collector,
    FakeSnapshotGateway,
    RunCompleted,
    _model_factory,
    _settings,
)

from services.agent.export.compiler import compile_workspace
from services.agent.script_preflight import _checker, check_workspace
from services.agent.workspace import build_workspace
from services.agent.workspace_compiler import VERSION


async def benchmark(base: Path, players: int) -> None:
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
    workspace = build_workspace(_settings(base, workspace={"enabled": True, "root_dir": str(root)}))
    binary = next(Path("MCBE-AI-Agent-addon/node_modules/.pnpm").glob(
        f"esbuild@{VERSION}/node_modules/@esbuild/*/bin/esbuild"
    )).resolve()
    entry = "p0/main.ts"
    samples = []
    for n in range(11):
        (root / "p0/x0.ts").write_text(f"export const x={n}; //" + "x" * 1000)
        sink = Collector()
        start = perf_counter()
        app.submit(connection_id=uuid4(), player_name="Alice", conversation_id=None,
                   text="你好", sink=sink)

        async def chat(sink=sink, start=start):
            await sink.wait_terminal(1)
            assert isinstance(sink.terminals()[0], RunCompleted)
            return perf_counter() - start

        chatting = asyncio.create_task(chat())
        async with context(workspace) as source:
            copied = perf_counter()
            report = await check_workspace(source, entry)
            assert report["typecheck_status"] == "passed", report
            checked = perf_counter()
            for hit in (False, True):
                result = await compile_workspace(
                    source, entry, esbuild_path=str(binary), timeout_seconds=10, cache_root=root
                )
                assert result.cached == hit
                if not hit:
                    cold = perf_counter()
            end = perf_counter()
        samples.append((copied-start, checked-copied, cold-checked, end-cold, await chatting))
    print(players, [round(statistics.median(col)*1000, 2) for col in zip(*samples[1:], strict=True)])
    await app.shutdown()


@asynccontextmanager
async def context(workspace):
    if hasattr(workspace, "async_snapshot"):
        async with workspace.async_snapshot() as source:
            yield source
    else:
        with workspace.snapshot() as source:
            yield source


async def main():
    print(platform.platform(), platform.python_version(), VERSION)
    for players in (1, 20):
        with tempfile.TemporaryDirectory() as tmp:
            await benchmark(Path(tmp), players)
    await _checker.close_async()


if __name__ == "__main__":
    asyncio.run(main())
