import { beforeEach, describe, expect, it } from "vitest";

import { __resetMinecraftServerMock, __setMockPlayers } from "@minecraft/server";

import {
  clearActiveUiState,
  handleHostEvent,
  resetHostSyncForTests,
  setActiveUiState,
} from "../../scripts/bridge/hostSync";
import { createAgentUiStateV2 } from "../../scripts/ui/state";
import { loadAgentUiState } from "../../scripts/ui/storage";

type FakePlayer = {
  id: string;
  name: string;
  messages: string[];
  properties: Map<string, unknown>;
  getDynamicProperty(identifier: string): unknown;
  setDynamicProperty(identifier: string, value?: string): void;
  sendMessage(message: string): void;
};

function createPlayer(name = "Alex", id = "player-1"): FakePlayer {
  const properties = new Map<string, unknown>();
  const messages: string[] = [];
  return {
    id,
    name,
    messages,
    properties,
    getDynamicProperty(identifier: string) {
      return properties.get(identifier);
    },
    setDynamicProperty(identifier: string, value?: string) {
      if (value === undefined) properties.delete(identifier);
      else properties.set(identifier, value);
    },
    sendMessage(message: string) {
      messages.push(message);
    },
  };
}

function delta(text: string, overrides: Record<string, unknown> = {}): void {
  handleHostEvent({
    type: "text.delta",
    player_name: "Alex",
    conversation_id: "default",
    response_id: "resp-1",
    text,
    ...overrides,
  });
}

function done(text: string, overrides: Record<string, unknown> = {}): void {
  handleHostEvent({
    type: "text.done",
    player_name: "Alex",
    conversation_id: "default",
    response_id: "resp-1",
    text,
    usage: { i: 10, o: 5 },
    ...overrides,
  });
}

describe("host event sync", () => {
  beforeEach(() => {
    resetHostSyncForTests();
    __resetMinecraftServerMock();
  });

  it("merges text deltas into the active conversation preview", () => {
    const player = createPlayer();
    __setMockPlayers([player]);
    const state = createAgentUiStateV2();
    setActiveUiState(player.id, state, player.name);

    delta("你");
    delta("好");

    expect(state.isStreaming).toBe(true);
    expect(state.streamingConversationId).toBe("default");
    expect(state.streamingText).toBe("你好");
    expect(state.streamingChars).toBe(2);
    expect(state.lastResponsePreview.getData()).toContain("你好");
  });

  it("finalizes a reply exactly once and settles usage once", () => {
    const player = createPlayer();
    __setMockPlayers([player]);
    const state = createAgentUiStateV2();
    setActiveUiState(player.id, state, player.name);

    delta("你好");
    done("你好");
    // A duplicate completion must be ignored.
    done("你好");

    const history = state.conversations.default.history;
    expect(history).toHaveLength(1);
    expect(history[0]).toMatchObject({ role: "assistant", content: "你好", source: "python" });
    expect(state.isStreaming).toBe(false);
    expect(state.streamingText).toBe("");
    expect(state.stats.totalInputTokens).toBe(10);
    expect(state.stats.totalOutputTokens).toBe(5);
    expect(state.stats.totalMessages).toBe(1);
  });

  it("persists history and usage while the panel is closed", () => {
    const player = createPlayer();
    __setMockPlayers([player]);

    delta("面板关闭时的回复");
    done("面板关闭时的回复");

    const persisted = loadAgentUiState(player as never);
    const history = persisted.conversations.default.history;
    expect(history).toHaveLength(1);
    expect(history[0]).toMatchObject({ role: "assistant", content: "面板关闭时的回复" });
    expect(persisted.stats.totalInputTokens).toBe(10);
    expect(persisted.stats.totalOutputTokens).toBe(5);
  });

  it("keeps conversations isolated by conversation id", () => {
    const player = createPlayer();
    __setMockPlayers([player]);
    const state = createAgentUiStateV2();
    setActiveUiState(player.id, state, player.name);

    delta("默认", { conversation_id: "default", response_id: "r-default" });
    done("默认", { conversation_id: "default", response_id: "r-default" });
    delta("另一个", { conversation_id: "conv-2", response_id: "r-2" });
    done("另一个", { conversation_id: "conv-2", response_id: "r-2" });

    expect(state.conversations.default.history.map((item) => item.content)).toEqual(["默认"]);
    expect(state.conversations["conv-2"].history.map((item) => item.content)).toEqual(["另一个"]);
  });

  it("records a failure line and clears streaming without re-sending chat", () => {
    const player = createPlayer();
    __setMockPlayers([player]);
    const state = createAgentUiStateV2();
    setActiveUiState(player.id, state, player.name);

    delta("部分");
    handleHostEvent({
      type: "text.failed",
      player_name: "Alex",
      conversation_id: "default",
      response_id: "resp-1",
      code: "TIMEOUT",
      message: "模型超时",
    });

    expect(state.isStreaming).toBe(false);
    expect(state.bridgeStatus.getData()).toBe("error");
    // The host tellraws the failure itself; the addon must not duplicate it.
    expect(player.messages).toHaveLength(0);
    const last = state.conversations.default.history.at(-1);
    expect(last).toMatchObject({ role: "system", source: "system" });
    expect(last?.content).toContain("模型超时");
  });

  it("ignores a duplicate failure for the same response", () => {
    const player = createPlayer();
    __setMockPlayers([player]);
    const state = createAgentUiStateV2();
    setActiveUiState(player.id, state, player.name);

    const failure = {
      type: "text.failed",
      player_name: "Alex",
      conversation_id: "default",
      response_id: "resp-x",
      code: "TIMEOUT",
      message: "模型超时",
    };
    handleHostEvent(failure);
    handleHostEvent(failure);

    const systemLines = state.conversations.default.history.filter((item) => item.role === "system");
    expect(systemLines).toHaveLength(1);
  });

  it("stops updating the preview when the player closes the panel", () => {
    const player = createPlayer();
    __setMockPlayers([player]);
    const state = createAgentUiStateV2();
    setActiveUiState(player.id, state, player.name);

    clearActiveUiState(player.id);
    delta("继续");
    done("继续");

    // The panel no longer receives in-memory updates, but the reply is persisted.
    expect(state.conversations.default.history).toHaveLength(0);
    const persisted = loadAgentUiState(player as never);
    expect(persisted.conversations.default.history[0]).toMatchObject({ role: "assistant", content: "继续" });
  });

  it("finalizes from the completion text when no delta was seen", () => {
    const player = createPlayer();
    __setMockPlayers([player]);
    const state = createAgentUiStateV2();
    setActiveUiState(player.id, state, player.name);

    done("完整回复");

    expect(state.conversations.default.history).toHaveLength(1);
    expect(state.conversations.default.history[0]).toMatchObject({ role: "assistant", content: "完整回复" });
    expect(state.stats.totalInputTokens).toBe(10);
  });

  it("does not double-count usage when a duplicate completion arrives with the panel closed", () => {
    const player = createPlayer();
    __setMockPlayers([player]);

    delta("完整回复");
    done("完整回复");
    done("完整回复");

    const persisted = loadAgentUiState(player as never);
    const assistant = persisted.conversations.default.history.filter((item) => item.role === "assistant");
    expect(assistant).toHaveLength(1);
    expect(persisted.stats.totalInputTokens).toBe(10);
    expect(persisted.stats.totalOutputTokens).toBe(5);
    expect(persisted.stats.totalMessages).toBe(1);
  });

  it("keeps two players on one connection isolated", () => {
    const alex = createPlayer("Alex", "player-1");
    const steve = createPlayer("Steve", "player-2");
    __setMockPlayers([alex, steve]);
    const alexState = createAgentUiStateV2();
    const steveState = createAgentUiStateV2();
    setActiveUiState(alex.id, alexState, alex.name);
    setActiveUiState(steve.id, steveState, steve.name);

    handleHostEvent({
      type: "text.delta",
      player_name: "Alex",
      conversation_id: "default",
      response_id: "r-a",
      text: "Alex 的回复",
    });
    handleHostEvent({
      type: "text.delta",
      player_name: "Steve",
      conversation_id: "default",
      response_id: "r-s",
      text: "Steve 的回复",
    });
    handleHostEvent({
      type: "text.done",
      player_name: "Alex",
      conversation_id: "default",
      response_id: "r-a",
      text: "Alex 的回复",
      usage: { i: 1, o: 2 },
    });
    handleHostEvent({
      type: "text.done",
      player_name: "Steve",
      conversation_id: "default",
      response_id: "r-s",
      text: "Steve 的回复",
      usage: { i: 3, o: 4 },
    });

    expect(alexState.conversations.default.history.map((item) => item.content)).toEqual(["Alex 的回复"]);
    expect(steveState.conversations.default.history.map((item) => item.content)).toEqual(["Steve 的回复"]);
    expect(alexState.stats.totalInputTokens).toBe(1);
    expect(steveState.stats.totalInputTokens).toBe(3);
  });

  it("shows a short tool status without appending history", () => {
    const player = createPlayer();
    __setMockPlayers([player]);
    const state = createAgentUiStateV2();
    setActiveUiState(player.id, state, player.name);

    handleHostEvent({
      type: "tool.status",
      player_name: "Alex",
      conversation_id: "default",
      response_id: "r-1",
      tool_name: "get_player_snapshot",
      state: "started",
    });

    expect(state.lastResponsePreview.getData()).toContain("get_player_snapshot");
    expect(state.conversations.default.history).toHaveLength(0);

    handleHostEvent({
      type: "tool.status",
      player_name: "Alex",
      conversation_id: "default",
      response_id: "r-1",
      tool_name: "get_player_snapshot",
      state: "failed",
    });
    expect(state.lastResponsePreview.getData()).toContain("未完成");
    expect(state.conversations.default.history).toHaveLength(0);
  });

  it("updates bucket metadata on session.changed", () => {
    const player = createPlayer();
    __setMockPlayers([player]);
    const state = createAgentUiStateV2();
    setActiveUiState(player.id, state, player.name);

    // The host sends `short_id` as an opaque string token, not a number.
    handleHostEvent({
      type: "session.changed",
      player_name: "Alex",
      conversation_id: "conv-9",
      data: { id: "conv-9", title: "新会话", short_id: "c-9a3f" },
    });

    expect(state.conversations["conv-9"]).toMatchObject({ title: "新会话", shortLabel: "c-9a3f" });
    expect(state.conversationOrder).toContain("conv-9");
  });

  it("follows the host's active conversation after a switch", () => {
    const player = createPlayer();
    __setMockPlayers([player]);
    const state = createAgentUiStateV2();
    setActiveUiState(player.id, state, player.name);
    expect(state.activeConversationId).toBe("default");

    // The host reports the *active* conversation after the action succeeds.
    handleHostEvent({
      type: "session.changed",
      player_name: "Alex",
      conversation_id: "c-switched",
      data: { conversation_id: "c-switched" },
    });

    expect(state.activeConversationId).toBe("c-switched");
    expect(state.conversations["c-switched"]).toBeDefined();
  });

  it("treats a numeric short_id from session.changed as absent", () => {
    const player = createPlayer();
    __setMockPlayers([player]);
    const state = createAgentUiStateV2();
    setActiveUiState(player.id, state, player.name);

    handleHostEvent({
      type: "session.changed",
      player_name: "Alex",
      conversation_id: "conv-9",
      data: { id: "conv-9", short_id: 7 },
    });

    // A wrong-typed token must not overwrite the label with "7".
    expect(state.conversations["conv-9"].shortLabel).toBe("");
  });

  it("ignores an empty completion without appending history", () => {
    const player = createPlayer();
    __setMockPlayers([player]);

    done("", { usage: { i: 0, o: 0 } });

    const persisted = loadAgentUiState(player as never);
    expect(persisted.conversations.default.history).toHaveLength(0);
  });

  it("records usage for an empty completion while the panel is closed", () => {
    const player = createPlayer();
    __setMockPlayers([player]);

    done("", { usage: { i: 4, o: 2 } });

    const persisted = loadAgentUiState(player as never);
    expect(persisted.conversations.default.history).toHaveLength(0);
    expect(persisted.stats.totalInputTokens).toBe(4);
    expect(persisted.stats.totalOutputTokens).toBe(2);
  });

  it("ignores a late delta after completion so the streaming state does not revive", () => {
    const player = createPlayer();
    __setMockPlayers([player]);
    const state = createAgentUiStateV2();
    setActiveUiState(player.id, state, player.name);

    delta("完整");
    done("完整");
    expect(state.isStreaming).toBe(false);

    delta("迟到");

    expect(state.isStreaming).toBe(false);
    expect(state.streamingText).toBe("");
    expect(state.conversations.default.history).toHaveLength(1);
  });

  it("ignores a delta after a failure for the same response", () => {
    const player = createPlayer();
    __setMockPlayers([player]);
    const state = createAgentUiStateV2();
    setActiveUiState(player.id, state, player.name);

    delta("部分");
    handleHostEvent({
      type: "text.failed",
      player_name: "Alex",
      conversation_id: "default",
      response_id: "resp-1",
      code: "TIMEOUT",
      message: "模型超时",
    });
    expect(state.isStreaming).toBe(false);

    delta("迟到");

    expect(state.isStreaming).toBe(false);
    expect(state.streamingText).toBe("");
    // Exactly one system line for the failure, no assistant reply.
    const assistant = state.conversations.default.history.filter((item) => item.role === "assistant");
    expect(assistant).toHaveLength(0);
  });

  it("applies a failure exactly once", () => {
    const player = createPlayer();
    __setMockPlayers([player]);
    const state = createAgentUiStateV2();
    setActiveUiState(player.id, state, player.name);

    const failure = {
      type: "text.failed",
      player_name: "Alex",
      conversation_id: "default",
      response_id: "resp-1",
      code: "TIMEOUT",
      message: "模型超时",
    };
    handleHostEvent(failure);
    handleHostEvent(failure);

    expect(state.conversations.default.history.filter((item) => item.role === "system")).toHaveLength(1);
    // The host tellraws failures itself, so the addon adds no chat messages.
    expect(player.messages).toHaveLength(0);
  });

  it("does not report a failure after the response already completed", () => {
    const player = createPlayer();
    __setMockPlayers([player]);
    const state = createAgentUiStateV2();
    setActiveUiState(player.id, state, player.name);

    delta("成功");
    done("成功");
    handleHostEvent({
      type: "text.failed",
      player_name: "Alex",
      conversation_id: "default",
      response_id: "resp-1",
      code: "TIMEOUT",
      message: "迟到的失败",
    });

    expect(state.bridgeStatus.getData()).toBe("ready");
    expect(state.conversations.default.history.filter((item) => item.role === "system")).toHaveLength(0);
    expect(player.messages.join("\n")).not.toContain("迟到的失败");
  });

  it("ignores unknown event types and malformed items", () => {
    const player = createPlayer();
    __setMockPlayers([player]);

    expect(() => handleHostEvent({ type: "unknown" })).not.toThrow();
    expect(() => handleHostEvent(null)).not.toThrow();
    expect(() => handleHostEvent({ type: "text.delta", text: "no player" })).not.toThrow();
  });

  it("surfaces notices to the named player only", () => {
    const alex = createPlayer("Alex", "player-1");
    const steve = createPlayer("Steve", "player-2");
    __setMockPlayers([alex, steve]);

    handleHostEvent({ type: "notice", level: "warning", message: "维护中", player_name: "Alex" });

    expect(alex.messages.join("\n")).toContain("维护中");
    expect(steve.messages).toHaveLength(0);
  });
});
