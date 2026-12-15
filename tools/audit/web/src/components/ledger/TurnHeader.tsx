import { memo } from "react";
import { fmtClock, fmtTokens, TURN_STATUS_LABEL } from "../../format";
import { turnStats } from "../../stats";
import type { TrajectoryTurn } from "../../types";
import { Duration, StatusDot } from "../atoms";

interface TurnHeaderProps {
  turn: TrajectoryTurn;
  /** 轮次号（会话内从 1 起）。 */
  turnNo: number;
  /** 当前渲染出来的步数（过滤时是过滤后的步数）。 */
  stepCount: number;
  collapsed: boolean;
  onToggle: () => void;
}

/**
 * 轮次分隔头：`position: sticky` 相对 App 的滚动容器（Ledger 自己不建滚动容器）。
 * 整行可点，切换折叠；折叠箭头瞬时旋转，不做动画。
 */
function TurnHeaderImpl({ turn, turnNo, stepCount, collapsed, onToggle }: TurnHeaderProps) {
  const stats = turnStats(turn);
  const tokens = turn.input_tokens + turn.output_tokens;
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
      <span className="audit-turn-head__id">Turn {turnNo}</span>
      <span className="audit-turn-head__meta">
        <span>{fmtClock(turn.started_at)}</span>
        <span className="audit-turn-head__sep">·</span>
        {/* 运行中 duration_ms 为 null → `—`，不伪造递增耗时 */}
        <Duration ms={turn.duration_ms} />
        <span className="audit-turn-head__sep">·</span>
        <span title="本轮的只读世界 / 命令工具调用次数">{stats.toolCalls} 工具</span>
        {tokens > 0 ? (
          <>
            <span className="audit-turn-head__sep">·</span>
            <span title={`输入 ${turn.input_tokens} / 输出 ${turn.output_tokens} token`}>
              {fmtTokens(turn.input_tokens)}/{fmtTokens(turn.output_tokens)} tok
            </span>
          </>
        ) : null}
        <span className="audit-turn-head__sep">·</span>
        <span>{stepCount} 步</span>
      </span>
      <span className={`audit-turn-head__status audit-turn-head__status--${turn.status}`}>
        <StatusDot status={turn.status} />
        {TURN_STATUS_LABEL[turn.status]}
      </span>
    </button>
  );
}

/**
 * `onToggle` 是父组件每次渲染新建的箭头函数，identity 永远变，所以比较时忽略它——
 * 真正影响渲染的是 turn 引用（reducer 保持结构共享）与三个原始值。
 */
export const TurnHeader = memo(TurnHeaderImpl, (prev, next) =>
  prev.turn === next.turn &&
  prev.turnNo === next.turnNo &&
  prev.stepCount === next.stepCount &&
  prev.collapsed === next.collapsed,
);
