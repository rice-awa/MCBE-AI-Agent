// 仅安装时读取仓库源码。保留推导的 Scheduler.context 返回值，不复制实现或 SDK。
const ts = require('./node_modules/typescript');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../../../MCBE-AI-Agent-addon');
const manifest = require(`${root}/behavior_packs/MCBE-AI-Agent/manifest.json`);
const compat = require('../../../config/templates/addon/compat.json');
const lock = fs.readFileSync(`${root}/pnpm-lock.yaml`, 'utf8');
for (const [name, version] of Object.entries(require('./package.json').dependencies)) {
  if (!lock.includes(`${name}@${version}`)) throw Error(`Addon lock mismatch: ${name}`);
  if (['@minecraft/server', '@minecraft/server-ui'].includes(name) &&
      (compat.minecraft_modules[name] !== version ||
       manifest.dependencies.find(d => d.module_name === name)?.version !== version)) {
    throw Error(`Manifest mismatch: ${name}`);
  }
}
const dir = `${root}/scripts/bridge/capabilities/eval`;
const scheduler = `${dir}/scheduler.ts`;
const program = ts.createProgram([scheduler], {
  target: ts.ScriptTarget.ES2022, types: [], strict: true, declaration: true, emitDeclarationOnly: true,
});
const result = program.emit(program.getSourceFile(scheduler), (_, text) => {
  fs.writeFileSync('node_modules/scheduler.d.ts', text);
});
if (result.emitSkipped || result.diagnostics.length) throw Error('Scheduler declaration emit failed');
const runtime = ts.createSourceFile('runtime.ts', fs.readFileSync(`${dir}/runtime.ts`, 'utf8'), ts.ScriptTarget.ES2022);
const alias = runtime.statements.find(n => ts.isTypeAliasDeclaration(n) && n.name.text === 'EvalContext');
if (!alias?.getText(runtime).includes('TimerOwner["scheduler"]["context"]')) throw Error('Review EvalContext');
fs.writeFileSync('node_modules/context.d.ts', `import type { Scheduler } from './scheduler';
type TimerOwner = { scheduler: Scheduler };
${alias.getText(runtime)}
export declare const ctx: ReturnType<Scheduler['context']>;
`);
