import { Button, Select } from "antd";
import { useMemo } from "react";
import type {
  AuditMeta,
  AuditStats,
  RequestRecord,
  SessionKey,
  SessionSummary,
  ViewKey,
} from "../api";
import {
  DURATION_OPTIONS,
  matchesSessionQuery,
  RANGE_OPTIONS,
  STATUS_OPTIONS,
  type Filters,
} from "../filters";
import { fmtNumber } from "../format";
import { RequestList } from "./RequestList";
import { SessionList } from "./SessionList";

interface SidePanelProps {
  view: ViewKey;
  filters: Filters;
  onFiltersChange: (next: Filters) => void;
  stats: AuditStats | null;
  meta: AuditMeta | null;
  sessions: SessionSummary[];
  sessionsTotal: number;
  sessionsLoading: boolean;
  selectedSession: SessionKey | null;
  onSelectSession: (session: SessionSummary) => void;
  requests: RequestRecord[];
  requestsTotal: number;
  requestsLoading: boolean;
  selectedRequestId: string | null;
  newIds: Set<string>;
  onSelectRequest: (id: string) => void;
  onLoadMore: () => void;
}

export function SidePanel({
  view,
  filters,
  onFiltersChange,
  stats,
  meta,
  sessions,
  sessionsTotal,
  sessionsLoading,
  selectedSession,
  onSelectSession,
  requests,
  requestsTotal,
  requestsLoading,
  selectedRequestId,
  newIds,
  onSelectRequest,
  onLoadMore,
}: SidePanelProps) {
  const playerOptions = useMemo(() => {
    const players = meta?.facets.players ?? [];
    const list =
      filters.player && !players.includes(filters.player)
        ? [...players, filters.player]
        : players;
    return list.map((player) => ({ value: player, label: player }));
  }, [meta, filters.player]);

  const counts: Record<string, number> = {
    "": stats?.total ?? 0,
    ok: stats?.ok ?? 0,
    error: stats?.error ?? 0,
    running: stats?.running ?? 0,
    incomplete: stats?.incomplete ?? 0,
  };

  const sessionsVisible = sessions.filter((session) =>
    matchesSessionQuery(session, filters.q),
  ).length;
  const loaded = view === "sessions" ? sessions.length : requests.length;
  const total = view === "sessions" ? sessionsTotal : requestsTotal;
  const loading = view === "sessions" ? sessionsLoading : requestsLoading;
  const countText =
    view === "sessions"
      ? `${sessionsVisible} / ${sessionsTotal} 个会话`
      : `${requests.length} / ${requestsTotal} 条请求`;

  return (
    <div className="side-panel">
      <div className="side-filters">
        {view === "requests" ? (
          <div className="status-chips" role="group" aria-label="按状态筛选">
            {STATUS_OPTIONS.map((option) => (
              <Button
                key={option.value || "all"}
                size="small"
                type={filters.status === option.value ? "primary" : "default"}
                onClick={() => onFiltersChange({ ...filters, status: option.value })}
              >
                {option.label}
                {option.value ? (
                  <span className="chip-count">
                    {fmtNumber(counts[option.value] ?? 0)}
                  </span>
                ) : null}
              </Button>
            ))}
          </div>
        ) : null}

        <div className={`filter-grid${view === "sessions" ? " one" : ""}`}>
          <Select
            className="filter-select"
            size="small"
            allowClear
            showSearch
            optionFilterProp="label"
            placeholder="全部玩家"
            aria-label="按玩家筛选"
            value={filters.player || undefined}
            options={playerOptions}
            onChange={(value?: string) =>
              onFiltersChange({ ...filters, player: value ?? "" })
            }
          />
          {view === "requests" ? (
            <>
              <Select
                className="filter-select"
                size="small"
                value={filters.range || "all"}
                options={RANGE_OPTIONS}
                aria-label="按时间范围筛选"
                onChange={(value: string) =>
                  onFiltersChange({
                    ...filters,
                    range: value === "all" ? "" : value,
                  })
                }
              />
              <Select
                className="filter-select"
                size="small"
                value={filters.duration || "all"}
                options={DURATION_OPTIONS}
                aria-label="按耗时筛选"
                onChange={(value: string) =>
                  onFiltersChange({
                    ...filters,
                    duration: value === "all" ? "" : value,
                  })
                }
              />
            </>
          ) : null}
        </div>
      </div>

      <div className="list-head">
        <span>{countText}</span>
        <span>{loading ? "加载中…" : filters.q ? "搜索中" : ""}</span>
      </div>

      <div className="side-scroll">
        {view === "sessions" ? (
          <SessionList
            sessions={sessions}
            loading={sessionsLoading}
            query={filters.q}
            selected={selectedSession}
            onSelect={onSelectSession}
          />
        ) : (
          <RequestList
            items={requests}
            loading={requestsLoading}
            selectedId={selectedRequestId}
            newIds={newIds}
            onSelect={onSelectRequest}
          />
        )}
      </div>

      {loaded < total ? (
        <div className="load-more-wrap">
          <Button block onClick={onLoadMore} loading={loading}>
            加载更多
          </Button>
        </div>
      ) : null}
    </div>
  );
}
