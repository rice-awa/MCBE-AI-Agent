// Typed client for the stdlib audit HTTP API in tools/audit/server.py.
// Keep these shapes in sync with tools/audit/store.py.

export type ViewKey = "sessions" | "requests";
export type LiveState = "live" | "retry" | "off";
export type RequestStatus = "ok" | "error" | "running" | "incomplete" | string;

export interface RequestRecord {
  id: string;
  trace_id: string;
  agent_call_id: string | null;
  player: string | null;
  conversation: string | null;
  provider: string | null;
  model: string | null;
  status: RequestStatus;
  started_at: number | null;
  ended_at: number | null;
  duration_ms: number | null;
  input_tokens: number;
  output_tokens: number;
  error_code: string | null;
  error_message: string | null;
  input_preview: string | null;
  output_text: string | null;
  input_messages_json: unknown;
  system_prompt: string | null;
  tool_call_count: number;
  span_count: number;
  attributes_json: unknown;
  created_at: number;
  updated_at: number;
  updated_seq: number;
}

export interface SpanRecord {
  trace_id: string;
  span_id: string;
  request_id: string | null;
  parent_id: string | null;
  name: string;
  kind: string | null;
  scope: string | null;
  operation: string | null;
  status: string | null;
  start_ns: number;
  end_ns: number | null;
  attributes: Record<string, unknown>;
  events: unknown[];
}

export interface ToolView {
  span_id: string | null;
  name: string;
  call_id: unknown;
  status: string | null;
  duration_ms: number;
  arguments: unknown;
  result: unknown;
}

export interface ChatView {
  span_id: string | null;
  model: string | null;
  provider: string | null;
  input_tokens: number;
  output_tokens: number;
  duration_ms: number;
  status: string | null;
}

export interface AuditEvent {
  seq: number;
  type: string;
  payload: Record<string, unknown>;
  created_at: number;
}

export interface RequestDetail {
  request: RequestRecord;
  spans: SpanRecord[];
  events: AuditEvent[];
  messages: unknown[];
  tools: ToolView[];
  chats: ChatView[];
}

export interface SessionSummary {
  player: string;
  conversation: string;
  title: string;
  turn_count: number;
  first_activity_at: number | null;
  last_activity_at: number | null;
  ok_count: number;
  error_count: number;
  input_tokens: number;
  output_tokens: number;
}

export interface SessionTurn {
  id: string;
  run_id: string;
  player: string;
  conversation: string;
  status: RequestStatus;
  input_preview: string | null;
  output_preview: string | null;
  started_at: number | null;
  ended_at: number | null;
  duration_ms: number | null;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  error_code: string | null;
  error_message: string | null;
  trace_id: string;
  created_at: number;
}

export interface SessionDetail {
  session: SessionSummary;
  turns: SessionTurn[];
}

export interface AuditStats {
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

export interface Facets {
  players: string[];
  providers: string[];
  models: string[];
}

export interface AuditMeta {
  db: string;
  facets: Facets;
  stats: AuditStats;
}

export interface Paged<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface SessionQuery {
  limit?: number;
  offset?: number;
  player?: string;
}

export interface RequestQuery {
  limit?: number;
  offset?: number;
  player?: string;
  status?: string;
  q?: string;
  since?: number;
  until?: number;
  min_duration_ms?: number;
  max_duration_ms?: number;
}

export interface LivePayload {
  seq: number;
  event: string;
  request: RequestRecord | null;
}

export interface SessionKey {
  player: string;
  conversation: string;
}

type QueryValue = string | number | undefined | null;

function toQueryString(params: Record<string, QueryValue>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "") continue;
    search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function getJson<T>(path: string): Promise<T> {
  const response = await fetch(path, { cache: "no-store" });
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try {
      const body = (await response.json()) as { error?: unknown };
      if (typeof body.error === "string" && body.error) message = body.error;
    } catch {
      // Non-JSON error body: keep the HTTP status text.
    }
    throw new ApiError(message, response.status);
  }
  return (await response.json()) as T;
}

export const api = {
  meta: () => getJson<AuditMeta>("/api/meta"),
  stats: () => getJson<AuditStats>("/api/stats"),
  sessions: (query: SessionQuery = {}) =>
    getJson<Paged<SessionSummary>>(
      `/api/sessions${toQueryString({
        limit: query.limit,
        offset: query.offset,
        player: query.player,
      })}`,
    ),
  session: (player: string, conversation: string) =>
    getJson<SessionDetail>(
      `/api/sessions/${encodeURIComponent(player)}/${encodeURIComponent(conversation)}`,
    ),
  requests: (query: RequestQuery = {}) =>
    getJson<Paged<RequestRecord>>(
      `/api/requests${toQueryString({
        limit: query.limit,
        offset: query.offset,
        player: query.player,
        status: query.status,
        q: query.q,
        since: query.since,
        until: query.until,
        min_duration_ms: query.min_duration_ms,
        max_duration_ms: query.max_duration_ms,
      })}`,
    ),
  request: (id: string) =>
    getJson<RequestDetail>(`/api/requests/${encodeURIComponent(id)}`),
};

export function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) return error.message;
  return String(error);
}

export function sessionKey(item: SessionKey): string {
  return `${item.player}\u0000${item.conversation}`;
}

export function sameSession(
  left: SessionKey | null,
  right: SessionKey | null,
): boolean {
  if (!left || !right) return false;
  return left.player === right.player && left.conversation === right.conversation;
}
