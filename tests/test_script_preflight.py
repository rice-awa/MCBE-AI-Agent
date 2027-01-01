"""真实锁定 TypeScript / SAPI 声明的入口集成回归。"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from services.agent.script_preflight import check_js

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests/fixtures/script_runtime'
CHECKER = ROOT / 'services/agent/preflight/checker.cjs'


def inspect(requests: list[dict[str, object]]) -> list[dict[str, object]]:
    node = ROOT / 'services/agent/preflight/node_modules/node'
    if not node.is_file():
        node = Path(shutil.which('node') or '')
    if not node.is_file():
        pytest.skip('请先运行 python services/agent/preflight/prepare.py')
    result = subprocess.run(
        [str(node), str(CHECKER)], input=''.join(json.dumps(r) + '\n' for r in requests),
        text=True, capture_output=True, check=True, cwd=CHECKER.parent, timeout=60,
    )
    return [json.loads(line) for line in result.stdout.splitlines()]


def test_real_26_and_35_workspace_versions() -> None:
    requests = []
    for version in range(1, 5):
        entry_name = {1: 'v1-main.ts', 2: 'main.ts', 3: 'v3-main.ts', 4: 'v3-main.ts'}[version]
        files = {
            'src/main.ts': (FIXTURES / entry_name).read_text('utf-8'),
            'src/court.ts': (FIXTURES / 'court.ts').read_text('utf-8'),
            'src/pong.ts': (FIXTURES / ('pong.ts' if version < 3 else 'v3-pong.ts')).read_text('utf-8'),
        }
        if version == 4:
            # 已修订版由独立夹具 main 导入替换，保留入口/依赖结构。
            files['src/pong.ts'] = files['src/pong.ts'].replace('world.getPlayer(', 'world.getPlayers().find(p => p.name === ')
        requests.append({'id': str(version), 'kind': 'workspace', 'entry': 'src/main.ts', 'files': files})
    results = inspect(requests)
    for result in results[:3]:
        error = next(d for d in result['diagnostics'] if d['code'] == 'TS2551')
        assert (error['file'], error['line'], error['column']) == ('src/pong.ts', 58, 30)
        assert result['reason'] == 'SAPI_TYPE_ERROR'
    assert not any(d['code'] == 'TS2551' for d in results[3]['diagnostics'])
    assert results[3]['reason'] == 'UNMANAGED_SCHEDULE_FALLBACK'


def test_dynamic_entry_bindings_and_known_literal_members() -> None:
    requests = [
        {'id': 'dimension', 'kind': 'js', 'mode': 'function', 'grants': [], 'code': 'world.getDimension(7)'},
        {'id': 'literal-index', 'kind': 'js', 'mode': 'function', 'grants': [], 'code': 'world["getPlayer"]("a")'},
        {'id': 'handler-field', 'kind': 'js', 'mode': 'function', 'grants': [], 'code': 'return __ev.player.name', 'signal': 'world.afterEvents.itemUse'},
        {'id': 'handler-ui', 'kind': 'js', 'mode': 'function', 'grants': [], 'code': 'new ActionFormData()', 'signal': 'world.afterEvents.itemUse'},
        {'id': 'handler-shadow', 'kind': 'js', 'mode': 'function', 'grants': [], 'code': 'const ctx = 1', 'signal': 'world.afterEvents.itemUse'},
        {'id': 'local-method', 'kind': 'js', 'mode': 'function', 'grants': [], 'code': 'const own={getPlayer(){return 1}}; own.getPlayer()'},
        {'id': 'valid', 'kind': 'js', 'mode': 'function', 'grants': [], 'code': 'return await Promise.resolve(world.getPlayers())'},
    ]
    requests.append({'id': '26-event', 'kind': 'js', 'mode': 'function', 'grants': [], 'signal': 'world.afterEvents.itemUse', 'code': (FIXTURES / 't8.js').read_text('utf-8')})
    results = {item['id']: item for item in inspect(requests)}
    assert any(d['code'] == 'TS2345' for d in results['dimension']['diagnostics'])
    assert results['literal-index']['reason'] == 'SAPI_UNKNOWN_MEMBER'
    assert any(d['code'] == 'TS2339' for d in results['handler-field']['diagnostics'])
    assert any(d['code'] == 'TS2304' for d in results['handler-ui']['diagnostics'])
    assert results['handler-shadow']['diagnostics'][0]['line'] == 1
    assert results['local-method'].get('reason') is None
    assert results['valid'].get('reason') is None
    assert results['26-event'].get('reason') is None


def test_any_parameters_do_not_crowd_out_actionable_diagnostics() -> None:
    functions = ''.join(f'function f{i}(x) {{ return x; }}\n' for i in range(25))
    js, workspace = inspect([
        {'id': 'js', 'kind': 'js', 'mode': 'function', 'grants': [],
         'code': functions + 'try { ctx.log(1); } catch {}'},
        {'id': 'ts', 'kind': 'workspace', 'entry': 'main.ts',
         'files': {'main.ts': 'function f(x: any) { return x; }'}},
    ])
    assert [d['code'] for d in js['diagnostics']] == ['SWALLOWED_ERROR']
    assert not js['truncated']
    assert not workspace['diagnostics']


def test_skill_event_examples() -> None:
    skill = (ROOT / "skills/dynamic-js/SKILL.md").read_text("utf-8")
    actor = skill.split("`beforeEvents.itemUse`", 1)[1].split("`", 2)[1]
    requests: list[dict[str, object]] = [
        {"id": "item", "kind": "js", "mode": "function", "grants": [],
         "signal": "world.beforeEvents.itemUse",
         "code": f'if ({actor}.name === "OWNER_NAME" && __ev.itemStack) __ev.cancel = true;'},
    ]
    for signal in ("world.beforeEvents.playerBreakBlock", "system.afterEvents.scriptEventReceive"):
        example = skill.split(f"`{signal}`", 1)[1].split("```js\n", 1)[1].split("```", 1)[0]
        requests.append({"id": signal, "kind": "js", "mode": "function", "grants": [],
                         "signal": signal, "code": example})
    results = inspect(requests)
    assert [result["id"] for result in results] == [request["id"] for request in requests]
    for result in results:
        assert not result.get("reason"), result["diagnostics"]
    assert skill.count("`world.beforeEvents.playerBreakBlock`") == 1


def test_before_events_signal_validation_and_field_inference() -> None:
    requests = [
        {
            'id': 'valid-break',
            'kind': 'js',
            'mode': 'function',
            'grants': [],
            'signal': 'world.beforeEvents.playerBreakBlock',
            'code': 'if (__ev.player && __ev.player.name === "rice") __ev.cancel = true;',
        },
        {
            'id': 'valid-item',
            'kind': 'js',
            'mode': 'function',
            'grants': [],
            'signal': 'world.beforeEvents.itemUse',
            'code': 'if (__ev.source && __ev.source.name === "rice") __ev.cancel = true;',
        },
        {
            'id': 'wrong-field',
            'kind': 'js',
            'mode': 'function',
            'grants': [],
            'signal': 'world.beforeEvents.playerBreakBlock',
            'code': 'return __ev.noSuchField;',
        },
        {
            'id': 'missing-event',
            'kind': 'js',
            'mode': 'function',
            'grants': [],
            'signal': 'world.beforeEvents.doesNotExist',
            'code': 'return __ev;',
        },
        {
            'id': 'system-before',
            'kind': 'js',
            'mode': 'function',
            'grants': [],
            'signal': 'system.beforeEvents.startup',
            'code': 'return __ev;',
        },
        {
            'id': 'malformed',
            'kind': 'js',
            'mode': 'function',
            'grants': [],
            'signal': 'world.beforeEvents.item-use',
            'code': 'return __ev;',
        },
        {
            'id': 'after-regression',
            'kind': 'js',
            'mode': 'function',
            'grants': [],
            'signal': 'world.afterEvents.itemUse',
            'code': 'if (__ev.source && __ev.source.name === "rice") ctx.log(__ev.itemStack);',
        },
    ]
    results = {item['id']: item for item in inspect(requests)}
    assert results['valid-break'].get('reason') is None
    assert results['valid-break']['diagnostics'] == []
    assert results['valid-item'].get('reason') is None
    assert results['valid-item']['diagnostics'] == []
    assert results['wrong-field']['reason'] == 'SAPI_TYPE_ERROR'
    assert any(d['code'] == 'TS2339' for d in results['wrong-field']['diagnostics'])
    assert results['missing-event']['reason'] == 'UNKNOWN_SIGNAL'
    assert results['missing-event']['diagnostics'][0]['code'] == 'UNKNOWN_SIGNAL'
    assert results['system-before']['reason'] == 'BEFORE_EVENTS_UNSUPPORTED'
    assert 'world.beforeEvents' in results['system-before']['diagnostics'][0]['message']
    assert results['malformed']['reason'] == 'UNKNOWN_SIGNAL'
    assert results['after-regression'].get('reason') is None


def test_checker_resets_loop_bound_process_between_event_loops() -> None:
    async def check() -> dict[str, object]:
        return await check_js('world.getPlayers()')

    first = asyncio.run(check())
    second = asyncio.run(check())
    assert first['typecheck_status'] == second['typecheck_status'] == 'passed'


def test_block_pairs_keep_inference_errors_and_real_string_errors_distinct() -> None:
    setup = (
        'const block = dimension.getBlock({x:0,y:64,z:0});\n'
        'if (block) {\n'
        'const type = "minecraft:stone";\n'
    )
    pair = (
        'const tiles = [];\n'
        'tiles.push([block, type]);\n'
        'for (const [b, t] of tiles) {\n'
        '  b.setType(t);\n'
        '  void b.typeId;\n'
        '}\n'
    )
    objects = pair.replace('[block, type]', '{block, type}').replace('[b, t]', '{block:b, type:t}')
    bad = 'type.setType(type);\n'
    requests = [
        {'id': name, 'kind': 'js', 'mode': 'function', 'grants': [], 'code': setup + body + '}'}
        for name, body in [('pair', pair), ('objects', objects), ('bad-js', bad)]
    ]
    module = (
        'import {world, type Block} from "@minecraft/server";\n'
        'const dimension = world.getDimension("overworld");\n'
    )
    for name, body in [
        ('tuple', pair.replace('tiles =', 'tiles: [Block, string][] =')),
        ('typed', objects.replace('tiles =', 'tiles: {block: Block; type: string}[] =')),
        ('bad-ts', bad),
    ]:
        requests.append({'id': name, 'kind': 'workspace', 'entry': 'src/main.ts',
                         'files': {'src/main.ts': module + setup + body + '}'}})
    results = {item['id']: item for item in inspect(requests)}
    for name in ('objects', 'tuple', 'typed'):
        assert not results[name].get('reason'), results[name]['diagnostics']
    for name, file, locations in [
        ('pair', 'execute.js', [(7, 5, 'setType'), (8, 10, 'typeId')]),
        ('bad-js', 'execute.js', [(4, 6, 'setType')]),
        ('bad-ts', 'src/main.ts', [(6, 6, 'setType')]),
    ]:
        assert results[name]['reason'] == 'SAPI_TYPE_ERROR'
        for error, (line, column, member) in zip(results[name]['diagnostics'], locations, strict=True):
            assert (error['file'], error['line'], error['column']) == (file, line, column)
            assert error['code'] == 'TS2339' and member in error['message']
            assert ('string | Block' if name == 'pair' else 'minecraft:stone') in error['message']
