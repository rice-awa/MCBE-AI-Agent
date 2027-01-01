"""以真实 ESM 产物及独立开发工程验证工作区导出。"""

import asyncio
import json
import os
import shutil
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_export_runtime import read_mcaddon_script

from config.settings import Settings
from services.agent.export.models import ExportErrorCode
from services.agent.tools.run_workspace import run_workspace
from services.agent.workspace import build_workspace
from services.agent.workspace_compiler import VERSION

pytestmark = pytest.mark.asyncio


@pytest.fixture
def binary():
    modules = Path("MCBE-AI-Agent-addon/node_modules/.pnpm")
    path = next(modules.glob(f"esbuild@{VERSION}/node_modules/@esbuild/*/bin/esbuild"), None)
    if not path:
        pytest.skip("需要 Addon 的 esbuild")
    return str(path.resolve())


async def export(service, mode="runtime"):
    return await service.export(
        connection_id=uuid4(), player_name="Alex", allows=lambda *nodes: True, mode=mode,
    )


def payload(outcome):
    assert outcome.ok, outcome
    return Path(outcome.export_dir) / "payload"


def versions(outcome):
    path = next(payload(outcome).glob("**/behavior_packs/*/manifest.json"))
    return {d["module_name"]: d["version"] for d in json.loads(path.read_text())["dependencies"]
            if "module_name" in d}


@pytest.mark.parametrize("file", ["helper.js", "data.json"])
async def test_local_inputs(make_exporter, workspace_root, binary, file):
    src = workspace_root / "src"
    (src / "main.ts").write_text(
        'import h from "./helper.js"; import d from "./data.json"; console.log(h, d.title);'
    )
    (src / "helper.js").write_text('export default "first";')
    (src / "data.json").write_text('{"title":"first"}')
    if file == "data.json":
        (src / "types.json").write_text('{"count":1}')
        (src / "old.ts").write_text('import "legacy"; const broken: never = 42;')
        with (src / "main.ts").open("a") as entry:
            entry.write('import type Data from "./types.json"; '
                        'import type { ModalFormData } from "@minecraft/server-ui"; '
                        'export type A = [typeof Data, ModalFormData];')
    service = make_exporter(esbuild_path=binary)
    first = await export(service)
    assert "first" in next(payload(first).rglob("main.js")).read_text()
    (src / file).write_text((src / file).read_text().replace("first", "second"))
    second = await export(service)
    assert "second" in next(payload(second).rglob("main.js")).read_text()
    project = next(payload(await export(service, "dev")).iterdir())
    workspace_root.rename(workspace_root.with_name("removed"))
    result = subprocess.run(
        [binary, "scripts/src/main.ts", "--bundle", "--format=esm"],
        cwd=project, check=True, capture_output=True, text=True,
    )
    assert "second" in result.stdout
    if file == "data.json":
        assert (project / "scripts/src/types.json").is_file()
        package = json.loads((project / "package.json").read_text())
        assert "@minecraft/server-ui" in package["devDependencies"]
        assert "second" in build_dev(project)


def build_dev(project: Path) -> str:
    toolchain = Path("MCBE-AI-Agent-addon/node_modules").resolve()
    if not (toolchain / ".bin/just-scripts").is_file() or not shutil.which("npm"):
        pytest.skip("缺少 dev 模板构建依赖 just-scripts 或 npm")
    (project / "node_modules").symlink_to(toolchain, target_is_directory=True)
    subprocess.run(["npm", "run", "build"], cwd=project, check=True, timeout=90)
    return (project / "dist/scripts/main.js").read_text()


async def test_explicit_ts_import_keeps_both_games_after_update(make_exporter, workspace_root, binary):
    entry = workspace_root / "src/games.ts"
    games = workspace_root / "players/Alex"
    games.mkdir(parents=True)
    pong = games / "pong.ts"
    pong.write_text('export function pong() { console.log("pong:stick"); }')
    entry.write_text('import { pong } from "../players/Alex/pong.ts"; pong();\n')
    config = {"entry": "src/games.ts", "esbuild_path": binary}
    runtime = build_workspace(Settings.model_validate({"agent": {"workspace": {
        "enabled": True, "root_dir": str(workspace_root), "export": config,
    }}}))
    assert runtime is not None
    runtime.ensure_root()
    ctx = SimpleNamespace(deps=SimpleNamespace(
        allows=lambda *nodes: True, tool_enabled=lambda name: True, workspace_runtime=runtime, workspace_draft=None, progress=None,
    ))
    checked = await run_workspace(ctx, check_only=True)
    assert checked["status"] == "checked", checked

    (games / "paint.ts").write_text('export function paint() { console.log("paint:canvas"); }')
    with entry.open("a") as main:
        main.write('import { paint } from "../players/Alex/paint.ts"; paint();\n')
    original = entry.read_bytes()
    pong.write_text(pong.read_text().replace("stick", "diamond"))
    compiled = await runtime.compile_execution_target()
    assert compiled.code, compiled
    expected = "pong:diamond\npaint:canvas"
    assert execute_marker(compiled.code) == expected

    service = make_exporter(**config)
    assert execute_marker(read_mcaddon_script(await export(service))) == expected
    assert entry.read_bytes() == original
    [project] = payload(await export(service, "dev")).iterdir()
    assert entry.read_bytes() == (project / "scripts/src/games.ts").read_bytes() == original
    workspace_root.rename(workspace_root.with_name("removed"))
    assert execute_marker(build_dev(project)) == expected


async def test_resolution_changes(make_exporter, workspace_root, binary):
    src = workspace_root / "src"
    (src / "main.ts").write_text('import v from "./choice"; console.log(v);')
    js = src / "choice.js"
    ts = src / "choice.ts"
    js.write_text('export default "js-value";')
    service = make_exporter(esbuild_path=binary)

    async def script():
        return next(payload(await export(service)).rglob("main.js")).read_text()

    assert "js-value" in await script()
    ts.write_text('export default "ts-value";')
    assert "ts-value" in await script()
    ts.rename(src / "other.ts")
    assert "js-value" in await script()
    js.unlink()
    assert (await export(service)).reason == ExportErrorCode.COMPILE_FAILED
    other = make_exporter(esbuild_path=binary, entry="src/other.ts")
    assert "ts-value" in next(payload(await export(other)).rglob("main.js")).read_text()


async def test_reachable_modules(make_exporter, workspace_root, binary):
    old = workspace_root / "players/Zed/old.ts"
    old.parent.mkdir(parents=True)
    old.write_text('import "legacy";')
    entry = workspace_root / "src/main.ts"
    entry.write_text(
        '/*\nimport "comment";\n*/\nimport type {T} from "types";\n'
        'import {world} from "@minecraft/server"; import {ActionFormData} from "@minecraft/server-ui";'
        'console.log(world, ActionFormData);'
    )
    service = make_exporter(esbuild_path=binary)
    assert set(versions(await export(service))) == {"@minecraft/server", "@minecraft/server-ui"}
    entry.write_text('import "../players/Zed/old";')
    rejected = await export(service)
    assert rejected.reason == ExportErrorCode.THIRD_PARTY_IMPORT
    assert "old.ts" in rejected.message and "legacy" in rejected.message


@pytest.mark.parametrize(("installed", "expected"), [("2.8.0", "2.8.0"), ("bad", "2.6.0")])
async def test_installed_versions(make_exporter, workspace_root, installed, expected):
    (workspace_root / "package.json").write_text('{"dependencies":{"@minecraft/server":"^2.6.0"}}')
    module = workspace_root / "node_modules/@minecraft/server"
    module.mkdir(parents=True)
    (module / "package.json").write_text(json.dumps({"version": installed}))
    service = make_exporter()
    runtime = await export(service)
    dev = await export(service, "dev")
    package = json.loads(next(payload(dev).glob("*/package.json")).read_text())
    assert versions(runtime) == versions(dev) == package["dependencies"] == {
        "@minecraft/server": expected
    }


async def test_rejected_compiler(make_exporter, esbuild_log):
    service = make_exporter()
    service._compiler_path = lambda: None
    assert (await export(service)).reason == ExportErrorCode.ESBUILD_MISSING
    dev = await export(service, "dev")
    assert dev.ok and dev.warnings and not esbuild_log.exists()


async def test_cancel_reaps_compiler(make_exporter, esbuild_mode, monkeypatch):
    service = make_exporter()
    esbuild_mode("timeout")
    spawn = asyncio.create_subprocess_exec
    running = asyncio.get_running_loop().create_future()

    async def capture(*args, **kwargs):
        process = await spawn(*args, **kwargs)
        running.set_result((process, Path(kwargs["cwd"])))
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture)
    task = asyncio.create_task(export(service))
    child, source = await asyncio.wait_for(running, 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    try:
        assert child.returncode is not None
        assert not source.exists()
        assert not list(service.output_root.glob("*"))
    finally:
        if child.returncode is None:
            child.kill()
            await child.wait()


@pytest.mark.parametrize("keep", [1, 2])
async def test_retention(make_exporter, monkeypatch, keep):
    service = make_exporter(keep_exports=keep)
    ids = iter(["20261218-235959-ffff", "20261219-000000-ffff",
                "20261219-000000-bbbb", "20261219-000000-aaaa"])
    monkeypatch.setattr(service, "_new_export_id", lambda: next(ids))
    history = []
    for _ in range(4):
        outcome = await export(service)
        history.append(Path(outcome.export_dir))
        assert next(payload(outcome).rglob("main.js")).is_file()
        assert len(list(payload(outcome).rglob("manifest.json"))) == 2
        assert set(service.output_root.iterdir()) == set(history[-keep:])


async def test_prune_failure(make_exporter, monkeypatch):
    service = make_exporter(keep_exports=1)
    old = Path((await export(service)).export_dir)
    extra = service.output_root / "other"
    extra.mkdir()
    remove = shutil.rmtree
    warnings = []

    def fail(path, *args, **kwargs):
        if Path(path) == old:
            raise PermissionError("blocked")
        return remove(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", fail)
    monkeypatch.setattr("services.agent.export.service.logger.warning",
                        lambda event, **kw: warnings.append(event))
    assert next(payload(await export(service)).rglob("main.js")).is_file()
    assert extra.exists() and old.exists() and "export_prune_failed" in warnings


async def test_ambiguous_history_kept(make_exporter, monkeypatch):
    service = make_exporter(keep_exports=2)
    warnings = []
    monkeypatch.setattr("services.agent.export.service.logger.warning",
                        lambda event, **kw: warnings.append(event))
    history = []
    for _ in range(2):
        path = payload(await export(service)).parent / "export_meta.json"
        history.append(path)
        meta = json.loads(path.read_text())
        meta["created_at"] = "2026-12-19T10:30:00+08:00"
        path.write_text(json.dumps(meta))
        os.utime(path, (1, 1))
    assert payload(await export(service)).is_dir()
    assert all(path.is_file() for path in history)
    assert "export_prune_failed" in warnings


def _seed_legacy_build(root, binary):
    """重现 33b147e 的单入口缓存键：源码匹配，但缓存内容已被改写。"""
    import hashlib

    from services.agent.export.compiler import standalone_scheduler

    entry = "src/main.ts"
    data = (root / entry).read_bytes()
    stat = Path(binary).stat()
    identity = f"{binary}:None:{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ctime_ns}"
    digest = hashlib.sha256(
        (standalone_scheduler() + identity + "\0" + entry + "\0").encode()
        + len(data).to_bytes(8, "big") + data
    )
    directory = root / "build" / "0123456789abcdef"
    directory.mkdir(parents=True)
    (directory / "meta.json").write_text(json.dumps({
        "source_hash": digest.hexdigest(), "entry": entry, "compile_hash": directory.name,
        "target": "esm-es2022-neutral-graph-v1", "modules": [], "inputs": [entry],
    }))
    (directory / "main.js").write_text('console.log("stale");')


async def test_export_ignores_stale_build(make_exporter, tmp_path, binary):
    root = tmp_path / "single"
    entry = root / "src/main.ts"
    entry.parent.mkdir(parents=True)
    entry.write_text('console.log("current");')
    _seed_legacy_build(root, binary)

    def build_files():
        return {p: p.read_bytes() for p in (root / "build").rglob("*") if p.is_file()}

    before = build_files()
    service = make_exporter(root=root, esbuild_path=binary, keep_exports=1)
    for mode in ("runtime", "runtime", "dev", "runtime"):
        if mode == "dev":
            service = make_exporter(root=root, esbuild_path=binary, keep_exports=1)
        result = await export(service, mode)
        output = payload(result)
        script = next(output.rglob("main.js" if mode == "runtime" else "main.ts"))
        content = script.read_text()
        assert '"current"' in content and "stale" not in content
        assert build_files() == before

    entry.write_text("const broken = ;")
    assert (await export(service)).reason == ExportErrorCode.COMPILE_FAILED
    assert list(service.output_root.iterdir()) == [output.parent]
    assert build_files() == before


async def test_failed_export_leaves_history_and_legacy_build(
    make_exporter, workspace_root, monkeypatch,
):
    service = make_exporter(keep_exports=1)
    previous = await export(service)
    old = payload(previous)
    legacy = workspace_root / "build" / previous.compile_hash / "main.js"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"legacy")
    sibling = service.output_root.parent / str(uuid4()) / previous.export_id
    sibling.mkdir(parents=True)
    limited = make_exporter(keep_exports=1, max_export_bytes=1)
    monkeypatch.setattr(limited, "_prune", lambda *_: pytest.fail("失败导出不应清理历史"))
    assert (await export(limited)).reason == ExportErrorCode.SIZE_EXCEEDED
    assert legacy.read_bytes() == b"legacy" and next(old.rglob("main.js")).is_file()
    assert payload(await export(service)).is_dir()
    assert sibling.is_dir() and not old.exists()


async def test_cancel_waits_for_snapshot(make_exporter, workspace_root):
    loop = asyncio.get_running_loop()
    copying = asyncio.Event()
    release = threading.Event()
    closed = threading.Event()

    @contextmanager
    def snapshot(draft, *, publish, check):
        loop.call_soon_threadsafe(copying.set)
        assert release.wait(5)
        try:
            yield workspace_root
        finally:
            closed.set()

    service = make_exporter(snapshot=snapshot)
    task = asyncio.create_task(export(service))
    await asyncio.wait_for(copying.wait(), 3)
    task.cancel()
    await asyncio.sleep(0)
    assert not closed.is_set()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed.is_set() and not list(service.output_root.glob("*"))


def execute_marker(code: str) -> str:
    return subprocess.run(
        ["node", "--input-type=module"], input=code, capture_output=True,
        text=True, check=True, timeout=10,
    ).stdout.strip()


async def test_entry_graph_agrees(make_exporter, workspace_root, binary):
    src = workspace_root / "src"
    entry = src / "main.ts"
    entry.write_text('import { x } from "./helper.js"; console.log(x);')
    js = src / "helper.js"
    ts = src / "helper.ts"
    js.write_text('export const x = "from-JS";')
    ts.write_text('export const x = "from-TS";')
    old = workspace_root / "players/Zed/old.d.ts"
    old.parent.mkdir(parents=True)
    old.write_text("declare const old: ;")
    runtime = build_workspace(Settings.model_validate({"agent": {"workspace": {
        "enabled": True, "root_dir": str(workspace_root), "export": {"esbuild_path": binary},
    }}}))
    assert runtime is not None
    runtime.ensure_root()
    service = make_exporter(esbuild_path=binary)

    async def markers():
        checked = await runtime.compile_execution_target()
        assert checked.code, checked
        pack = payload(await export(service))
        project = next(payload(await export(service, "dev")).iterdir())
        detached = workspace_root.rename(workspace_root.with_name("removed"))
        try:
            return (
                execute_marker(checked.code),
                execute_marker(next(pack.glob("behavior_packs/*/scripts/main.js")).read_text()),
                execute_marker(build_dev(project)),
            )
        finally:
            detached.rename(workspace_root)

    assert await markers() == ("from-JS",) * 3
    nested = src / "nested"
    nested.mkdir()
    (nested / "index.ts").write_text(
        'export { x as fromJS } from "../helper.js"; export { x as fromTS } from "../helper";'
    )
    (nested / "helper.ts").write_text('export const x = "wrong-directory";')
    entry.write_text('import { fromJS, fromTS } from "./nested"; console.log(fromJS, fromTS);')
    assert await markers() == ("from-JS from-TS",) * 3
    entry.write_text('import { x } from "./helper.js"; console.log(x);')
    js.rename(src / "unused.js")
    assert await markers() == ("from-TS",) * 3
    ts.unlink()
    assert (await runtime.compile_execution_target()).code is None
    for mode in ("runtime", "dev"):
        outcome = await export(service, mode)
        assert outcome.reason == ExportErrorCode.COMPILE_FAILED
        assert "./helper.js" in outcome.message


async def test_dev_type_closure_and_missing_type(make_exporter, workspace_root, binary):
    src = workspace_root / "src"
    (src / "main.ts").write_text(
        '/// <reference path="./ambient.d.ts" />\n'
        'import type { Title } from "./types";\n'
        'const title: Title = "ready"; console.log(title);'
    )
    (src / "ambient.d.ts").write_text('/// <reference path="./base.d.ts" />\n')
    (src / "base.d.ts").write_text("type Base = string;")
    (src / "types.ts").write_text('import type {Text} from "./schema"; export type Title = Text;')
    (src / "schema.d.ts").write_text(
        'import type { ModalFormData } from "@minecraft/server-ui";'
        'export type Text = Base | ModalFormData;'
    )
    (src / "old.ts").write_text('import "@minecraft/agent";')
    service = make_exporter(esbuild_path=binary)
    outcome = await export(service, "dev")
    project = next(payload(outcome).iterdir())
    assert not (project / "agent.ts").exists()
    assert "@minecraft/server-ui" not in versions(outcome)
    assert "@minecraft/server-ui" in json.loads((project / "package.json").read_text())["devDependencies"]
    assert sorted(p.name for p in (project / "scripts/src").iterdir()) == [
        "ambient.d.ts", "base.d.ts", "main.ts", "schema.d.ts", "types.ts",
    ]
    source_only = await export(make_exporter(esbuild_path="missing-esbuild"), "dev")
    assert "@minecraft/server-ui" not in versions(source_only)
    assert not next(payload(source_only).iterdir()).joinpath("scripts/src/old.ts").exists()
    (src / "schema.d.ts").unlink()
    missing = await export(service, "dev")
    assert missing.reason == ExportErrorCode.COMPILE_FAILED
    assert "src/types.ts" in missing.message and "./schema" in missing.message
    workspace_root.rename(workspace_root.with_name("removed"))
    assert execute_marker(build_dev(project)) == "ready"
    (project / "scripts/src/base.d.ts").write_text("type Base = ;")
    broken = subprocess.run(
        ["npm", "run", "build"], cwd=project, capture_output=True, text=True, timeout=90,
    )
    assert broken.returncode and "base.d.ts" in broken.stdout + broken.stderr
    assert "TS1110" in broken.stdout + broken.stderr


async def test_scheduler_hash_and_dev_recovery(make_exporter, workspace_root, binary, monkeypatch):
    (workspace_root / "src/main.ts").write_text(
        'import { ctx } from "@minecraft/agent"; ctx.every("clock", 20, () => console.log("tick"));'
    )
    service = make_exporter(esbuild_path=binary)
    runtime = await export(service)
    script = next(payload(runtime).glob("behavior_packs/*/scripts/main.js")).read_text()
    assert "mcbe-export-" not in script and "tick" in script
    dev = await export(service, "dev")
    assert dev.ok and runtime.compile_hash == dev.compile_hash
    assert next(payload(dev).glob("*/agent.ts")).is_file()

    monkeypatch.setattr("services.agent.export.compiler._type_parser", lambda: None)
    service = make_exporter(esbuild_path="missing-esbuild")
    rescue = await export(service, "dev")
    assert rescue.ok and not rescue.compile_hash
    assert any("未裁剪" in item for item in rescue.warnings)
    assert next(payload(rescue).glob("*/scripts/src/util.ts")).is_file()


@pytest.mark.parametrize("types_first", [True, False])
async def test_type_and_value_same_specifier(make_exporter, workspace_root, binary, types_first):
    src = workspace_root / "src"
    # 编译器不能让 package.json 裁掉初始化。普通 JSON 作为数据仍可引用。
    (workspace_root / "package.json").write_text('{"sideEffects":false}')
    (src / "package.json").write_text('{"sideEffects":false}')
    (src / "init.ts").write_text('console.log("init");')
    (src / "a.ts").write_text('export type T = string; export const x = 42;')
    helper = src / "a.js"
    helper.write_text('export const x = "from-JS";')
    value = 'import { x } from "./a.js";'
    types = 'import type { T } from "./a.js";'
    (src / "main.ts").write_text(
        'import "./init";' + (types + value if types_first else value + types)
        + 'const y: T = x; console.log(y);'
    )
    runtime = build_workspace(Settings.model_validate({"agent": {"workspace": {
        "enabled": True, "root_dir": str(workspace_root), "export": {"esbuild_path": binary},
    }}}))
    assert runtime is not None
    runtime.ensure_root()
    service = make_exporter(esbuild_path=binary)
    checked = await runtime.compile_execution_target()
    assert checked.code, checked
    pack = payload(await export(service))
    project = next(payload(await export(service, "dev")).iterdir())
    assert not list((project / "scripts").rglob("package.json"))
    assert (project / "scripts/src/a.ts").is_file()
    assert (project / "scripts/src/a.js").is_file()

    helper.write_text('export const x = 42;')
    failed = await runtime.compile_execution_target()
    assert failed.reason == "SAPI_TYPE_ERROR" and failed.diagnostics[0]["code"] == "TS2322"
    workspace_root.rename(workspace_root.with_name("removed"))
    assert execute_marker(checked.code) == "init\nfrom-JS"
    assert execute_marker(next(pack.glob("behavior_packs/*/scripts/main.js")).read_text()) == "init\nfrom-JS"
    assert execute_marker(build_dev(project)) == "init\nfrom-JS"


async def test_explicit_entry_exports_only_runtime_and_type_closure(
    make_exporter, workspace_root, binary, monkeypatch,
):
    entry = "players/A/snake.ts"
    game = workspace_root / entry
    game.parent.mkdir(parents=True)
    game.write_text(
        'import type {Label} from "../../types"; import {name} from "../../shared"; '
        'const title: Label = name; console.log(title);'
    )
    (workspace_root / "types.ts").write_text("export type Label = string;")
    shared = workspace_root / "shared.ts"
    shared.write_text('export const name = "snake";')
    main = workspace_root / "src/main.ts"
    main.write_text('import "../players/A/snake"; console.log("reflex");')
    (workspace_root / "broken.ts").write_text("const broken: = ;")
    service = make_exporter(esbuild_path=binary)
    args = {"connection_id": uuid4(), "player_name": "Alex", "allows": lambda *nodes: True, "entry": entry}
    runtime = await service.export(**args)
    assert execute_marker(read_mcaddon_script(runtime)) == "snake"
    assert execute_marker(read_mcaddon_script(await export(service))) == "snake\nreflex"
    dev = await service.export(**args, mode="dev")
    [project] = payload(dev).iterdir()
    scripts = project / "scripts"
    assert {p.relative_to(scripts).as_posix() for p in scripts.rglob("*.ts")} == {
        entry, "shared.ts", "types.ts",
    }
    assert execute_marker(build_dev(project)) == "snake"
    source_only = make_exporter(esbuild_path="missing-esbuild")
    source = await source_only.export(**args, mode="dev")
    assert source.ok and source.warnings and not source.compile_hash
    assert not next(payload(source).iterdir()).joinpath("scripts/src/main.ts").exists()
    shared.unlink()
    for mode in ("dev", "runtime"):
        failure = await service.export(**args, mode=mode)
        assert failure.reason == ExportErrorCode.COMPILE_FAILED
        assert failure.diagnostics[0].file == entry
    monkeypatch.setattr("services.agent.export.compiler._type_parser", lambda: None)
    unavailable = await source_only.export(**args, mode="dev")
    assert unavailable.reason == ExportErrorCode.COMPILE_FAILED
    assert not list(service.output_root.glob(".tmp-*"))
