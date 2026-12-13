const ts = require('./node_modules/typescript');
const { values } = require('./compiler.cjs');
const path = require('node:path').posix;

// 只比较解析后的调用声明；同名本地方法、注释和嵌套回调不是此 try 的替代调度。
function scheduleCall(block, checker, file, name) {
  function find(node) {
    if (ts.isFunctionLike(node)) return;
    if (ts.isCallExpression(node)) {
      const decl = checker.getResolvedSignature(node)?.declaration;
      if (decl?.getSourceFile().fileName === file && (decl.name ?? decl.parent.name)?.getText() === name) return node;
    }
    return ts.forEachChild(node, find);
  }
  return find(block);
}
function inspect(file, checker, imports, report, wrapped) {
  const offset = wrapped?.offset ?? 0;
  function issue(node, code, message, extra, severity) {
    report(file, node.getStart(file), code, message, extra, severity);
  }
  function moduleImport(node) {
    const spec = node.moduleSpecifier;
    if (!spec || !ts.isStringLiteral(spec)) return;
    const name = spec.text;
    if (/^\.\.?\//.test(name) && !name.includes('\\') &&
        path.resolve(path.dirname(file.fileName), name).startsWith('/src/')) return;
    if (!values.has(name)) {
      issue(spec, name.startsWith('@minecraft/') ? 'UNSUPPORTED_SAPI_MODULE' : 'THIRD_PARTY_IMPORT',
        '仅支持工程内相对路径、@minecraft/server、server-ui 和 agent。');
      return;
    }
    const clause = node.importClause;
    const names = clause?.namedBindings ?? node.exportClause;
    if (clause?.name || names && !ts.isNamedImports(names) && !ts.isNamedExports(names)) {
      issue(spec, 'UNSUPPORTED_SAPI_IMPORT', '请使用具名导入。');
      return;
    }
    const exports = imports[name] ??= [];
    if (clause?.isTypeOnly || node.isTypeOnly) return;
    if (!names && ts.isExportDeclaration(node)) exports.push(...values.get(name));
    for (const item of names?.elements ?? []) {
      const key = (item.propertyName ?? item.name).text;
      if (!item.isTypeOnly && values.get(name).includes(key) && !exports.includes(key)) exports.push(key);
    }
  }
  const directive = file.commentDirectives?.[0]?.range ?? (file.checkJsDirective?.enabled === false && file.checkJsDirective);
  if (directive || file.referencedFiles.length || file.typeReferenceDirectives.length || file.libReferenceDirectives.length || file.hasNoDefaultLib) {
    report(file, directive?.pos ?? 0, 'TYPECHECK_DIRECTIVE', '请移除压错指令或外部声明引用。');
  }
  function visit(node) {
    if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) moduleImport(node);
    if (ts.isModuleDeclaration(node) && (ts.isStringLiteral(node.name) || node.flags & ts.NodeFlags.GlobalAugmentation) ||
        ts.isImportEqualsDeclaration(node) || ts.isCallExpression(node) &&
        (node.expression.kind === ts.SyntaxKind.ImportKeyword || ts.isIdentifier(node.expression) && node.expression.text === 'require' && !checker.getSymbolAtLocation(node.expression))) {
      issue(node, 'UNSUPPORTED_SAPI_IMPORT', '不支持环境声明、动态加载或 require。');
    }
    if (ts.isTryStatement(node) && node.catchClause) {
      const managed = scheduleCall(node.tryBlock, checker, '/node_modules/scheduler.d.ts', 'every');
      const block = node.catchClause.block;
      if (managed) {
        const fallback = scheduleCall(block, checker, '/node_modules/@minecraft/server/index.d.ts', 'runInterval');
        if (fallback) {
          const loc = file.getLineAndCharacterOfPosition(managed.getStart());
          issue(fallback, 'UNMANAGED_SCHEDULE_FALLBACK', '受管调度失败后请报告原错误，不要改用 system.runInterval。',
            { related: { line: loc.line + 1 - offset, column: loc.character + 1 } });
        }
      }
      if (!block.statements.length) issue(block, 'SWALLOWED_ERROR', '空 catch 会丢失错误原因。', {}, 'warning');
    }
    if (ts.isElementAccessExpression(node) && checker.getTypeAtLocation(node).flags & ts.TypeFlags.Any) {
      const key = checker.getTypeAtLocation(node.argumentExpression);
      const receiver = checker.getTypeAtLocation(node.expression);
      if (key.isStringLiteral() && receiver.symbol?.declarations?.some(d => d.getSourceFile().fileName.startsWith('/node_modules/')) &&
          !checker.getPropertyOfType(receiver, key.value) && !checker.getIndexTypeOfType(receiver, ts.IndexKind.String)) {
        issue(node.argumentExpression, 'SAPI_UNKNOWN_MEMBER', `${checker.typeToString(receiver)} 上不存在 ${key.value}。`);
      } else if (!(key.flags & ts.TypeFlags.Literal)) {
        issue(node, 'DYNAMIC_INDEX', '动态键无法静态确认，请核对运行时成员。', {}, 'warning');
      }
    } else if (node.kind === ts.SyntaxKind.AnyKeyword || ts.isParameter(node) && !node.type &&
        file.getLineAndCharacterOfPosition(node.getStart()).line >= offset && checker.getTypeAtLocation(node).flags & ts.TypeFlags.Any) {
      issue(node, 'UNCHECKED_TYPE', '此处为 any，无法确认其成员。', {}, 'warning');
    }
    ts.forEachChild(node, visit);
  }
  visit(file);
}
module.exports = { inspect };
