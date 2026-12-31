/**
 * 审计 API 客户端。全部是 GET；SSE 走 `/api/events`（见 store.ts）。
 * 轨迹相关类型来自 src/types.ts（前后端唯一契约），这里只放响应信封。
 */
import type {
  CacheUsage,
  Injection,
  InstructionMeta,
  PartSemantic,
  RequestRecord,
  SessionDetailResponse,
  SessionSummary,
  TrajectoryResponse,
  TrajectoryStep,
} from "./types";

export interface StatsResponse {
  total: number;
  ok: number;
  error: number;
  running: number;
  incomplete: number;
  avg_duration_ms: number | null;
  p95_duration_ms: number | null;
  latest_started_at: number | null;
  input_tokens: number;
  output_tokens: number;
}

export type TokenPair = CacheUsage & Pick<StatsResponse, "input_tokens" | "output_tokens">;
export type Ranking = TokenPair & { name: string };
export interface UsageResponse extends TokenPair {
  reasoning_tokens: number | null;
  cost: number | null;
  series: (TokenPair & { time: number })[];
  players: Ranking[];
  models: Ranking[];
  sessions: (TokenPair & Pick<SessionSummary, "player" | "conversation">)[];
  filters: { players: string[]; models: string[] };
}

export interface MetaResponse {
  db: string;
  facets: { players: string[]; providers: string[]; models: string[] };
  stats: StatsResponse;
}

export interface SessionsResponse {
  items: SessionSummary[];
  total: number;
  limit: number;
  offset: number;
}

export interface RequestsResponse {
  items: RequestRecord[];
  total: number;
  limit: number;
  offset: number;
}

export interface SessionParams {
  limit?: number;
  offset?: number;
  player?: string;
  q?: string;
}

export interface RequestParams {
  limit?: number;
  offset?: number;
  player?: string;
  status?: string;
  provider?: string;
  q?: string;
  conversation?: string;
  min_duration_ms?: number;
  max_duration_ms?: number;
  since?: number;
  until?: number;
}

type Query = Record<string, string | number | undefined | null>;

async function getJson<T>(path: string, query?: Query, signal?: AbortSignal): Promise<T> {
  const params = new URLSearchParams();
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== null && value !== "") params.set(key, String(value));
    }
  }
  const qs = params.toString();
  const res = await fetch(qs ? `${path}?${qs}` : path, {
    signal,
    headers: { Accept: "application/json" },
  });
  if (!res.ok) {
    const body = await res.text().catch(() => "");
    throw new Error(`${res.status} ${res.statusText}${body ? `：${body.slice(0, 200)}` : ""}`);
  }
  return (await res.json()) as T;
}

const seg = (value: string) => encodeURIComponent(value);

export interface ContextPart {
  role?: string;
  message?: number;
  part?: number;
  value: unknown;
  injection?: Injection;
  semantic?: PartSemantic;
  instruction?: InstructionMeta | null;
}
export type Change = { op: "add" | "delete" | "replace"; old?: ContextPart; new?: ContextPart };
export interface ModelContext {
  span_id: string;
  previous?: string;
  turn_start?: number;
  output?: ContextPart[];
  values: Record<string, ContextPart[]>;
  missing: Record<string, string>;
  previous_missing?: Record<string, string>;
  changes?: Record<string, Change[]>;
}

export const api = {
  inspector: (requestId: string, span: string, signal: AbortSignal) =>
    getJson<Partial<TrajectoryStep>>(`/api/requests/${seg(requestId)}/context/${seg(span)}`, { format: "inspector" }, signal),
  context: (requestId: string, span: string, signal: AbortSignal) =>
    getJson<ModelContext>(`/api/requests/${seg(requestId)}/context/${seg(span)}`, undefined, signal),
  usage: (params: Query, signal: AbortSignal) => getJson<UsageResponse>("/api/usage", params, signal),
  meta: (signal?: AbortSignal) => getJson<MetaResponse>("/api/meta", undefined, signal),
  stats: (signal?: AbortSignal) => getJson<StatsResponse>("/api/stats", undefined, signal),
  sessions: (params: SessionParams = {}, signal?: AbortSignal) =>
    getJson<SessionsResponse>("/api/sessions", { ...params }, signal),
  session: (player: string, conversation: string, signal?: AbortSignal) =>
    getJson<SessionDetailResponse>(`/api/sessions/${seg(player)}/${seg(conversation)}`, undefined, signal),
  requests: (params: RequestParams = {}, signal?: AbortSignal) =>
    getJson<RequestsResponse>("/api/requests", { ...params }, signal),
  trajectory: (requestId: string, signal?: AbortSignal) =>
    getJson<TrajectoryResponse>(`/api/requests/${seg(requestId)}/trajectory`, { format: "ledger" }, signal),
};
