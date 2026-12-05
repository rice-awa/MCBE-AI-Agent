import type { RequestRecord, SessionSummary } from "./api";

export interface Filters {
  status: string;
  player: string;
  range: string;
  duration: string;
  q: string;
}

export const EMPTY_FILTERS: Filters = {
  status: "",
  player: "",
  range: "",
  duration: "",
  q: "",
};

export const STATUS_OPTIONS: Array<{ value: string; label: string }> = [
  { value: "", label: "全部" },
  { value: "ok", label: "成功" },
  { value: "error", label: "失败" },
  { value: "running", label: "运行中" },
  { value: "incomplete", label: "未完成" },
];

export const RANGE_OPTIONS = [
  { value: "all", label: "全部时间" },
  { value: "1", label: "最近 1 小时" },
  { value: "24", label: "最近 24 小时" },
  { value: "168", label: "最近 7 天" },
];

export const DURATION_OPTIONS = [
  { value: "all", label: "全部耗时" },
  { value: "slow", label: "超过 1 秒" },
  { value: "mid", label: "200ms - 1s" },
  { value: "fast", label: "少于 200ms" },
];

export function requestQueryFromFilters(filters: Filters): {
  q?: string;
  since?: number;
  minDurationMs?: number;
  maxDurationMs?: number;
} {
  const since = filters.range
    ? Date.now() / 1000 - Number(filters.range) * 3600
    : undefined;
  let minDurationMs: number | undefined;
  let maxDurationMs: number | undefined;
  if (filters.duration === "slow") minDurationMs = 1000;
  if (filters.duration === "fast") maxDurationMs = 200;
  if (filters.duration === "mid") {
    minDurationMs = 200;
    maxDurationMs = 1000;
  }
  return {
    q: filters.q || undefined,
    since,
    minDurationMs,
    maxDurationMs,
  };
}

/** Client-side filter used for SSE upserts (mirrors the baseline behaviour). */
export function matchesRequestFilters(request: RequestRecord, filters: Filters): boolean {
  if (filters.status && request.status !== filters.status) return false;
  if (filters.player && request.player !== filters.player) return false;
  if (filters.range) {
    const since = Date.now() / 1000 - Number(filters.range) * 3600;
    const started = Number(request.started_at || 0);
    if (!started || started < since) return false;
  }
  if (filters.duration) {
    const duration = Number(request.duration_ms);
    if (Number.isNaN(duration)) return false;
    if (filters.duration === "slow" && duration <= 1000) return false;
    if (filters.duration === "fast" && duration >= 200) return false;
    if (filters.duration === "mid" && (duration < 200 || duration > 1000)) return false;
  }
  if (filters.q) {
    const needle = filters.q.toLowerCase();
    const haystack = [
      request.player,
      request.model,
      request.provider,
      request.conversation,
      request.input_preview,
      request.output_text,
      request.id,
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    if (!haystack.includes(needle)) return false;
  }
  return true;
}

export function matchesSessionQuery(session: SessionSummary, query: string): boolean {
  if (!query) return true;
  const needle = query.toLowerCase();
  const haystack = [session.title, session.player, session.conversation]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  return haystack.includes(needle);
}
