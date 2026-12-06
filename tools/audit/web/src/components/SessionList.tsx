import { fmtAgo, fmtTokens } from "../format";
import type { LoadStatus } from "../store";
import type { SessionSummary } from "../types";
import { StatusDot } from "./atoms";

interface SessionListProps {
  sessions: SessionSummary[];
  total: number;
  status: LoadStatus;
  selected: { player: string; conversation: string } | null;
  onSelect: (player: string, conversation: string) => void;
  onLoadMore: () => void;
}

/** 左侧会话列表。搜索走后端（`/api/sessions?q=`），这里不做客户端过滤。 */
export function SessionList({
  sessions,
  total,
  status,
  selected,
  onSelect,
  onLoadMore,
}: SessionListProps) {
  const now = Date.now() / 1000;
  return (
    <>
      <div className="audit-side-head">
        <span>会话</span>
        <span className="mono">
          {sessions.length} / {total}
        </span>
      </div>
      {sessions.length === 0 ? (
        <div className="audit-empty">
          {status === "loading" ? "正在载入会话…" : "没有匹配的会话"}
        </div>
      ) : (
        sessions.map((session) => {
          const on =
            selected?.player === session.player && selected?.conversation === session.conversation;
          const dot = session.running_count > 0 ? "running" : session.error_count > 0 ? "error" : "ok";
          return (
            <button
              type="button"
              key={`${session.player}\u0000${session.conversation}`}
              className={`audit-card${on ? " audit-card--on" : ""}`}
              onClick={() => onSelect(session.player, session.conversation)}
            >
              <div className="audit-card__t1">
                <StatusDot status={dot} />
                <span className="audit-card__player">{session.player}</span>
                <span className="audit-card__conv">{session.conversation}</span>
                <span className="audit-card__ago">{fmtAgo(session.last_activity_at, now)}</span>
              </div>
              <div className="audit-card__title">{session.title}</div>
              <div className="audit-card__meta">
                {session.turn_count} 轮 · {session.ok_count} 成功
                {session.error_count > 0 ? <span className="bad"> · {session.error_count} 失败</span> : null}
                {session.running_count > 0 ? <span className="run"> · {session.running_count} 运行中</span> : null}
                {" · "}
                {fmtTokens(session.input_tokens + session.output_tokens)} tok
              </div>
            </button>
          );
        })
      )}
      {sessions.length < total ? (
        <button type="button" className="audit-load-more" onClick={onLoadMore}>
          加载更多（还有 {total - sessions.length} 个）
        </button>
      ) : null}
    </>
  );
}
