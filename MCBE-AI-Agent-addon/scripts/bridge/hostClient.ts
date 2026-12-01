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

/** One conversation entry returned by `host.session.request` (`action: "list"`). */
export type SessionConversationInfo = {
  id: string;
  /** Opaque host token (string), not a number. */
  short_id?: string;
  title: string;
  message_count: number;
  is_active: boolean;
  updated_at?: string | null;
};

/** One saved-session entry returned by `host.session.request` (`action: "saved"`). */
export type SessionSavedInfo = {
  session_id: string;
  short_id?: string;
  title: string;
  message_count: number;
  /** Host timestamps this as `saved_at`; `updated_at` is tolerated. */
  saved_at?: string | null;
  updated_at?: string | null;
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

export function formatHostError(error: HostError | undefined): string {
  return error ? `${error.code}: ${error.message}` : "未知错误";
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
  try {
    const response = await client.request("host.chat.submit", {
      player_name: playerName,
      conversation_id: conversationId?.trim() || "default",
      message,
    });
    return normalizeSubmit(unwrapResult(response));
  } catch (error) {
    const hostError = toHostError(error);
    return { ok: false, accepted: false, reason: hostError.code, response_id: null, error: hostError };
  }
}

/** Run one conversation-management action against the host. */
export async function requestSession(
  playerName: string,
  action: string,
  conversationId?: string,
  sessionId?: string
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
  if (sessionId?.trim()) params.session_id = sessionId.trim();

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
