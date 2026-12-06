import { useRef, type CSSProperties, type KeyboardEvent, type PointerEvent } from "react";
import { clampWidth } from "../hooks/usePanelWidths";

/** 键盘调整的步长（px）。 */
const STEP = 16;

export interface ResizeHandleProps {
  /** 无障碍名称，例如「会话列表宽度」。 */
  label: string;
  value: number;
  min: number;
  max: number;
  defaultValue: number;
  /**
   * 面板在分隔条的哪一侧：`left` = 面板在左、拖的是它的右边缘（会话列表）；
   * `right` = 面板在右、拖的是它的左边缘（详情抽屉）。
   * 键盘方向与手柄的实际移动方向一致：ArrowRight 永远是「手柄往右」。
   */
  panel: "left" | "right";
  onChange: (value: number) => void;
  /** 拖动结束 / 键盘调整 / 双击复位时调用（落盘）。 */
  onCommit: () => void;
  className?: string;
  style?: CSSProperties;
}

/** 拖动期间给 <html> 挂的 class：统一光标 + 禁止选中（app.css 里定义）。 */
const DRAGGING_CLASS = "audit-resizing";

/**
 * 面板边缘的可拖动分隔条。
 *
 * - 指针驱动（`pointerdown` / `pointermove` / `pointerup` + `setPointerCapture`），
 *   鼠标 / 触屏 / 手写笔都能拖；CSS 里 `touch-action: none` 让触屏不被滚动手势抢走。
 * - 拖动中每帧最多写一次宽度：pointermove 可能比帧率高，直接写会反复触发重排。
 * - 宽度是 CSS 自定义属性，**没有 width transition**——拖动时面板必须跟手。
 * - 可聚焦的 `role="separator"`：ArrowLeft / ArrowRight ±16px，Home / End 到两端，
 *   双击复位。
 */
export function ResizeHandle({
  label,
  value,
  min,
  max,
  defaultValue,
  panel,
  onChange,
  onCommit,
  className,
  style,
}: ResizeHandleProps) {
  const drag = useRef<{ startX: number; startValue: number } | null>(null);
  const frame = useRef<number | undefined>(undefined);
  const latest = useRef(value);
  latest.current = value;
  const cb = useRef({ onChange, onCommit });
  cb.current = { onChange, onCommit };

  const apply = (next: number) => {
    const clamped = clampWidth(next, min, max);
    if (clamped === latest.current) return;
    latest.current = clamped;
    if (frame.current !== undefined) return;
    frame.current = window.requestAnimationFrame(() => {
      frame.current = undefined;
      cb.current.onChange(latest.current);
    });
  };

  const stop = (event: PointerEvent<HTMLDivElement>) => {
    if (!drag.current) return;
    drag.current = null;
    if (frame.current !== undefined) {
      window.cancelAnimationFrame(frame.current);
      frame.current = undefined;
    }
    try {
      event.currentTarget.releasePointerCapture(event.pointerId);
    } catch {
      /* 指针已经释放（lostpointercapture / 指针取消）：忽略 */
    }
    document.documentElement.classList.remove(DRAGGING_CLASS);
    // 最后一帧可能还在 rAF 里没落地：收尾时补写一次，保证落盘的是最终值。
    cb.current.onChange(latest.current);
    cb.current.onCommit();
  };

  const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = { startX: event.clientX, startValue: latest.current };
    document.documentElement.classList.add(DRAGGING_CLASS);
  };

  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (!d) return;
    apply(d.startValue + (event.clientX - d.startX) * (panel === "left" ? 1 : -1));
  };

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const dir = panel === "left" ? 1 : -1;
    let next: number | null = null;
    if (event.key === "ArrowRight") next = latest.current + STEP * dir;
    else if (event.key === "ArrowLeft") next = latest.current - STEP * dir;
    else if (event.key === "Home") next = min;
    else if (event.key === "End") next = max;
    if (next === null) return;
    event.preventDefault();
    event.stopPropagation();
    const clamped = clampWidth(next, min, max);
    if (clamped === latest.current) return;
    latest.current = clamped;
    cb.current.onChange(clamped);
    cb.current.onCommit();
  };

  const onDoubleClick = () => {
    if (latest.current === defaultValue) return;
    latest.current = defaultValue;
    cb.current.onChange(defaultValue);
    cb.current.onCommit();
  };

  const classes = ["audit-resize", `audit-resize--${panel}`, className ?? ""]
    .filter(Boolean)
    .join(" ");

  return (
    <div
      className={classes}
      style={style}
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      aria-valuenow={value}
      aria-valuemin={min}
      aria-valuemax={max}
      tabIndex={0}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={stop}
      onPointerCancel={stop}
      onLostPointerCapture={stop}
      onKeyDown={onKeyDown}
      onDoubleClick={onDoubleClick}
    />
  );
}
