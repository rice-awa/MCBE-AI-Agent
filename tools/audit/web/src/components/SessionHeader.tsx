import { useMemo } from "react";
import { fmtClock, fmtDuration, fmtTokens } from "../format";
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
  onRefresh: () => void;
}

/** 会话头：标题 + 状态 chips + 总计 chips（工具 / 模型 / token / 费用）+ 操作按钮。 */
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
  const stats = useMemo(() => sessionStats(turns), [turns]);
  const started = turns.length ? Math.min(...turns.map((t) => t.started_at)) : null;
  const ended = turns.length ? Math.max(...turns.map((t) => t.ended_at ?? t.started_at)) : null;
  const avgTools = stats.turnCount > 0 ? stats.toolCalls / stats.turnCount : 0;

  return (
    <div className="audit-sess-head">
      <div className="audit-sess-head__main">
        <h2>
          {player}
          <span className="audit-sess-head__conv">{conversation}</span>
        </h2>
        <div className="audit-chips">
          <span className="audit-chip mono">{stats.turnCount} 轮</span>
          <span className="audit-chip mono">{stats.okCount} 成功</span>
          {stats.errorCount > 0 ? (
            <span className="audit-chip mono bad">{stats.errorCount} 失败</span>
          ) : null}
          {stats.runningCount > 0 ? (
            <span className="audit-chip mono run">{stats.runningCount} 运行中</span>
          ) : null}
          {started != null ? (
            <span className="audit-chip mono">
              {fmtClock(started)} → {fmtClock(ended)}
            </span>
          ) : null}
          {turns.length ? (
            <span className="audit-chip mono">合计 {fmtDuration(stats.durationMs)}</span>
          ) : null}
        </div>
        <div className="audit-chips audit-chips--stats">
          <span className="audit-chip audit-chip--lead">总计</span>
          <span className="audit-chip mono" title="工具调用总次数（不含内部 HTTP 子调用）">
            工具调用 {stats.toolCalls} 次
          </span>
          <span className="audit-chip mono" title="模型请求总次数">
            模型调用 {stats.modelCalls} 次
          </span>
          <span className="audit-chip mono" title="所有轮次的输入 token 之和">
            输入 {fmtTokens(stats.inputTokens)} tok
          </span>
          <span className="audit-chip mono" title="所有轮次的输出 token 之和">
            输出 {fmtTokens(stats.outputTokens)} tok
          </span>
          {stats.reasoningTokens > 0 ? (
            <span className="audit-chip mono" title="模型行上报告的推理 token 之和">
              推理 {fmtTokens(stats.reasoningTokens)} tok
            </span>
          ) : null}
          {stats.cost != null ? (
            <span className="audit-chip mono" title="模型行上报告的费用之和">
              费用 ${stats.cost.toFixed(5)}
            </span>
          ) : null}
          {stats.toolCalls > 0 ? (
            <span className="audit-chip mono" title="按轮次平均的工具调用次数">
              平均 {avgTools.toFixed(1)} 工具/轮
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
