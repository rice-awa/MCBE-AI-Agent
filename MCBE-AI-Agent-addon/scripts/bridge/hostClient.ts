/**
 * MCBEWS/2 endpoint client used by the product addon.
 *
 * The SDK hands every capability handler a `context.client`, which can issue
 * reverse requests and open request streams on the admitted peer. This module
 * keeps the client for the current connection, wraps the host business
 * methods, and owns the single `host.events` subscription.
 *
 * It deliberately does not import the SDK codec or transport: those stay in
 * `mcbe-ws-sdk`. The structural types below describe only what this module uses.
 */

export type HostError = { code: string; message: string };

export type SubmitChatResult = {
  ok: boolean;
  accepted: boolean;
  reason: string;
  response_id: string | null;
  error?: HostError;
};

export type SessionResult = {
  ok: boolean;
  action: string;
  data: Record<string, unknown>;
  error?: HostError;
};

/** Conversation actions understood by the host. `switch` was renamed to `resume`. */
export type SessionAction = "list" | "new" | "clear" | "resume" | "history";

/** One conversation entry returned by `host.session.request` (`action: "list"`). */
export type SessionConversationInfo = {
  id: string;
  /** Per-player numeric id assigned by the host; the preferred display token. */
  numeric_id?: number | null;
  /** Opaque host token (string); display fallback when `numeric_id` is missing. */
  short_id?: string;
  title: string;
  message_count: number;
  is_active: boolean;
  updated_at?: string | null;
};

/** One user/assistant line returned by `history`. */
export type SessionHistoryMessage = {
  role: "user" | "assistant";
  content: string;
  /** Host timestamp normalised to epoch milliseconds. */
  createdAt?: number;
};

export type SessionHistory = {
  conversationId: string;
  numericId: number | null;
  title: string;
  messages: SessionHistoryMessage[];
};

export type SessionHistoryResult = {
  ok: boolean;
  action: string;
  history: SessionHistory | null;
  error?: HostError;
};

export type HostEventItem = Record<string, unknown>;

/** The parts of the SDK `V2CapabilityClient` this module depends on. */
export type StreamHandle = AsyncIterable<unknown> & { cancel?: () => void };

export type V2ClientLike = {
  request(method: string, params: unknown): Promise<Record<string, unknown>>;
  notify?(method: string, params: unknown): Promise<void>;
  stream(method: string, params: unknown): Promise<StreamHandle>;
};

let currentClient: V2ClientLike | null = null;
let eventStream: StreamHandle | null = null;
let eventGeneration = 0;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function text(value: unknown): string | undefined {
  return typeof value === "string" ? value : undefined;
}

/** Normalize the host's structured error object without trusting its type. */
function normalizeHostError(value: unknown): HostError | undefined {
  if (!isRecord(value)) return undefined;
  const code = text(value.code) ?? "UNKNOWN_ERROR";
  return { code, message: text(value.message) ?? code };
}

/** Map a thrown SDK/client error to the same structured shape the UI handles. */
export function toHostError(error: unknown): HostError {
  if (isRecord(error)) {
    const code = text(error.code);
    const message = text(error.message);
    if (code) return { code, message: message ?? code };
    const name = text(error.name);
    if (name === "RequestTimeoutError" || message === "request timed out") {
      return { code: "TIMEOUT", message: message ?? "request timed out" };
    }
    if (name === "RequestClosedError" || message === "endpoint closed" || message === "request cancelled") {
      return { code: "CONNECTION_CLOSED", message: message ?? "connection closed" };
    }
  }
  if (error instanceof Error) return { code: "REQUEST_FAILED", message: error.message || "request failed" };
  return { code: "REQUEST_FAILED", message: "request failed" };
}

export const LOGIN_HINT = "尚未登录，请先在聊天框发送 #login <password>";

export function formatHostError(error: HostError | undefined): string {
  if (error?.code === "UNAUTHORIZED") return LOGIN_HINT;
  return error ? `${error.code}: ${error.message}` : "未知错误";
}

/** Accept an integer or numeric string; anything else is treated as missing. */
export function parseNumericId(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) {
    return Math.max(0, Math.floor(value));
  }
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (!trimmed) return null;
    const parsed = Number(trimmed);
    if (Number.isFinite(parsed)) return Math.max(0, Math.floor(parsed));
  }
  return null;
}

function timestampOf(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return Math.max(0, Math.floor(value));
  if (typeof value === "string" && value.trim()) {
    const parsed = Date.parse(value);
    return Number.isNaN(parsed) ? null : parsed;
  }
  return null;
}

function normalizeConversationInfo(value: unknown): SessionConversationInfo | null {
  if (!isRecord(value)) return null;
  const id = text(value.id)?.trim();
  if (!id) return null;
  const messageCount =
    typeof value.message_count === "number" && Number.isFinite(value.message_count)
      ? Math.max(0, Math.floor(value.message_count))
      : 0;
  return {
    id,
    numeric_id: parseNumericId(value.numeric_id),
    short_id: text(value.short_id),
    title: text(value.title) ?? "",
    message_count: messageCount,
    is_active: value.is_active === true,
    updated_at: text(value.updated_at) ?? null,
  };
}

/** Normalise the `data.conversations` array returned by `action: "list"`. */
export function parseSessionConversations(data: Record<string, unknown>): SessionConversationInfo[] {
  const raw = data.conversations;
  if (!Array.isArray(raw)) return [];
  return raw
    .map(normalizeConversationInfo)
    .filter((conversation): conversation is SessionConversationInfo => conversation !== null);
}

function normalizeHistoryMessage(value: unknown): SessionHistoryMessage | null {
  if (!isRecord(value)) return null;
  const role = value.role === "user" || value.role === "assistant" ? value.role : null;
  const content = text(value.content);
  if (!role || content === undefined) return null;
  const createdAt = timestampOf(value.created_at ?? value.createdAt);
  return {
    role,
    content,
    ...(createdAt !== null ? { createdAt } : {}),
  };
}

/** Store the client of the current admitted connection. */
export function bind(client: V2ClientLike): void {
  currentClient = client;
}

/** Forget the current client and stop consuming its event stream. */
export function clear(): void {
  cancelEventStream();
  currentClient = null;
}

export function isReady(): boolean {
  return currentClient !== null;
}

/** @internal Exposed for tests and diagnostics only. */
export function getClient(): V2ClientLike | null {
  return currentClient;
}

function cancelEventStream(): void {
  eventGeneration += 1;
  const stream = eventStream;
  eventStream = null;
  try {
    stream?.cancel?.();
  } catch {
    // Cancelling an already closed stream is not an error.
  }
}

/**
 * The SDK's `request()` resolves with the whole MCBEWS/2 response envelope
 * (`{v, kind, id, result, meta}`); the host's business payload is `result`.
 */
function unwrapResult(response: Record<string, unknown>): Record<string, unknown> {
  const result = (response as { result?: unknown }).result;
  return isRecord(result) ? result : {};
}

function normalizeSubmit(result: Record<string, unknown>): SubmitChatResult {
  const ok = result.ok === true;
  const accepted = result.accepted === true;
  const responseId = text(result.response_id) ?? null;
  const error = ok ? undefined : normalizeHostError(result.error);
  const reason = text(result.reason) ?? (ok ? (accepted ? "ACCEPTED" : "REJECTED") : (error?.code ?? "REQUEST_FAILED"));
  return {
    ok,
    accepted,
    reason,
    response_id: responseId,
    ...(error ? { error } : {}),
  };
}

/**
 * Submit one chat turn. The host returns immediately; the model runs in the
 * background and its output arrives on the `host.events` stream.
 *
 * The host owns the active conversation for this connection, so the local id
 * is advisory: it is sent only when present and no `"default"` placeholder is
 * invented for a session the host has not created.
 */
export async function submitChat(
  playerName: string,
  conversationId: string | undefined,
  message: string
): Promise<SubmitChatResult> {
  const client = currentClient;
  if (!client) {
    return { ok: false, accepted: false, reason: "BRIDGE_NOT_READY", response_id: null };
  }
  const params: Record<string, unknown> = { player_name: playerName, message };
  const localConversationId = conversationId?.trim();
  if (localConversationId) params.conversation_id = localConversationId;
  try {
    const response = await client.request("host.chat.submit", params);
    return normalizeSubmit(unwrapResult(response));
  } catch (error) {
    const hostError = toHostError(error);
    return { ok: false, accepted: false, reason: hostError.code, response_id: null, error: hostError };
  }
}

/** Run one conversation-management action against the host. */
export async function requestSession(
  playerName: string,
  action: SessionAction,
  conversationId?: string
): Promise<SessionResult> {
  const client = currentClient;
  if (!client) {
    return {
      ok: false,
      action,
      data: {},
      error: { code: "BRIDGE_NOT_READY", message: "bridge is not ready" },
    };
  }
  const params: Record<string, unknown> = {
    player_name: playerName,
    action,
  };
  if (conversationId?.trim()) params.conversation_id = conversationId.trim();

  try {
    const response = await client.request("host.session.request", params);
    const result = unwrapResult(response);
    const ok = result.ok === true;
    const error = ok ? undefined : normalizeHostError(result.error);
    return {
      ok,
      action: text(result.action) ?? action,
      data: isRecord(result.data) ? result.data : {},
      ...(error ? { error } : {}),
    };
  } catch (requestError) {
    return { ok: false, action, data: {}, error: toHostError(requestError) };
  }
}

/**
 * Fetch the host's authoritative transcript for a conversation.
 *
 * Only user/assistant text is returned; system and tool lines stay on the host.
 */
export async function requestSessionHistory(
  playerName: string,
  conversationId?: string
): Promise<SessionHistoryResult> {
  const result = await requestSession(playerName, "history", conversationId);
  if (!result.ok) {
    return {
      ok: false,
      action: result.action,
      history: null,
      ...(result.error ? { error: result.error } : {}),
    };
  }
  const data = result.data;
  const id = text(data.conversation_id)?.trim() || conversationId?.trim() || "";
  const rawMessages = Array.isArray(data.messages) ? data.messages : [];
  const messages = rawMessages
    .map(normalizeHistoryMessage)
    .filter((message): message is SessionHistoryMessage => message !== null);
  return {
    ok: true,
    action: result.action,
    history: {
      conversationId: id,
      numericId: parseNumericId(data.numeric_id),
      title: text(data.title) ?? "",
      messages,
    },
  };
}

/**
 * Subscribe to the connection-level event stream. The stream is consumed even
 * while no panel is open, so history keeps being written to DynamicProperty.
 * Calling this again (for example after `host.ready` on reconnect) cancels the
 * previous subscription; items from a superseded stream are discarded.
 */
export function openEvents(onItem: (item: HostEventItem) => void, onClose?: (error?: unknown) => void): void {
  const client = currentClient;
  cancelEventStream();
  const generation = eventGeneration;
  if (!client) {
    onClose?.();
    return;
  }

  void (async () => {
    let stream: StreamHandle;
    try {
      stream = await client.stream("host.events", {});
    } catch (error) {
      if (generation === eventGeneration) onClose?.(error);
      return;
    }

    if (generation !== eventGeneration) {
      try {
        stream.cancel?.();
      } catch {
        // Superseded before it was observed; nothing else to do.
      }
      return;
    }
    eventStream = stream;

    try {
      for await (const item of stream) {
        if (generation !== eventGeneration) break;
        if (isRecord(item)) onItem(item);
      }
      if (generation === eventGeneration) onClose?.();
    } catch (error) {
      if (generation === eventGeneration) onClose?.(error);
    } finally {
      if (generation === eventGeneration) eventStream = null;
    }
  })();
}

/** @internal Reset module state between tests. */
export function resetHostClientForTests(): void {
  cancelEventStream();
  currentClient = null;
}
