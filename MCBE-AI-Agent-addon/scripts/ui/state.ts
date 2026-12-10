import type { HistoryItem } from "./history";
import type { AgentUiStats } from "./stats";

/** Persisted DDUI state schema version. Local format; not a wire version. */
export const DDUI_PERSISTENCE_VERSION = 2 as const;

export type BridgeStatus = "disconnected" | "connecting" | "ready" | "sent" | "error";

export type ObservableLike<T> = {
  getData(): T;
  setData(value: T): void;
};

// ── v1 Settings (legacy, read-only) ──

export type AgentUiSettings = {
  maxHistoryItems: number;
  showToolEvents: boolean;
  responsePreviewLength: number;
};

// ── v2 Settings ──
//
// Only `showToolEvents` remains a real DDUI preference: turn persistence and
// delivery are owned by the host, so the old `autoSaveHistory` and
// `defaultDelivery` toggles were removed rather than left inert.

export type AgentUiSettingsV2 = {
  showToolEvents: boolean;
};

// ── Conversation Bucket (v2) ──

export type ConversationBucket = {
  id: string;
  /** Per-player numeric id assigned by the host; preferred for display. */
  numericId?: number;
  /** Host-provided short conversation token; opaque string, display fallback. */
  shortLabel: string;
  title: string;
  history: HistoryItem[];
  lastActiveAt: number;
};

// ── v1 State (legacy) ──

export type AgentUiState = {
  bridgeStatus: ObservableLike<BridgeStatus>;
  lastPrompt: ObservableLike<string>;
  lastResponsePreview: ObservableLike<string>;
  history: HistoryItem[];
  settings: AgentUiSettings;
  stats: AgentUiStats;
  refreshConversation?: () => void;

  // Streaming fields (added in v2, optional presence in v1 for type compatibility)
  isStreaming?: boolean;
  streamingConversationId?: string | null;
  streamingChars?: number;
  activeConversationId?: string;
};

// ── v2 State (new) ──

export type AgentUiStateV2 = {
  version: 2;
  activeConversationId: string;
  conversations: Record<string, ConversationBucket>;
  conversationOrder: string[];
  settings: AgentUiSettingsV2;
  stats: AgentUiStats;

  // v1-compat observables (still needed for DDUI panel refresh)
  bridgeStatus: ObservableLike<BridgeStatus>;
  lastPrompt: ObservableLike<string>;
  lastResponsePreview: ObservableLike<string>;

  // Streaming state
  isStreaming: boolean;
  streamingConversationId: string | null;
  streamingChars: number;
  /** 实时流式文本内容（用于打字机效果展示） */
  streamingText: string;
  refreshConversation?: () => void;
};

export type AgentUiStateInput = Partial<{
  bridgeStatus: BridgeStatus;
  lastPrompt: string;
  lastResponsePreview: string;
  history: HistoryItem[];
  settings: Partial<AgentUiSettings>;
  stats: Partial<AgentUiStats>;
}>;

// ── Defaults ──

export const DEFAULT_AGENT_UI_SETTINGS: AgentUiSettings = {
  maxHistoryItems: 30,
  showToolEvents: true,
  responsePreviewLength: 120,
};

export const DEFAULT_AGENT_UI_SETTINGS_V2: AgentUiSettingsV2 = {
  showToolEvents: false,
};

export const DEFAULT_AGENT_UI_STATS: AgentUiStats = {
  openCount: 0,
  sentCount: 0,
  localHistoryCount: 0,
  responseChunkCount: 0,
  lastOpenedAt: 0,
  lastSentAt: 0,
  totalInputTokens: 0,
  totalOutputTokens: 0,
  totalTokensCombined: 0,
  sessionInputTokens: 0,
  sessionOutputTokens: 0,
  sessionTokensCombined: 0,
  roundInputTokens: 0,
  roundOutputTokens: 0,
  roundTokensCombined: 0,
  totalMessages: 0,
};

// ── Utility ──

function createObservable<T>(initialValue: T): ObservableLike<T> {
  let value = initialValue;
  return {
    getData(): T {
      return value;
    },
    setData(nextValue: T): void {
      value = nextValue;
    },
  };
}

/**
 * Create a v1 AgentUiState (legacy).
 */
export function createAgentUiState(initialState: AgentUiStateInput = {}): AgentUiState {
  const settings = {
    ...DEFAULT_AGENT_UI_SETTINGS,
    ...initialState.settings,
  };
  const history = [...(initialState.history ?? [])].slice(-settings.maxHistoryItems);
  const initialStats = {
    ...DEFAULT_AGENT_UI_STATS,
    ...initialState.stats,
  };

  return {
    bridgeStatus: createObservable<BridgeStatus>(initialState.bridgeStatus ?? "disconnected"),
    lastPrompt: createObservable(initialState.lastPrompt ?? ""),
    lastResponsePreview: createObservable(initialState.lastResponsePreview ?? ""),
    history,
    settings,
    stats: {
      ...initialStats,
      localHistoryCount: Math.min(initialStats.localHistoryCount, history.length),
    },
  };
}

/**
 * Create a v2 AgentUiStateV2 with per-conversation buckets.
 */
export function createAgentUiStateV2(): AgentUiStateV2 {
  const defaultBucket: ConversationBucket = {
    id: "default",
    shortLabel: "",
    title: "默认会话",
    history: [],
    lastActiveAt: Date.now(),
  };

  return {
    version: DDUI_PERSISTENCE_VERSION,
    activeConversationId: "default",
    conversations: {
      default: defaultBucket,
    },
    conversationOrder: ["default"],
    settings: { ...DEFAULT_AGENT_UI_SETTINGS_V2 },
    stats: { ...DEFAULT_AGENT_UI_STATS },

    bridgeStatus: createObservable<BridgeStatus>("disconnected"),
    lastPrompt: createObservable(""),
    lastResponsePreview: createObservable(""),

    isStreaming: false,
    streamingConversationId: null,
    streamingChars: 0,
    streamingText: "",
  };
}

/**
 * Display token for a conversation bucket.
 *
 * The host's per-player numeric id is authoritative; the opaque short token is
 * only a fallback for conversations synced from older hosts.
 */
export function bucketDisplayId(bucket: ConversationBucket | undefined): string {
  if (!bucket) return "";
  if (typeof bucket.numericId === "number" && Number.isFinite(bucket.numericId)) {
    return `#${Math.max(0, Math.floor(bucket.numericId))}`;
  }
  return bucket.shortLabel ? `#${bucket.shortLabel}` : "";
}

/**
 * Get the active conversation bucket from state.
 * Falls back to "default" bucket if active conversation not found.
 */
export function getActiveBucket(state: AgentUiStateV2): ConversationBucket {
  const bucket = state.conversations[state.activeConversationId];
  if (!bucket) {
    return (
      state.conversations["default"] ?? {
        id: "default",
        shortLabel: "",
        title: "",
        history: [],
        lastActiveAt: Date.now(),
      }
    );
  }
  return bucket;
}
