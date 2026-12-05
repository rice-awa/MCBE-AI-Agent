import { Badge, Skeleton } from "antd";
import { useMemo } from "react";
import type { SessionSummary } from "../api";
import { matchesSessionQuery } from "../filters";
import { fmtNumber, fmtTime } from "../format";
import { HintBox } from "./EmptyState";

function sessionBadge(
  session: SessionSummary,
): "success" | "error" | "processing" {
  if (session.error_count && !session.ok_count) return "error";
  if (session.ok_count) return "success";
  return "processing";
}

interface SessionListProps {
  sessions: SessionSummary[];
  loading: boolean;
  query: string;
  selected: { player: string; conversation: string } | null;
  onSelect: (session: SessionSummary) => void;
}

export function SessionList({
  sessions,
  loading,
  query,
  selected,
  onSelect,
}: SessionListProps) {
  const visible = useMemo(
    () => sessions.filter((session) => matchesSessionQuery(session, query)),
    [sessions, query],
  );

  if (loading && !sessions.length) {
    return (
      <div className="list-loading">
        <Skeleton active title paragraph={{ rows: 7 }} />
      </div>
    );
  }

  if (!sessions.length) {
    return (
      <HintBox>
        暂无会话。运行 <code>python cli.py serve</code>{" "}
        后，真实聊天会按会话出现在这里。
      </HintBox>
    );
  }

  if (!visible.length) {
    return <HintBox>没有符合筛选条件的会话。</HintBox>;
  }

  return (
    <div className="card-list">
      {visible.map((session) => {
        const active =
          selected !== null &&
          selected.player === session.player &&
          selected.conversation === session.conversation;
        return (
          <button
            key={`${session.player}\u0000${session.conversation}`}
            type="button"
            className={`audit-card${active ? " is-active" : ""}`}
            aria-pressed={active}
            onClick={() => onSelect(session)}
          >
            <div className="card-top">
              <Badge status={sessionBadge(session)} />
              <span className="card-player">{session.player || "未知玩家"}</span>
              <span className="card-count">#{session.turn_count}</span>
              <span className="card-time">{fmtTime(session.last_activity_at)}</span>
            </div>
            <div className="card-preview">
              {session.title || session.conversation || "(无标题)"}
            </div>
            <div className="card-meta">
              <span>{session.turn_count} 轮</span>
              {session.ok_count ? <span>{session.ok_count} 成功</span> : null}
              {session.error_count ? (
                <span className="is-error">{session.error_count} 失败</span>
              ) : null}
              <span>
                {fmtNumber(session.input_tokens)} / {fmtNumber(session.output_tokens)} tok
              </span>
              <span className="mono">{session.conversation}</span>
            </div>
          </button>
        );
      })}
    </div>
  );
}
