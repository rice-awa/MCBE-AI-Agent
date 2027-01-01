"""会话 26 / 35 离线回归：只使用脱敏脚本、临时工作区和本地 Addon 构建依赖。"""

from __future__ import annotations

import json
import shutil
import subprocess
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import pytest

from services.agent.workspace_compiler import VERSION

FIXTURES = Path(__file__).parent / 'fixtures/script_runtime'
ADDON = Path(__file__).resolve().parents[1] / 'MCBE-AI-Agent-addon'
MODULES = ADDON / 'node_modules'


@pytest.fixture
def esbuild() -> Path:
    modules = MODULES / '.pnpm' / f'esbuild@{VERSION}' / 'node_modules'
    for binary in (modules / '@esbuild').glob('*/**/esbuild*'):
        if binary.is_file() and binary.name in {'esbuild', 'esbuild.exe'}:
            return binary.resolve()
    pytest.skip('需要安装 Addon 的本地构建依赖')


def write_version(root: Path, version: int, *, fixed: bool = False) -> None:
    """以 v2 为基准；v1 只换入口，v4 只换 v3 的两个函数。"""
    src = root / 'src'
    src.mkdir(parents=True, exist_ok=True)
    entry = {1: 'v1-main.ts', 2: 'main.ts', 3: 'v3-main.ts', 4: 'v3-main.ts'}[version]
    shutil.copyfile(FIXTURES / entry, src / 'main.ts')
    shutil.copyfile(FIXTURES / 'court.ts', src / 'court.ts')
    pong = (FIXTURES / ('pong.ts' if version < 3 else 'v3-pong.ts')).read_text('utf-8')
    if version == 4 or fixed:
        for name, body in json.loads((FIXTURES / 'v4.json').read_text('utf-8')).items():
            if fixed and name != 'owner':
                continue
            start = pong.index(f'function {name}(')
            end = pong.index('\n}', start) + 2
            pong = pong[:start] + body + pong[end:]
    (src / 'pong.ts').write_text(pong, encoding='utf-8')


@pytest.mark.parametrize('mode', ['dev', 'runtime'])
async def test_play_standalone_export(tmp_path: Path, esbuild: Path, make_exporter, mode: str):
    root = tmp_path / 'game'
    write_version(root, 2, fixed=True)
    exporter = make_exporter(root=root, esbuild_path=str(esbuild))
    exporter.ensure_output_root()
    result = await exporter.export(
        connection_id=uuid4(), player_name='Alice', allows=lambda *nodes: True, mode=mode,
    )
    assert result.ok, result
    export = Path(result.export_dir)
    name = json.loads((export / 'export_meta.json').read_text('utf-8'))['pack_name']
    project = export / 'payload'
    if mode == 'dev':
        project /= name
        # 使用 Addon 已安装的同一套构建工具，不联网安装或部署到 Minecraft。
        (project / 'node_modules').symlink_to(MODULES, target_is_directory=True)
        subprocess.run(['npm', 'run', 'mcaddon'], cwd=project, check=True, timeout=60)
    pack = project / 'behavior_packs' / name
    manifest = json.loads((pack / 'manifest.json').read_text('utf-8'))
    assert [d['module_name'] for d in manifest['dependencies'] if 'module_name' in d] == [
        '@minecraft/server',
    ]
    [module] = [m for m in manifest['modules'] if m['type'] == 'script']
    entry = (project / 'dist' if mode == 'dev' else pack) / module['entry']
    if mode == 'dev':
        debug = project / 'dist/debug/main.js.map'
        assert list(project.rglob('*.map')) == [debug]
        assert json.loads(debug.read_text('utf-8'))['file'] == '../scripts/main.js'
        with ZipFile(project / 'dist/packages' / f'{name}.mcaddon') as archive:
            assert not any(path.endswith('.map') for path in archive.namelist())
            for suffix in ('bp', 'rp'):
                with ZipFile(BytesIO(archive.read(f'{name}_{suffix}.mcpack'))) as inner:
                    assert not any(path.endswith('.map') for path in inner.namelist())
                    if suffix == 'bp':
                        assert json.loads(inner.read('manifest.json')) == manifest
                        assert inner.read(module['entry']) == entry.read_bytes()
    else:
        assert not list(project.rglob('*.map'))
    code = entry.read_text('utf-8')
    for forbidden in ('sourceMappingURL', '@minecraft/agent', '__mc.', '__ctx', 'mcbe-ws-sdk'):
        assert forbidden not in code

    # 在工程之外按 ESM 加载真实入口；只提供一个 @minecraft/server 包。
    isolated = tmp_path / 'isolated'
    server = isolated / 'node_modules/@minecraft/server'
    server.mkdir(parents=True)
    (server / 'package.json').write_text('{"exports":"./index.mjs"}', encoding='utf-8')
    mock = shutil.copyfile(FIXTURES / 'standalone.mjs', server / 'index.mjs')
    script = shutil.copyfile(entry, isolated / 'main.mjs')
    subprocess.run(['node', mock, script], cwd=isolated, check=True, timeout=10)


@pytest.mark.asyncio
async def test_two_conversation_replay_preflight_then_gameplay(tmp_path: Path, esbuild: Path) -> None:
    """35 的旧版本由真实 checker 阻止；修正玩家查询后用 Addon runtime 回放。"""
    from services.agent.script_preflight import check_workspace

    artifacts = tmp_path / 'artifacts'
    artifacts.mkdir()
    for version in (1, 2, 3, 4, 'fixed'):
        root = tmp_path / f'v{version}'
        write_version(root, 2 if version == 'fixed' else version, fixed=version == 'fixed')
        report = await check_workspace(root, 'src/main.ts')
        if version in (1, 2, 3):
            assert report['reason'] == 'SAPI_TYPE_ERROR', report
            assert any(d['code'] == 'TS2551' and d['file'] == 'src/pong.ts' for d in report['diagnostics'])
        elif version == 4:
            assert report['reason'] == 'UNMANAGED_SCHEDULE_FALLBACK', report
        else:
            assert report['typecheck_status'] == 'passed', report

        # 用同一锁定 esbuild 构建实际 IIFE；测试中的 Addon eval 接受 IIFE。
        shim = root / '.mcbe-sapi' / 'agent.ts'
        shim.parent.mkdir(parents=True)
        shim.write_text('export const ctx = __ctx;\n', encoding='utf-8')
        (root / '.mcbe-sapi/server.ts').write_text(
            'export const world = __mc.world; export const system = __mc.system; '
            'export const Player = __mc.Player; export const Dimension = __mc.Dimension;\n', encoding='utf-8',
        )
        command = [str(esbuild), 'src/main.ts', '--bundle', '--format=iife', '--platform=neutral',
                   '--target=es2022', '--outfile=artifact.js', '--tsconfig-raw={}',
                   '--alias:@minecraft/agent=./.mcbe-sapi/agent.ts',
                   '--alias:@minecraft/server=./.mcbe-sapi/server.ts']
        subprocess.run(command, cwd=root, check=True)
        (artifacts / f'v{version}.js').write_bytes((root / 'artifact.js').read_bytes())

    env = {**__import__('os').environ, 'MCBE_REPLAY_DIR': str(artifacts)}
    subprocess.run(
        [str(ADDON / 'node_modules/.bin/vitest'), 'run', 'tests/bridge/script-replay.test.ts'],
        cwd=ADDON, env=env, check=True, timeout=30,
    )
