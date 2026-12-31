import { useEffect, useRef } from "react";

export interface HotkeyHandlers {
  onNext: () => void;
  onPrev: () => void;
  onEscape: () => void;
  onSearch: () => void;
}

/**
 * 全局键盘：↑ ↓ 选行、Esc 关闭 inspector、`/` 聚焦搜索。
 * 输入框聚焦时不拦截（Esc 只让输入框失焦）。
 */
export function useHotkeys(handlers: HotkeyHandlers, enabled = true, navigate = true): void {
  const ref = useRef(handlers);
  ref.current = handlers;

  useEffect(() => {
    if (!enabled) return;
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      if (target?.tagName === "SELECT" || e.defaultPrevented || e.isComposing) return;
      const inField =
        !!target &&
        (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable);

      if (e.key === "/" && !inField) {
        e.preventDefault();
        ref.current.onSearch();
        return;
      }
      if (e.key === "Escape") {
        if (inField) {
          target.blur();
          return;
        }
        ref.current.onEscape();
        return;
      }
      if (!navigate || inField || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === "ArrowDown") {
        e.preventDefault();
        ref.current.onNext();
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        ref.current.onPrev();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [enabled, navigate]);
}
