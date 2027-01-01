import { useMemo } from "react";
import { failureTargets, nextTarget } from "../diagnostics";
import { ModelInput } from "./ModelInput";
import { sessionStats } from "../stats";
import type { SessionSummary, TrajectoryTurn } from "../types";

interface SessionHeaderProps {
  session: SessionSummary | null;
  target: { player: string; conversation: string } | null;
  turns: TrajectoryTurn[];
  currentStepId: string | null;
  onReveal: (id: string) => void;
  follow: boolean;
  ledger?: boolean;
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
  currentStepId,
  onReveal,
  follow,
  ledger = true,
  onToggleFollow,
  allCollapsed,
  onToggleAll,
  onUsage,
  onRefresh,
}: SessionHeaderProps) {
  const player = session?.player ?? target?.player ?? "";
  const conversation = session?.conversation ?? target?.conversation ?? "";
  const stats = useMemo(() => sessionStats(turns), [turns]);

  const { errors, tools } = useMemo(() => failureTargets(turns), [turns]);

  function shortcut(label: string, ids: string[], count = ids.length) {
    if (!count) return null;
    const index = currentStepId ? ids.indexOf(currentStepId) : -1;
    const missing = count - ids.length;
    const title = (ids.length > 1 ? "点击依次定位" : "定位") + label +
      (missing ? `（${missing} 轮缺少错误步骤）` : "");
    return (
      <button
        type="button"
        className="audit-chip bad"
        title={title}
        disabled={!ids.length}
        onClick={() => onReveal(nextTarget(ids, currentStepId))}
      >
        {label} {index >= 0 && count > 1 && !missing ? `${index + 1}/` : ""}{count}
        {ids.length > 0 && <span aria-hidden="true"> ↓</span>}
      </button>
    );
  }

  return (
    <div className="audit-sess-head">
      <div className="audit-sess-head__main">
        <h2>
          {player}
          <span className="audit-sess-head__conv">{conversation}</span>
        </h2>
        <div className="audit-chips">
          <span className="audit-chip mono">{turns.length ? stats.turnCount : session?.turn_count ?? 0} 轮</span>
          {shortcut("轮次失败", errors, stats.errorCount)}
          {shortcut("工具失败", tools)}
          {stats.runningCount > 0 ? (
            <span className="audit-chip mono run">{stats.runningCount} 运行中</span>
          ) : null}
        </div>
        {turns.length > 0 && <ModelInput turns={turns} />}
      </div>
      <div className="audit-head-actions">
        <button type="button" className="audit-btn" onClick={onUsage} disabled={!player || !conversation}>
          本会话用量
        </button>
        {ledger && <>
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
        </>}
        <button type="button" className="audit-btn" onClick={onRefresh}>
          刷新
        </button>
      </div>
    </div>
  );
}
