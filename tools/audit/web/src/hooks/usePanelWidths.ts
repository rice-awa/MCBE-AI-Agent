/**
 * 侧栏与详情抽屉的宽度：拖动边缘调整，持久化到 localStorage。
 *
 * 存储只是「每个查看器的便利」，不是状态来源：读 / 写都包在 try/catch 里，
 * 隐私模式或硬化过的浏览器上下文里拿不到 localStorage 时静默退回默认值，
 * 页面不能因此坏掉。
 *
 * 宽度最终写成 `.audit-app` 上的 CSS 自定义属性（`--side-w` / `--drawer-w`），
 * 网格、容器查询与抽屉自身都读同一份，不在组件里各存一份。
 */
import { useCallback, useRef, useState } from "react";

const KEY = "mcbe-audit-panel-widths";

/** 与 styles/tokens.css 的 `--side-w` / `--drawer-w` 默认值保持一致。 */
export const SIDE_DEFAULT = 300;
export const SIDE_MIN = 180;
export const SIDE_MAX = 480;
export const DRAWER_DEFAULT = 480;
export const DRAWER_MIN = 320;
export const DRAWER_MAX = 720;

export interface PanelWidths {
  side: number;
  drawer: number;
}

export function clampWidth(value: number, min: number, max: number): number {
  if (!Number.isFinite(value)) return min;
  return Math.min(max, Math.max(min, Math.round(value)));
}

function defaults(): PanelWidths {
  return { side: SIDE_DEFAULT, drawer: DRAWER_DEFAULT };
}

/** 只接受有限数字并夹到区间内；其余一律用默认值（脏数据不该让布局炸掉）。 */
function sanitize(raw: unknown): PanelWidths {
  const out = defaults();
  if (!raw || typeof raw !== "object") return out;
  const { side, drawer } = raw as Record<string, unknown>;
  if (typeof side === "number") out.side = clampWidth(side, SIDE_MIN, SIDE_MAX);
  if (typeof drawer === "number") out.drawer = clampWidth(drawer, DRAWER_MIN, DRAWER_MAX);
  return out;
}

export function readPanelWidths(): PanelWidths {
  try {
    const text = window.localStorage.getItem(KEY);
    return text ? sanitize(JSON.parse(text)) : defaults();
  } catch {
    return defaults();
  }
}

export function writePanelWidths(widths: PanelWidths): void {
  try {
    window.localStorage.setItem(KEY, JSON.stringify(widths));
  } catch {
    /* 存储不可用：本次会话内仍然生效，只是不跨刷新 */
  }
}

export interface PanelWidthsApi {
  widths: PanelWidths;
  setSide: (value: number) => void;
  setDrawer: (value: number) => void;
  /** 拖动结束 / 键盘调整 / 双击复位之后落盘（拖动过程中不写）。 */
  commit: () => void;
}

export function usePanelWidths(): PanelWidthsApi {
  const [widths, setWidths] = useState<PanelWidths>(readPanelWidths);
  const ref = useRef(widths);
  ref.current = widths;

  // setter 里同步更新 ref：`onChange` 之后紧跟着的 `onCommit`（键盘调整 / 双击复位）
  // 发生在下一次渲染之前，只靠渲染时赋值会落盘旧值。
  const setSide = useCallback((value: number) => {
    ref.current = { ...ref.current, side: value };
    setWidths((prev) => (prev.side === value ? prev : { ...prev, side: value }));
  }, []);

  const setDrawer = useCallback((value: number) => {
    ref.current = { ...ref.current, drawer: value };
    setWidths((prev) => (prev.drawer === value ? prev : { ...prev, drawer: value }));
  }, []);

  const commit = useCallback(() => writePanelWidths(ref.current), []);

  return { widths, setSide, setDrawer, commit };
}
