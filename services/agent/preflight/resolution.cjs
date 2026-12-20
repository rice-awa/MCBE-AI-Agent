// 工作区预检、开发工程依赖收集与独立类型检查共用。TS 默认会把已有的
// ./x.js 也替换成 x.ts；可执行边须与 esbuild 的原文件、扩展名和目录优先级一致。
const path = require('node:path').posix;
const suffixes = ['.tsx', '.ts', '.jsx', '.js', '.json'];

function attachResolver(ts, host, options, root, record) {
  host.resolveModuleNameLiterals = (literals, importer) => literals.map(literal => {
    const name = literal.text;
    const standard = () => ts.resolveModuleName(name, importer, options, host);
    if (!importer.startsWith(root)) return standard();
    const parent = literal.parent;
    const clause = parent?.importClause;
    const bindings = clause?.namedBindings ?? parent?.exportClause;
    const typeOnly = parent?.isTypeOnly || clause?.isTypeOnly || parent?.getSourceFile()?.isDeclarationFile ||
      (parent && ts.isLiteralTypeNode(parent)) ||
      (!clause?.name && bindings?.elements?.length && bindings.elements.every(e => e.isTypeOnly));
    if (!name.startsWith('./') && !name.startsWith('../')) {
      record?.(importer, name, undefined, typeOnly);
      return standard();
    }
    const file = path.join(path.dirname(importer), name);
    if (!typeOnly) {
      for (const candidate of [file, ...suffixes.map(s => file + s), ...suffixes.map(s => file + '/index' + s)]) {
        if (!host.fileExists(candidate)) continue;
        record?.(importer, name, candidate);
        return {resolvedModule: {resolvedFileName: candidate, extension: path.extname(candidate)}};
      }
    }
    // 包括仅有 .ts 时的 .js 替换、声明和 import type。
    const result = standard();
    record?.(importer, name, result.resolvedModule?.resolvedFileName);
    return result;
  });
}

module.exports = { attachResolver };
