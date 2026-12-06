import { StrictMode, useEffect, useState, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import "../src/styles/tokens.css";
import "../src/styles/atoms.css";

/**
 * harness 入口共用：挂到 `#root`。组件自己的 CSS 由各入口文件 import。
 * harness 只用于本地验证，不进生产构建（vite.config.ts 的入口是 index.html）。
 */
export function mount(node: ReactNode): void {
  const el = document.getElementById("root");
  if (!el) throw new Error("#root not found");
  createRoot(el).render(<StrictMode>{node}</StrictMode>);
}

/** 每 intervalMs 返回一次当前 epoch 秒，用于演示「运行中」与跟随尾部。 */
export function useNow(intervalMs = 250): number {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now() / 1000), intervalMs);
    return () => window.clearInterval(id);
  }, [intervalMs]);
  return now;
}
