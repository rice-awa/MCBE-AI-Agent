// 只读快照，按需补齐 esbuild 擦除的引用。无需 SAPI 声明、预检服务或工作区配置。
const { snapshotFiles } = require('./snapshot.cjs');
const ts = require(process.argv[2]);
const { attachResolver } = require('./resolution.cjs');
const root = '/src/';
const options = {
  target: ts.ScriptTarget.ES2022, types: [], noLib: true, noEmit: true,
  module: ts.ModuleKind.ESNext, moduleResolution: ts.ModuleResolutionKind.Bundler,
  allowJs: true, allowImportingTsExtensions: true, resolveJsonModule: true,
  jsx: ts.JsxEmit.Preserve,
};
const snapshot = snapshotFiles(process.cwd(), JSON.parse(process.argv[4]));
const host = {
  fileExists: snapshot.has,
  readFile: snapshot.get,
  getSourceFile(file) {
    const text = host.readFile(file);
    if (text !== undefined) return ts.createSourceFile(file, text, options.target, true);
  },
  getCurrentDirectory: () => '/', getDefaultLibFileName: () => '',
  getCanonicalFileName: name => name, useCaseSensitiveFileNames: () => true,
  getNewLine: () => '\n', writeFile() {},
};
const modules = new Set(), runtime = new Set(), edges = [];
attachResolver(ts, host, options, root, (from, name, to, typeOnly) => {
  if (name.startsWith('@minecraft/')) {
    modules.add(name);
    if (!typeOnly && name === '@minecraft/server-ui') runtime.add(name);
  }
  if (name.startsWith('./') || name.startsWith('../')) {
    if (!typeOnly || !to) edges.push([from.slice(root.length), name, to?.slice(root.length)]);
  }
});
const program = ts.createProgram([root + process.argv[3]], options, host);
const files = program.getSourceFiles().map(f => f.fileName.slice(root.length));
process.stdout.write(JSON.stringify({files, modules: [...modules], runtime: [...runtime], edges}));
