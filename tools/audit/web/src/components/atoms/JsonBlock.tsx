import type { ReactNode } from "react";
import { prettyJson } from "../../format";
import "../../styles/atoms.css";

const TOKEN = /("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false|null)\b|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)/g;

/** 把 JSON 文本切成带类名的片段。全程走 React children，不使用 dangerouslySetInnerHTML。 */
function tokenize(src: string): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  let key = 0;
  TOKEN.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = TOKEN.exec(src))) {
    if (m.index > last) out.push(src.slice(last, m.index));
    if (m[1] !== undefined) {
      // 字符串后面跟着冒号 → 键（.jk）；否则是字符串值（.js）。
      // 冒号本身保持纯文本，不单独着色（与 prototype/trajectory.html 的 hl() 一致）。
      out.push(
        <span key={key++} className={m[2] !== undefined ? "jk" : "js"}>
          {m[1]}
        </span>,
      );
      if (m[2] !== undefined) out.push(m[2]);
    } else if (m[3] !== undefined) {
      out.push(
        <span key={key++} className="jb">
          {m[3]}
        </span>,
      );
    } else if (m[4] !== undefined) {
      out.push(
        <span key={key++} className="jn">
          {m[4]}
        </span>,
      );
    }
    last = TOKEN.lastIndex;
  }
  if (last < src.length) out.push(src.slice(last));
  return out;
}

interface JsonBlockProps {
  value: unknown;
  /** 最大高度（px），超出后内部滚动。 */
  maxHeight?: number;
  className?: string;
}

/** 带语法着色的 JSON 块。value 为 undefined / null 时显示占位文案。 */
export function JsonBlock({ value, maxHeight, className }: JsonBlockProps) {
  const empty = value === undefined || value === null;
  const text = empty ? "—" : prettyJson(value);
  return (
    <pre
      className={["audit-json", className ?? ""].filter(Boolean).join(" ")}
      style={maxHeight ? { maxHeight } : undefined}
    >
      {empty ? text : tokenize(text)}
    </pre>
  );
}
