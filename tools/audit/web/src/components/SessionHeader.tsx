import { useMemo } from "react";
import { sessionStats } from "../stats";
import type { SessionSummary, TrajectoryTurn } from "../types";

interface SessionHeaderProps {
  session: SessionSummary | null;
  target: { player: string; conversation: string } | null;
  turns: TrajectoryTurn[];
  follow: boolean;
  onToggleFollow: () => void;
  allCollapsed: boolean;
  onToggleAll: () => void;
  onUsage: () => void;
  onRefresh: () => void;
}

export function SessionHeader({
  session,
  target,
  turns,
  follow,
  onToggleFollow,
  allCollapsed,
  onToggleAll,
  onUsage,
  onRefresh,
}: SessionHeaderProps) {
  const player = session?.player ?? target?.player ?? "";
  const conversation = session?.conversation ?? target?.conversation ?? "";
  const stats = useMemo(() => sessionStats(turns), [turns]);

  return (
    <div className="audit-sess-head">
      <div className="audit-sess-head__main">
        <h2>
          {player}
          <span className="audit-sess-head__conv">{conversation}</span>
        </h2>
        <div className="audit-chips">
          <span className="audit-chip mono">{stats.turnCount} 轮</span>
          {stats.errorCount > 0 ? (
            <span className="audit-chip mono bad">{stats.errorCount} 失败</span>
          ) : null}
          {stats.runningCount > 0 ? (
            <span className="audit-chip mono run">{stats.runningCount} 运行中</span>
          ) : null}
        </div>
      </div>
      <div className="audit-head-actions">
        <button type="button" className="audit-btn" onClick={onUsage} disabled={!player || !conversation}>
          本会话用量
        </button>
        <button
          type="button"
          aria-pressed={follow}
          className={`audit-btn${follow ? " audit-btn--on" : ""}`}
          onClick={onToggleFollow}
          title="新内容出现时自动滚到底部；向上滚动即暂停"
        >
          跟随尾部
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
