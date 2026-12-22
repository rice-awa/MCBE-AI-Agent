// 与 Host dynamic_js/loops.py 共用 tests/fixtures/dynamic_js_guards.json。
const BOUND = "for 边界不明：请用 let、明确的十进制安全整数和花括号";
const UPDATE = "for 更新不合法：同一计数器须沿比较方向每次加减 1";
const WRITE = "for 计数器可能被写入或重新绑定";
const BUDGET = "for 静态展开超过 256 次，请用 ctx.batch";
const integer = "(-? ?(?:0|[1-9][0-9]{0,15}))";
const headerPattern = new RegExp(`^let ([a-zA-Z_$][a-zA-Z_$0-9]*) = ${integer} ; \\1 (<=?|>=?) ${integer} ; (.+)$`);
const writes = new Set("= += -= *= /= %= **= &= |= ^= <<= >>= >>>= &&= ||= ??= ++ -- of in".split(" "));

function delimiters(words: string[]): number[] {
  const stack: number[] = [];
  const pairs: number[] = [];
  for (let i = 0; i < words.length; i++) {
    const word = words[i];
    if (["(", "[", "{"].includes(word)) stack.push(i);
    else if ([")", "]", "}"].includes(word)) {
      const start = stack.pop();
      if (start === undefined || "([{".indexOf(words[start]) !== ")]}".indexOf(word)) return [];
      pairs[start] = i;
      pairs[i] = start;
    }
  }
  return stack.length ? [] : pairs;
}

function written(words: string[], pairs: number[], start: number, name: string): boolean {
  let last = start;
  for (let i = start + 1; i < pairs[start]; i++) {
    const word = words[i];
    if (word === name) {
      last = i;
      if (["++", "--", "let", "var", "const", "class", "function"].includes(words[i - 1]) || writes.has(words[i + 1]))
        return true;
    }
    // A destructuring or parenthesized assignment target may contain the counter.
    if (
      [")", "]", "}"].includes(word) &&
      pairs[i] < last &&
      (writes.has(words[i + 1]) || ["++", "--"].includes(words[pairs[i] - 1]))
    )
      return true;
  }
  return false;
}

function iterable(words: string[], pairs: number[], begin: number, end: number): boolean {
  let found = false;
  for (let i = begin + 1; i < end; i++) {
    if (words[i] === ";") return false;
    if (words[i] === "of" || words[i] === "in") found = true;
    i = pairs[i] ?? i;
  }
  return found;
}

export function loopError(words: string[], source: string): string | undefined {
  const ambiguous = words.includes("<ambiguous-slash>");
  if (ambiguous && (source.match(/\bfor\b/g)?.length ?? 0) > words.filter((w) => w === "for").length) return BOUND;
  if (!words.includes("for")) return;
  const pairs = delimiters(words);
  let total = 0;
  const stack: { end: number; factor: number | null }[] = [];
  for (let i = 0; i < words.length; i++) {
    while (stack.length && i > stack[stack.length - 1].end) stack.pop();
    // A callback passed to any call may be invoked an unknown number of times.
    if (
      words[i] === "(" &&
      i &&
      pairs[i] !== undefined &&
      ([")", "]", "."].includes(words[i - 1]) || /^[A-Za-z_$0-9\u0080-\uffff]+$/.test(words[i - 1]))
    ) {
      stack.push({ end: pairs[i], factor: null });
    }
    if (words[i] !== "for") continue;
    const begin = words[i + 1] === "await" ? i + 2 : i + 1;
    const end = pairs[begin];
    if (end === undefined || words[begin] !== "(") return BOUND;
    const header = words.slice(begin + 1, end);
    const block = end + 1;
    if (iterable(words, pairs, begin, end)) {
      stack.push({ end: words[block] === "{" ? pairs[block] : words.length, factor: null });
      continue;
    }
    const factor = stack.length ? stack[stack.length - 1].factor : 1;
    if (ambiguous || factor === null || begin !== i + 1 || words[block] !== "{") return BOUND;
    const match = headerPattern.exec(header.join(" "));
    if (!match) return BOUND;
    const [, name, first, op, stop, step] = match;
    const a = Number(first.replace(" ", "")),
      b = Number(stop.replace(" ", ""));
    const sign = op.startsWith("<") ? "+" : "-";
    if (![`${name} ${sign}${sign}`, `${sign}${sign} ${name}`, `${name} ${sign}= 1`].includes(step)) return UPDATE;
    const count = Math.max(0, (sign === "+" ? b - a : a - b) + Number(op.includes("=")));
    if (![a, b, sign === "+" ? a + count : a - count].every(Number.isSafeInteger)) return BOUND;
    const expanded = count * factor;
    total += expanded;
    if (total > 256) return BUDGET;
    if (written(words, pairs, block, name)) return WRITE;
    stack.push({ end: pairs[block], factor: expanded });
  }
}
