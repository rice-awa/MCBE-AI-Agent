import { fmtClock, fmtDuration, fmtTokens } from "../format";
import type { SessionSummary, TrajectoryTurn } from "../types";

interface SessionHeaderProps {
  session: SessionSummary | null;
  target: { player: string; conversation: string } | null;
  turns: TrajectoryTurn[];
  follow: boolean;
  onToggleFollow: () => void;
  allCollapsed: boolean;
  onToggleAll: () => void;
  onRefresh: () => void;
}

/** 会话头：标题 + 汇总 chips + 跟随尾部 / 折叠全部 / 刷新。 */
export function SessionHeader({
  session,
  target,
  turns,
  follow,
  onToggleFollow,
  allCollapsed,
  onToggleAll,
  onRefresh,
}: SessionHeaderProps) {
  const player = session?.player ?? target?.player ?? "";
  const conversation = session?.conversation ?? target?.conversation ?? "";
  const ok = turns.filter((t) => t.status === "ok").length;
  const error = turns.filter((t) => t.status === "error").length;
  const running = turns.filter((t) => t.status === "running").length;
  const tokens = turns.reduce((sum, t) => sum + t.input_tokens + t.output_tokens, 0);
  const started = turns.length ? Math.min(...turns.map((t) => t.started_at)) : null;
  const ended = turns.length ? Math.max(...turns.map((t) => t.ended_at ?? t.started_at)) : null;

  return (
    <div className="audit-sess-head">
      <div className="audit-sess-head__main">
        <h2>
          {player}
          <span className="audit-sess-head__conv">{conversation}</span>
        </h2>
        <div className="audit-chips">
          <span className="audit-chip mono">{turns.length} 轮</span>
          <span className="audit-chip mono">{ok} 成功</span>
          {error > 0 ? <span className="audit-chip mono bad">{error} 失败</span> : null}
          {running > 0 ? <span className="audit-chip mono run">{running} 运行中</span> : null}
          <span className="audit-chip mono">{fmtTokens(tokens)} tok</span>
          {started != null ? (
            <span className="audit-chip mono">
              {fmtClock(started)} → {fmtClock(ended)}
            </span>
          ) : null}
          {turns.length ? (
            <span className="audit-chip mono">
              合计 {fmtDuration(turns.reduce((sum, t) => sum + (t.duration_ms ?? 0), 0))}
            </span>
          ) : null}
        </div>
      </div>
      <div className="audit-head-actions">
        <button
          type="button"
          className={`audit-btn${follow ? " audit-btn--on" : ""}`}
          onClick={onToggleFollow}
          title="新内容出现时自动滚到底部；向上滚动即暂停"
        >
          {follow ? "● 跟随尾部" : "○ 跟随尾部"}
        </button>
        <button type="button" className="audit-btn" onClick={onToggleAll} disabled={turns.length === 0}>
          {allCollapsed ? "展开全部" : "折叠全部"}
        </button>
        <button type="button" className="audit-btn" onClick={onRefresh}>
          刷新
        </button>
      </div>
    </div>
  );
}
