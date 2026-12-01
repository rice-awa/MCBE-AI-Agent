/**
 * Apply `host.events` stream items to the DDUI state and persisted history.
 *
 * The stream is connection-scoped and consumed even when no panel is open, so
 * a reply that finishes while the player has the UI closed is still written to
 * the player's DynamicProperty history. Panel refresh only happens when the
 * player currently has an active UI state for that conversation.
 */
import { world } from "@minecraft/server";
import type { Player } from "@minecraft/server";

import { appendHistoryItem, createHistoryId } from "../ui/history";
import type { HistoryItem } from "../ui/history";
import type { AgentUiStateV2, BridgeStatus, ConversationBucket } from "../ui/state";
import { PERSISTED_HISTORY_LIMIT, loadAgentUiState, saveAgentUiState } from "../ui/storage";
import { recordTokenUsage } from "../ui/stats";

type Usage = { i: number; o: number };

type StreamingBuffer = {
  playerName: string;
  conversationId: string;
  responseId: string;
  text: string;
  startedAt: number;
};

const activeUiStates = new Map<string, AgentUiStateV2>();
const activePlayerNames = new Map<string, string>();
const streamingBuffers = new Map<string, StreamingBuffer>();
const finalizedResponses = new Set<string>();
const MAX_TRACKED_RESPONSES = 512;
const MAX_STREAMING_BUFFERS = 128;

/** Bounded bookkeeping so a long-lived world cannot grow these maps forever. */
function pruneMap(map: Map<string, unknown>, limit: number): void {
  while (map.size > limit) {
    const oldest = map.keys().next().value;
    if (oldest === undefined) return;
    map.delete(oldest);
  }
}

function pruneSet(set: Set<string>, limit: number): void {
  while (set.size > limit) {
    const oldest = set.values().next().value;
    if (oldest === undefined) return;
    set.delete(oldest);
  }
}

/** Register an active UI facade for one owning player. */
export function setActiveUiState(playerId: string, uiState: AgentUiStateV2, playerName?: string): void {
  activeUiStates.set(playerId, uiState);
  if (playerName) activePlayerNames.set(playerId, playerName);
}

/** Drop one player's facade. Pending stream buffers keep receiving events. */
export function clearActiveUiState(playerId: string): void {
  const state = activeUiStates.get(playerId);
  if (state) {
    state.isStreaming = false;
    state.streamingConversationId = null;
    state.streamingChars = 0;
    state.streamingText = "";
  }
  activeUiStates.delete(playerId);
  activePlayerNames.delete(playerId);
}

/** @internal Reset module state between tests. */
export function resetHostSyncForTests(): void {
  activeUiStates.clear();
  activePlayerNames.clear();
  streamingBuffers.clear();
  finalizedResponses.clear();
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asText(value: unknown): string | undefined {
  return typeof value === "string" ? value : undefined;
}

function conversationIdOf(value: unknown): string {
  const id = asText(value)?.trim();
  return id || "default";
}

function responseIdOf(value: unknown): string {
  return asText(value)?.trim() || "unknown";
}

function streamKey(playerName: string, conversationId: string, responseId: string): string {
  return `${playerName}\u0000${conversationId}\u0000${responseId}`;
}

function findPlayer(playerName: string): Player | undefined {
  return world.getAllPlayers().find((candidate) => candidate.name === playerName) as Player | undefined;
}

function activeStateFor(player: Player | undefined): AgentUiStateV2 | undefined {
  return player ? activeUiStates.get(player.id) : undefined;
}

function normalizeUsage(value: unknown): Usage | null {
  if (!isRecord(value)) return null;
  const input = typeof value.i === "number" && Number.isFinite(value.i) ? Math.max(0, Math.floor(value.i)) : 0;
  const output = typeof value.o === "number" && Number.isFinite(value.o) ? Math.max(0, Math.floor(value.o)) : 0;
  if (input === 0 && output === 0) return null;
  return { i: input, o: output };
}

function ensureBucket(uiState: AgentUiStateV2, conversationId: string): ConversationBucket {
  const existing = uiState.conversations[conversationId];
  if (existing) return existing;
  const bucket: ConversationBucket = {
    id: conversationId,
    shortLabel: "",
    title: "",
    history: [],
    lastActiveAt: Date.now(),
  };
  uiState.conversations[conversationId] = bucket;
  if (!uiState.conversationOrder.includes(conversationId)) uiState.conversationOrder.push(conversationId);
  return bucket;
}

function appendToState(uiState: AgentUiStateV2, conversationId: string, item: HistoryItem): void {
  const bucket = ensureBucket(uiState, conversationId);
  bucket.history = appendHistoryItem(bucket.history, item, PERSISTED_HISTORY_LIMIT);
  bucket.lastActiveAt = Date.now();
}

function assistantItem(content: string, createdAt: number): HistoryItem {
  return {
    id: createHistoryId("py", createdAt),
    role: "assistant",
    content,
    createdAt,
    source: "python",
  };
}

function systemItem(content: string, createdAt: number): HistoryItem {
  return {
    id: createHistoryId("sys", createdAt),
    role: "system",
    content,
    createdAt,
    source: "system",
  };
}

function clearStreamingPreview(uiState: AgentUiStateV2, conversationId: string): void {
  if (conversationId !== uiState.activeConversationId) return;
  uiState.isStreaming = false;
  uiState.streamingConversationId = null;
  uiState.streamingChars = 0;
  uiState.streamingText = "";
}

function previewText(content: string): string {
  return content.length > 120 ? `${content.slice(0, 120)}...` : content;
}

function applyStreamingPreview(playerName: string, conversationId: string, content: string): void {
  const player = findPlayer(playerName);
  const uiState = activeStateFor(player);
  if (!uiState || conversationId !== uiState.activeConversationId) return;
  uiState.isStreaming = true;
  uiState.streamingConversationId = conversationId;
  uiState.streamingChars = Array.from(content).length;
  uiState.streamingText = content;
  uiState.bridgeStatus.setData("connecting");
  const display = `${previewText(content)}▌`;
  uiState.lastResponsePreview.setData(display);
  uiState.refreshConversation?.();
}

/**
 * Finalize exactly once per `(player, conversation, response)`.
 *
 * If the player has an active UI state the in-memory state is updated and
 * saved; otherwise the persisted state is loaded, updated and saved. The two
 * paths never both write, so usage is counted once.
 */
function finalizeAssistantReply(
  playerName: string,
  conversationId: string,
  content: string,
  usage: Usage | null,
  startedAt: number
): void {
  const player = findPlayer(playerName);
  const uiState = activeStateFor(player);

  if (uiState) {
    appendToState(uiState, conversationId, assistantItem(content, startedAt));
    if (usage) uiState.stats = recordTokenUsage(uiState.stats, usage.i, usage.o);
    uiState.bridgeStatus.setData("ready");
    if (conversationId === uiState.activeConversationId) {
      uiState.lastResponsePreview.setData(previewText(content));
    }
    clearStreamingPreview(uiState, conversationId);
    uiState.refreshConversation?.();
    if (player) saveAgentUiState(player, uiState);
    return;
  }

  if (!player) return;
  try {
    const persisted = loadAgentUiState(player);
    appendToState(persisted, conversationId, assistantItem(content, startedAt));
    if (usage) persisted.stats = recordTokenUsage(persisted.stats, usage.i, usage.o);
    persisted.bridgeStatus.setData("ready");
    persisted.lastResponsePreview.setData(previewText(content));
    saveAgentUiState(player, persisted);
  } catch {
    // DynamicProperty is an external boundary; the in-memory stream still ran.
  }
}

function finalizeSystemLine(playerName: string, conversationId: string, content: string): void {
  const player = findPlayer(playerName);
  const uiState = activeStateFor(player);
  if (uiState) {
    appendToState(uiState, conversationId, systemItem(content, Date.now()));
    clearStreamingPreview(uiState, conversationId);
    uiState.refreshConversation?.();
    if (player) saveAgentUiState(player, uiState);
    return;
  }
  if (!player) return;
  try {
    const persisted = loadAgentUiState(player);
    appendToState(persisted, conversationId, systemItem(content, Date.now()));
    saveAgentUiState(player, persisted);
  } catch {
    // Best effort; the player was already notified through chat.
  }
}

function handleTextDelta(item: Record<string, unknown>): void {
  const playerName = asText(item.player_name);
  if (!playerName) return;
  const conversationId = conversationIdOf(item.conversation_id);
  const responseId = responseIdOf(item.response_id);
  const delta = asText(item.text) ?? "";
  if (!delta) return;

  const key = streamKey(playerName, conversationId, responseId);
  // A late delta must not revive a response that already reached a terminal
  // event; doing so would leave the panel stuck in the streaming state.
  if (finalizedResponses.has(key)) return;
  const buffer = streamingBuffers.get(key) ?? {
    playerName,
    conversationId,
    responseId,
    text: "",
    startedAt: Date.now(),
  };
  buffer.text += delta;
  streamingBuffers.set(key, buffer);
  pruneMap(streamingBuffers, MAX_STREAMING_BUFFERS);
  applyStreamingPreview(playerName, conversationId, buffer.text);
}

function handleTextDone(item: Record<string, unknown>): void {
  const playerName = asText(item.player_name);
  if (!playerName) return;
  const conversationId = conversationIdOf(item.conversation_id);
  const responseId = responseIdOf(item.response_id);
  const key = streamKey(playerName, conversationId, responseId);
  if (finalizedResponses.has(key)) return;
  finalizedResponses.add(key);
  pruneSet(finalizedResponses, MAX_TRACKED_RESPONSES);

  const buffer = streamingBuffers.get(key);
  streamingBuffers.delete(key);
  const content = asText(item.text) ?? buffer?.text ?? "";
  const usage = normalizeUsage(item.usage);

  if (content) {
    finalizeAssistantReply(playerName, conversationId, content, usage, buffer?.startedAt ?? Date.now());
  } else {
    const player = findPlayer(playerName);
    const uiState = activeStateFor(player);
    if (uiState) {
      if (usage) uiState.stats = recordTokenUsage(uiState.stats, usage.i, usage.o);
      clearStreamingPreview(uiState, conversationId);
      uiState.refreshConversation?.();
    } else if (usage && player) {
      // Usage still belongs to the player even when the response carried no
      // text and the panel is closed.
      try {
        const persisted = loadAgentUiState(player);
        persisted.stats = recordTokenUsage(persisted.stats, usage.i, usage.o);
        saveAgentUiState(player, persisted);
      } catch {
        // DynamicProperty is an external boundary; nothing to surface.
      }
    }
  }
}

function handleTextFailed(item: Record<string, unknown>): void {
  const playerName = asText(item.player_name);
  if (!playerName) return;
  const conversationId = conversationIdOf(item.conversation_id);
  const key = streamKey(playerName, conversationId, responseIdOf(item.response_id));
  // Completion and failure are terminal; a duplicate or late terminal event
  // must not append another line or re-notify the player.
  if (finalizedResponses.has(key)) return;
  streamingBuffers.delete(key);
  finalizedResponses.add(key);
  pruneSet(finalizedResponses, MAX_TRACKED_RESPONSES);

  const code = asText(item.code) ?? "FAILED";
  const message = asText(item.message) ?? "AI 回复失败";
  const player = findPlayer(playerName);
  const uiState = activeStateFor(player);
  if (uiState) {
    uiState.bridgeStatus.setData("error");
    clearStreamingPreview(uiState, conversationId);
  }
  // The host already tellraws the failure to the requesting player, so this
  // only records a visible line in the DDUI history/preview.
  finalizeSystemLine(playerName, conversationId, `AI 回复失败（${code}）：${message}`);
}

function handleToolStatus(item: Record<string, unknown>): void {
  const player = findPlayer(asText(item.player_name) ?? "");
  const uiState = activeStateFor(player);
  const conversationId = conversationIdOf(item.conversation_id);
  if (!uiState || conversationId !== uiState.activeConversationId) return;
  const toolName = asText(item.tool_name) ?? "tool";
  const state = asText(item.state);
  if (state === "started") {
    uiState.lastResponsePreview.setData(`🔧 正在读取 ${toolName}…`);
  } else if (state === "failed") {
    uiState.lastResponsePreview.setData(`⚠ ${toolName} 未完成`);
  }
  uiState.refreshConversation?.();
}

function handleNotice(item: Record<string, unknown>): void {
  const message = asText(item.message);
  if (!message) return;
  const playerName = asText(item.player_name);
  const player = playerName ? findPlayer(playerName) : undefined;
  const level = asText(item.level);
  const prefix = level === "error" ? "错误" : level === "warning" ? "提示" : "通知";
  player?.sendMessage(`MCBE AI Agent ${prefix}: ${message}`);
}

/**
 * A conversation-management action completed on the host.
 *
 * The host sets the item's `conversation_id` to the player's *active*
 * conversation after applying the action, which is what the DDUI should now
 * follow. Metadata (`title`, opaque `short_id`) may or may not accompany it.
 */
function handleSessionChanged(item: Record<string, unknown>): void {
  const player = findPlayer(asText(item.player_name) ?? "");
  const uiState = activeStateFor(player);
  if (!uiState) return;

  const data = isRecord(item.data) ? item.data : {};
  const activeId = conversationIdOf(item.conversation_id);
  // Track the host's active conversation so the panel does not drift after a
  // switch/new/restore performed in another panel or on another device.
  uiState.activeConversationId = activeId;

  const bucket = ensureBucket(uiState, activeId);
  const title = asText(data.title);
  // The host sends `short_id` as an opaque string token.
  const shortLabel = asText(data.short_id);
  if (title !== undefined) bucket.title = title;
  if (shortLabel !== undefined) bucket.shortLabel = shortLabel;
  bucket.lastActiveAt = Date.now();
  uiState.refreshConversation?.();
}

/** Apply one `host.events` item. Unknown item types are ignored. */
export function handleHostEvent(item: unknown): void {
  if (!isRecord(item)) return;
  switch (asText(item.type)) {
    case "text.delta":
      handleTextDelta(item);
      break;
    case "text.done":
      handleTextDone(item);
      break;
    case "text.failed":
      handleTextFailed(item);
      break;
    case "tool.status":
      handleToolStatus(item);
      break;
    case "session.changed":
      handleSessionChanged(item);
      break;
    case "notice":
      handleNotice(item);
      break;
    default:
      break;
  }
}

/** The `host.events` stream ended or failed. */
export function handleHostEventsClosed(): void {
  const status: BridgeStatus = "disconnected";
  for (const uiState of activeUiStates.values()) {
    uiState.bridgeStatus.setData(status);
    uiState.isStreaming = false;
    uiState.refreshConversation?.();
  }
}
