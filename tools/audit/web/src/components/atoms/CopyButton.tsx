import { useEffect, useRef, useState } from "react";
import "../../styles/atoms.css";

function fallbackCopy(text: string): void {
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  try {
    document.execCommand("copy");
  } catch {
    /* 剪贴板不可用时静默失败 */
  }
  ta.remove();
}

interface CopyButtonProps {
  text: string;
  label?: string;
  className?: string;
}

/** 复制按钮。成功后 1.2s 内显示「已复制」，状态切换用 transition（可能被快速重复触发）。 */
export function CopyButton({ text, label = "复制", className }: CopyButtonProps) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  const onClick = async () => {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      fallbackCopy(text);
    }
    setCopied(true);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setCopied(false), 1200);
  };

  return (
    <button
      type="button"
      className={["audit-copy", copied ? "audit-copy--done" : "", className ?? ""]
        .filter(Boolean)
        .join(" ")}
      onClick={onClick}
    >
      {copied ? "已复制" : label}
    </button>
  );
}
