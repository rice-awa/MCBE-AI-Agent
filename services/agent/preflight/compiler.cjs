// 固定声明闭包在启动时载入；CompilerHost 只读取固定声明和本次 /src/ 虚拟树。
const fs = require('node:fs');
const ts = require('./node_modules/typescript');
const dependencies = require('./package.json').dependencies;
const declarations = new Map();
const library = '/node_modules/typescript/lib';
const modules = ['/node_modules/context.d.ts'];
for (const [name, version] of Object.entries(dependencies)) {
  const base = `/node_modules/${name}`;
  if (require(`.${base}/package.json`).version !== version) throw Error(`Version mismatch: ${name}`);
  if (name !== 'typescript') modules.push(`${base}${name.endsWith('vanilla-data') ? '/lib' : ''}/index.d.ts`);
}
function load(file) {
  const text = fs.readFileSync(__dirname + file, 'utf8');
  if (!text.trim()) throw Error(`Empty declaration: ${file}`);
  declarations.set(file, ts.createSourceFile(file, text, ts.ScriptTarget.ES2022, true));
}
for (const file of modules) load(file);
load('/node_modules/scheduler.d.ts');
for (const dir of [library, '/node_modules/@minecraft/vanilla-data/lib']) {
  for (const file of fs.readdirSync(__dirname + dir)) {
    if (file.endsWith('.d.ts') && (dir !== library || /^lib\.(es|decorators)/.test(file))) load(`${dir}/${file}`);
  }
}
declarations.set('/console.d.ts', ts.createSourceFile('/console.d.ts',
  'declare const console: Record<"log"|"warn"|"error"|"info"|"debug", (...args: unknown[]) => void>;',
  ts.ScriptTarget.ES2022, true));
function program(files, entry, strict, verify = false, record) {
  const options = {
    target: ts.ScriptTarget.ES2022, types: [], lib: ['lib.es2022.d.ts'],
    module: ts.ModuleKind.ESNext, moduleResolution: ts.ModuleResolutionKind.Bundler,
    strictNullChecks: strict, strictFunctionTypes: true, skipLibCheck: !verify,
    allowJs: true, checkJs: true, noEmit: true, allowImportingTsExtensions: true,
    paths: { '@minecraft/agent': ['/node_modules/context.d.ts'], '@minecraft/server': ['/node_modules/@minecraft/server/index.d.ts'], '@minecraft/server-ui': ['/node_modules/@minecraft/server-ui/index.d.ts'], '@minecraft/vanilla-data': ['/node_modules/@minecraft/vanilla-data/lib/index.d.ts'], '@minecraft/common': ['/node_modules/@minecraft/common/index.d.ts'] },
  };
  const host = {
    getSourceFile: file => declarations.get(file) ?? (files.has(file)
      ? ts.createSourceFile(file, files.get(file), options.target, true) : undefined),
    fileExists: file => declarations.has(file) || files.has(file),
    readFile: file => declarations.get(file)?.text ?? files.get(file),
    getDefaultLibFileName: () => `${library}/lib.es2022.d.ts`,
    getCanonicalFileName: name => name, getCurrentDirectory: () => '/',
    useCaseSensitiveFileNames: () => true, getNewLine: () => '\n', writeFile() {},
  };
  if (record) require('./resolution.cjs').attachResolver(ts, host, options, '/src/', record);
  return ts.createProgram([...modules, '/console.d.ts', ...(entry ? [entry] : [])], options, host);
}
// 验收完整声明后记录完整性；启动时拒绝缺损或被同版本错误声明替换的安装。
const verify = process.argv.includes('--verify');
const integrity = require('node:crypto').createHash('sha384');
for (const [name, source] of [...declarations].sort(([a], [b]) => a.localeCompare(b, 'en'))) {
  integrity.update(name).update(source.text);
}
const fingerprint = integrity.digest('hex');
const marker = __dirname + '/node_modules/.verified';
if (!verify && fs.readFileSync(marker, 'utf8') !== fingerprint) throw Error('Declaration mismatch');
const base = program(new Map(), null, true, verify);
const errors = ts.getPreEmitDiagnostics(base);
if (errors.length) throw Error(errors.slice(0, 4).map(d => `${d.file?.fileName}:${d.code} ${ts.flattenDiagnosticMessageText(d.messageText, ' ')}`));
if (verify) fs.writeFileSync(marker, fingerprint);
const values = new Map();
for (const name of ['server', 'server-ui']) {
  const checker = base.getTypeChecker();
  const source = base.getSourceFile(`/node_modules/@minecraft/${name}/index.d.ts`);
  const symbols = checker.getExportsOfModule(checker.getSymbolAtLocation(source));
  values.set(`@minecraft/${name}`, symbols.filter(s => s.flags & ts.SymbolFlags.Value).map(s => s.name));
}
values.set('@minecraft/agent', ['ctx']);
module.exports = { program, values };
