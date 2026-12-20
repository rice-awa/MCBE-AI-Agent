const fs = require('node:fs');
const path = require('node:path');

// TS 只看 /src/ 虚拟树。快照已排除符号链接；不能把文件系统路径交给 TS 的默认 Host。
class InputLimit extends Error {}

function snapshotFiles(directory, suffixes, budget = Infinity) {
  const root = fs.realpathSync(directory);
  const files = new Map();
  function candidate(file) {
    if (!file.startsWith('/src/') || file.includes('\\') || file.includes(':')) return;
    const relative = file.slice(5);
    if (!suffixes.includes(path.extname(relative)) ||
        relative.split('/').some(p => ['', '..', 'node_modules', 'build', '.git'].includes(p))) return;
    const name = path.join(root, relative);
    const stat = fs.statSync(name, {throwIfNoEntry: false});
    if (stat?.isFile() && fs.realpathSync(name) === name) return {name, size: stat.size};
  }
  return {
    has: file => files.has(file) || !!candidate(file),
    get(file) {
      if (files.has(file)) return files.get(file);
      const source = candidate(file);
      if (!source) return;
      budget -= source.size;
      if (budget < 0) throw new InputLimit();
      const text = fs.readFileSync(source.name, 'utf8');
      files.set(file, text);
      return text;
    },
  };
}

module.exports = {snapshotFiles, InputLimit};
