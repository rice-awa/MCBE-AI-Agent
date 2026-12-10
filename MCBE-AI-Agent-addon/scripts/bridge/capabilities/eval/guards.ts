import rulesSource from "./guards.rules.json";

type GuardRules = {
  banned_keywords: string[];
  banned_identifiers: string[];
  c_style_for: boolean;
};

export type GuardResult = { ok: true } | { ok: false; message: string };

const rules = rulesSource as GuardRules;

type Token = { type: "ident" | "punct" | "literal"; value: string };

const REGEX_PREFIX_KEYWORDS = new Set([
  "await",
  "case",
  "delete",
  "do",
  "else",
  "in",
  "instanceof",
  "new",
  "of",
  "return",
  "throw",
  "typeof",
  "void",
  "yield",
]);

function isWhitespace(ch: string): boolean {
  return ch === " " || ch === "\t" || ch === "\r" || ch === "\n" || ch === "\f" || ch === "\v";
}

function isIdentifierStart(ch: string): boolean {
  return (ch >= "a" && ch <= "z") || (ch >= "A" && ch <= "Z") || ch === "_" || ch === "$";
}

function isIdentifierPart(ch: string): boolean {
  return isIdentifierStart(ch) || (ch >= "0" && ch <= "9");
}

function canStartRegex(previous: Token | null): boolean {
  if (!previous) return true;
  if (previous.type === "ident") return REGEX_PREFIX_KEYWORDS.has(previous.value);
  if (previous.type === "punct") return previous.value !== ")" && previous.value !== "]" && previous.value !== "}";
  return false;
}

function tokenize(source: string): Token[] {
  const tokens: Token[] = [];
  const length = source.length;
  let i = 0;

  const previous = (): Token | null => (tokens.length ? tokens[tokens.length - 1] : null);
  const pushLiteral = (): void => {
    tokens.push({ type: "literal", value: "" });
  };

  function skipString(quote: string): void {
    i += 1;
    while (i < length) {
      const ch = source[i];
      if (ch === "\\") {
        i += 2;
        continue;
      }
      if (ch === quote) {
        i += 1;
        break;
      }
      if (ch === "\n") break;
      i += 1;
    }
    pushLiteral();
  }

  function skipRegex(): void {
    i += 1;
    let inClass = false;
    while (i < length) {
      const ch = source[i];
      if (ch === "\\") {
        i += 2;
        continue;
      }
      if (ch === "[") inClass = true;
      else if (ch === "]") inClass = false;
      else if (ch === "/" && !inClass) {
        i += 1;
        break;
      } else if (ch === "\n") break;
      i += 1;
    }
    while (i < length && /[A-Za-z]/.test(source[i])) i += 1;
    pushLiteral();
  }

  function skipTemplate(): void {
    i += 1;
    while (i < length) {
      const ch = source[i];
      if (ch === "\\") {
        i += 2;
        continue;
      }
      if (ch === "`") {
        i += 1;
        break;
      }
      if (ch === "$" && source[i + 1] === "{") {
        i += 2;
        scanBlock(true);
        continue;
      }
      i += 1;
    }
    pushLiteral();
  }

  function scanBlock(stopAtBrace: boolean): void {
    let depth = 0;
    while (i < length) {
      const ch = source[i];
      if (ch === "}" && stopAtBrace && depth === 0) {
        i += 1;
        return;
      }
      if (isWhitespace(ch)) {
        i += 1;
        continue;
      }
      if (ch === "/" && source[i + 1] === "/") {
        i += 2;
        while (i < length && source[i] !== "\n") i += 1;
        continue;
      }
      if (ch === "/" && source[i + 1] === "*") {
        i += 2;
        while (i < length && !(source[i] === "*" && source[i + 1] === "/")) i += 1;
        i = Math.min(length, i + 2);
        continue;
      }
      if (ch === '"' || ch === "'") {
        skipString(ch);
        continue;
      }
      if (ch === "`") {
        skipTemplate();
        continue;
      }
      if (ch === "/" && canStartRegex(previous())) {
        skipRegex();
        continue;
      }
      if (isIdentifierStart(ch)) {
        const start = i;
        i += 1;
        while (i < length && isIdentifierPart(source[i])) i += 1;
        tokens.push({ type: "ident", value: source.slice(start, i) });
        continue;
      }
      if (ch >= "0" && ch <= "9") {
        i += 1;
        while (i < length && /[0-9A-Za-z_.]/.test(source[i])) i += 1;
        pushLiteral();
        continue;
      }
      tokens.push({ type: "punct", value: ch });
      if (ch === "{") depth += 1;
      else if (ch === "}") depth = Math.max(0, depth - 1);
      i += 1;
    }
  }

  scanBlock(false);
  return tokens;
}

function isForOfOrIn(tokens: Token[], index: number): boolean {
  let cursor = index + 1;
  if (tokens[cursor]?.value === "await") cursor += 1;
  if (tokens[cursor]?.value !== "(") return false;

  let depth = 0;
  for (; cursor < tokens.length; cursor += 1) {
    const token = tokens[cursor];
    if (token.value === "(") {
      depth += 1;
      continue;
    }
    if (token.value === ")") {
      depth -= 1;
      if (depth === 0) return false;
      continue;
    }
    if (depth === 1 && token.type === "ident" && (token.value === "of" || token.value === "in")) return true;
  }
  return false;
}

/**
 * Check user code with the same rules file the Host reads. String, template,
 * comment and regex contents are skipped; template `${...}` expressions are
 * scanned recursively.
 */
export function checkCode(source: string): GuardResult {
  const tokens = tokenize(source);
  const bannedIdentifiers = new Set(rules.banned_identifiers);
  const bannedKeywords = new Set(rules.banned_keywords);

  for (const token of tokens) {
    // Outside string / template / regex literals a backslash can only be an
    // identifier escape (a Unicode-escaped spelling of eval), so reject it
    // rather than decoding every banned name.
    if (token.type === "punct" && token.value === "\\") {
      return { ok: false, message: "banned escape: identifier escapes are not allowed" };
    }
    if (token.type === "ident" && bannedIdentifiers.has(token.value)) {
      return { ok: false, message: `banned identifier: ${token.value}` };
    }
  }

  for (let index = 0; index < tokens.length; index += 1) {
    const token = tokens[index];
    if (token.type !== "ident") continue;

    if (bannedKeywords.has(token.value)) {
      const prior = tokens[index - 1];
      const next = tokens[index + 1];
      const afterDot = prior?.type === "punct" && prior.value === ".";
      const objectKey =
        next?.value === ":" && prior?.type === "punct" && (prior.value === "{" || prior.value === ",");
      if (!afterDot && !objectKey) {
        return { ok: false, message: `banned keyword: ${token.value}` };
      }
    }

    if (token.value === "for" && rules.c_style_for && !isForOfOrIn(tokens, index)) {
      return { ok: false, message: "use for...of/for...in or ctx.repeat" };
    }
  }

  return { ok: true };
}
