const ts = require('./node_modules/typescript');
const { program, values } = require('./compiler.cjs');
const { inspect } = require('./rules.cjs');
const { snapshotFiles, InputLimit } = require('./snapshot.cjs');

const executeBindings = [...new Set([...values.get('@minecraft/server'), ...values.get('@minecraft/server-ui')])]
  .filter(n => /^[A-Za-z_$][\w$]*$/.test(n) && !['default', 'player', 'dimension', 'ctx'].includes(n));
function wrap({ signal, code, mode, grants }) {
  const server = "import('@minecraft/server')";
  const bindings = signal ? values.get('@minecraft/server') : executeBindings;
  const mc = signal ? `typeof ${server}` : `typeof ${server} & Omit<typeof import('@minecraft/server-ui'), keyof typeof ${server}>`;
  const context = "import('@minecraft/agent').EvalContext";
  const event = signal && `Parameters<Parameters<typeof ${server}.${signal}.subscribe>[0]>[0]`;
  const expr = !signal && mode === 'expr';
  const header = [
    '/**',
    ` * @param {${mc}} __mc`,
    ` * @param {${grants.includes('command') ? context : `Omit<${context}, 'cmd'>`}} __ctx`,
    signal ? ` * @param {${event}} __ev` : ` * @param {{player?: ${server}.Player, dimension?: ${server}.Dimension}} __env`,
    ' */', `function __entry(__mc, __ctx, ${signal ? '__ev' : '__env'}) {`,
    `"use strict"; const {${bindings.join(',')}} = __mc; const ctx = __ctx;`,
  ];
  if (!signal) header.push('const {player,dimension} = __env;', expr ? 'return (' : 'return (async () => {');
  const body = expr ? code.trimEnd().replace(/;+$/, '') : code;
  const tail = signal ? '}' : expr ? ');}' : '})();}';
  return { text: [...header, body, tail].join('\n'), offset: header.length };
}
const SIGNAL_FORMS = 'world.beforeEvents.*、world.afterEvents.* 与 system.afterEvents.*';
function signalIssue(signal) {
  if (!/^(world|system)\.(beforeEvents|afterEvents)\.[a-zA-Z_$][\w$]*$/.test(signal)) {
    return { reason: 'UNKNOWN_SIGNAL', message: `请核对信号名；支持 ${SIGNAL_FORMS}。` };
  }
  if (signal.startsWith('system.beforeEvents.')) {
    return { reason: 'BEFORE_EVENTS_UNSUPPORTED', message: '不支持 system.beforeEvents 订阅；请使用 world.beforeEvents.* 或 afterEvents。' };
  }
  return null;
}
function check(request) {
  const { signal } = request;
  const workspace = request.kind === 'workspace';
  if (signal != null) {
    const issue = signalIssue(signal);
    if (issue) {
      return { reason: issue.reason, diagnostics: [{ file: 'handler.js', line: 1, column: 1, code: issue.reason, message: issue.message }] };
    }
  }
  const root = '/src/';
  const entry = root + (workspace ? request.entry : signal ? 'handler.js' : 'execute.js');
  const wrapped = workspace ? null : wrap(request);
  const files = !workspace ? new Map([[entry, wrapped.text]])
    : request.snapshot ? snapshotFiles(request.snapshot, request.suffixes, request.limit)
    : new Map(Object.entries(request.files).map(([k,v]) => [root + k, v]));
  const edges = [];
  const record = (from, name, to, typeOnly) => {
    if (to && !typeOnly) edges.push([from.slice(root.length), name, to.slice(root.length)]);
  };
  const p = program(files, entry, workspace, false, workspace ? record : undefined);
  if (!p.getSourceFile(entry)) throw Error('Missing entry');
  const checker = p.getTypeChecker();
  const imports = {}, sources = [], diagnostics = [];
  let reason;
  function report(file, pos, code, message, extra = {}, severity = 'error') {
    const loc = file.getLineAndCharacterOfPosition(pos);
    let line = loc.line + 1 - (wrapped?.offset ?? 0), column = loc.character + 1;
    if (line < 1) {
      // 重复声明会同时标记注入位置和真实声明，只报告用户文件中的后者。
      if (["TS2451", "TS2300", "TS2448", "TS2395"].includes(code)) return;
      if (!signal || loc.line !== 3) throw Error('Invalid synthetic binding');
      line = column = 1;
      code = 'UNKNOWN_SIGNAL';
      message = '请核对事件信号名及目标版本。';
    } else if (wrapped) {
      const lines = request.code.split(/\r\n?|\n|\u2028|\u2029/);
      if (line > lines.length) { line = lines.length; column = lines.at(-1).length + 1; }
    }
    if (severity === 'error') reason ??= code.startsWith('TS') ? 'SAPI_TYPE_ERROR' : code;
    diagnostics.push({ file: file.fileName.slice(root.length), line, column, code, severity,
      message: message.replaceAll('/src/', '').slice(0, 480), ...extra });
  }
  const syntax = p.getSyntacticDiagnostics();
  if (workspace && syntax.length) reason = 'COMPILE_FAILED';
  for (const d of [...syntax, ...p.getOptionsDiagnostics(), ...p.getGlobalDiagnostics(), ...p.getSemanticDiagnostics()]) {
    if (!files.has(d.file?.fileName)) throw Error('Invalid compiler environment');
    let message = ts.flattenDiagnosticMessageText(d.messageText, ' ');
    const extra = {};
    if ([2339,2551].includes(d.code)) {
      const node = ts.getTokenAtPosition(d.file, d.start);
      if (ts.isPropertyAccessExpression(node.parent)) {
        const type = checker.getTypeAtLocation(node.parent.expression);
        const hint = node.text.replace(/^(get|set)/, '').toLowerCase();
        const suggestions = type.getProperties().map(s => s.name).filter(n => n.toLowerCase().includes(hint)).slice(0, 5);
        if (suggestions.length) extra.suggestions = suggestions;
        if (node.text === 'getPlayer' && type.symbol?.name === 'World') {
          extra.suggestions = ['getAllPlayers', 'getPlayers'];
          message += ' 两者均返回数组；按 name 查找并处理未找到的情况。';
        }
      }
    }
    message = message.replace(/ Do you need to (install|change).*/, ' 当前入口无此全局变量。');
    report(d.file, d.start ?? 0, `TS${d.code}`, message, extra);
  }
  for (const file of p.getSourceFiles()) {
    if (!files.has(file.fileName)) continue;
    sources.push(file.fileName.slice(root.length));
    inspect(file, checker, imports, report, wrapped);
  }
  diagnostics.sort((a,b) => a.severity.localeCompare(b.severity) || a.file.localeCompare(b.file) || a.line-b.line || a.column-b.column);
  const unique = new Map();
  for (const d of diagnostics) unique.set([d.file,d.line,d.column,d.code].join(':'),d);
  const bounded = [];
  for (const d of unique.values()) {
    if (bounded.length === 20 || Buffer.byteLength(JSON.stringify([...bounded,d])) > 12000) break;
    bounded.push(d);
  }
  return { reason, diagnostics: bounded, truncated: unique.size > bounded.length, imports, sources, edges };
}
if (!process.argv.includes('--verify')) {
  require('node:readline').createInterface({ input: process.stdin }).on('line', line => {
    const request = JSON.parse(line);
    let result;
    try {
      result = check(request);
    } catch (error) {
      if (!(error instanceof InputLimit)) throw error;
      result = { reason: 'TYPECHECK_INPUT_LIMIT', message: '检查输入超过 8 MiB。', diagnostics: [] };
    }
    process.stdout.write(JSON.stringify({ id: request.id, type_profile: require('./package.json').dependencies, ...result }) + '\n');
  });
}
