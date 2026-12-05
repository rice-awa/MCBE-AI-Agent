import {
  Badge,
  Button,
  Descriptions,
  Spin,
  Tag,
  Timeline,
  type DescriptionsProps,
  type TimelineProps,
} from "antd";
import { useMemo } from "react";
import type { SessionDetail, SessionTurn } from "../api";
import {
  fmtDateTime,
  fmtDuration,
  fmtNumber,
  fmtRelative,
  statusBadge,
  statusColor,
  statusLabel,
  timelineColor,
} from "../format";
import { EmptyState, HintBox } from "./EmptyState";

interface SessionDetailPaneProps {
  detail: SessionDetail | null;
  error: string | null;
  activeTurnId: string | null;
  onSelectTurn: (id: string) => void;
  onRetry: () => void;
}

export function SessionDetailPane({
  detail,
  error,
  activeTurnId,
  onSelectTurn,
  onRetry,
}: SessionDetailPaneProps) {
  const turns = useMemo(() => {
    if (!detail) return [];
    const seen = new Set<string>();
    const list: SessionTurn[] = [];
    for (const turn of detail.turns) {
      if (!turn || !turn.id || seen.has(turn.id)) continue;
      seen.add(turn.id);
      list.push(turn);
    }
    return list.sort(
      (a, b) =>
        Number(a.started_at ?? a.created_at ?? 0) -
          Number(b.started_at ?? b.created_at ?? 0) || a.id.localeCompare(b.id),
    );
  }, [detail]);

  if (error) {
    return (
      <EmptyState title="会话详情加载失败" description={error}>
        <Button onClick={onRetry}>重试</Button>
      </EmptyState>
    );
  }

  if (!detail) {
    return (
      <div className="detail-loading">
        <Spin size="large" />
        <span>正在加载会话…</span>
      </div>
    );
  }

  const session = detail.session;
  const subtitle = [
    session.player || "未知玩家",
    session.conversation,
    `${session.turn_count} 轮`,
    `${fmtDateTime(session.first_activity_at)} → ${fmtDateTime(session.last_activity_at)}`,
  ]
    .filter(Boolean)
    .join(" · ");

  const overviewItems: DescriptionsProps["items"] = [
    { key: "player", label: "玩家", children: session.player || "—" },
    {
      key: "conversation",
      label: "会话",
      children: <span className="mono break-all">{session.conversation || "—"}</span>,
    },
    { key: "turns", label: "轮次", children: String(session.turn_count) },
    {
      key: "ok",
      label: "成功 / 失败",
      children: `${session.ok_count} / ${session.error_count}`,
    },
    { key: "in", label: "输入 tokens", children: fmtNumber(session.input_tokens) },
    { key: "out", label: "输出 tokens", children: fmtNumber(session.output_tokens) },
    { key: "first", label: "首次活动", children: fmtDateTime(session.first_activity_at) },
    {
      key: "last",
      label: "最后活动",
      children: `${fmtDateTime(session.last_activity_at)} · ${fmtRelative(
        session.last_activity_at,
      )}`,
    },
  ];

  const timelineItems: TimelineProps["items"] = turns.map((turn, index) => ({
    key: turn.id,
    color: timelineColor(turn.status),
    content: (
      <button
        type="button"
        className={[
          "turn-card",
          turn.id === activeTurnId ? "is-active" : "",
          turn.status === "error" ? "is-error" : "",
        ]
          .filter(Boolean)
          .join(" ")}
        onClick={() => onSelectTurn(turn.id)}
      >
        <div className="turn-top">
          <Badge status={statusBadge(turn.status)} />
          <span className="turn-index">#{index + 1}</span>
          <span className="turn-time">{fmtDateTime(turn.started_at)}</span>
          <Tag color={statusColor(turn.status)}>{statusLabel(turn.status)}</Tag>
          {turn.status === "error" && turn.error_code ? (
            <Tag color="error">{turn.error_code}</Tag>
          ) : null}
          <span className="turn-duration">{fmtDuration(turn.duration_ms)}</span>
        </div>
        <div className="turn-user">{turn.input_preview || "(无输入)"}</div>
        <div className="turn-output">
          {turn.output_preview ||
            (turn.status === "error" ? turn.error_code || "运行失败" : "(无输出)")}
        </div>
        <div className="turn-meta">
          <span>
            {fmtNumber(turn.input_tokens)} / {fmtNumber(turn.output_tokens)} tok
          </span>
          {turn.trace_id ? (
            <span className="mono" title={turn.trace_id}>
              {turn.trace_id.slice(0, 12)}
            </span>
          ) : null}
        </div>
      </button>
    ),
  }));

  return (
    <div className="detail-pane">
      <div className="detail-head">
        <div className="detail-head-main">
          <div className="detail-title">
            <span className="count-badge">#{session.turn_count}</span>
            <span>{session.title || session.conversation || "未命名会话"}</span>
          </div>
          <div className="detail-sub">{subtitle}</div>
        </div>
        <div className="detail-right">
          {session.error_count ? (
            <Tag color="error">{session.error_count} 失败</Tag>
          ) : null}
          <Tag color="success">{session.ok_count} 成功</Tag>
        </div>
      </div>

      <div className="section-heading">会话概览</div>
      <Descriptions
        items={overviewItems}
        column={{ xs: 1, sm: 2, lg: 4 }}
        size="small"
        bordered
      />

      <div className="section-heading">轮次时间线（{turns.length}）</div>
      {turns.length ? (
        <Timeline items={timelineItems} />
      ) : (
        <HintBox>这个会话还没有轮次。</HintBox>
      )}
    </div>
  );
}
