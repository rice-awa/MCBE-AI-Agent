import { memo } from "react";
import { toolFailures } from "../../diagnostics";
import { TURN_STATUS_LABEL } from "../../format";
import type { TrajectoryTurn } from "../../types";
import { Duration, StatusDot } from "../atoms";

interface TurnHeaderProps {
  turn: TrajectoryTurn;
  /** 轮次号（会话内从 1 起）。 */
  turnNo: number;
  collapsed: boolean;
  onToggle: () => void;
}

/**
 * 轮次分隔头：`position: sticky` 相对 App 的滚动容器（Ledger 自己不建滚动容器）。
 * 整行可点，切换折叠；折叠箭头瞬时旋转，不做动画。
 */
function TurnHeaderImpl({ turn, turnNo, collapsed, onToggle }: TurnHeaderProps) {
  const title = turn.steps.find(step => step.kind === "user")?.text;
  const failures = toolFailures(turn).length;
  const code = turn.status === "error" ? turn.error_code ?? turn.steps.find(step => step.kind === "error")?.code : null;
  return (
    <button
      type="button"
      className="audit-turn-head"
      aria-expanded={!collapsed}
      onClick={onToggle}
    >
      <svg
        className={["audit-turn-head__chev", collapsed ? "audit-turn-head__chev--folded" : ""]
          .filter(Boolean)
          .join(" ")}
        viewBox="0 0 16 16"
        width="12"
        height="12"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.7"
        aria-hidden="true"
      >
        <path d="M4 6l4 4 4-4" />
      </svg>
      <span className="audit-turn-head__id">第 {turnNo} 轮</span>
      {title && <span className="audit-turn-head__title">{title}</span>}
      <span className="audit-turn-head__meta">
        {/* 运行中 duration_ms 为 null → `—`，不伪造递增耗时 */}
        <Duration ms={turn.duration_ms} />
      </span>
      {failures > 0 && <span className="audit-turn-head__tools">工具失败 {failures}</span>}
      <span className={`audit-turn-head__status audit-turn-head__status--${turn.status}`}>
        <StatusDot status={turn.status} />
        {TURN_STATUS_LABEL[turn.status]}
        {code && <span className="audit-turn-head__code" title={code}>{code}</span>}
      </span>
    </button>
  );
}

/**
 * `onToggle` 是父组件每次渲染新建的箭头函数，identity 永远变，所以比较时忽略它——
 * 真正影响渲染的是 turn 引用（reducer 保持结构共享）与两个原始值。
 */
export const TurnHeader = memo(TurnHeaderImpl, (prev, next) =>
  prev.turn === next.turn &&
  prev.turnNo === next.turnNo &&
  prev.collapsed === next.collapsed,
);
