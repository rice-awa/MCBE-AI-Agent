import { beforeEach, describe, expect, it } from "vitest";

import { __resetMinecraftServerMock } from "@minecraft/server";
import { __getLastCustomForm, __resetDduiMock, __setNextCustomFormInteraction } from "@minecraft/server-ui";

import { bind, resetHostClientForTests } from "../../scripts/bridge/hostClient";
import { showConversationListPanel } from "../../scripts/ui/panels/conversationListPanel";
import { showSessionFilesPanel } from "../../scripts/ui/panels/sessionFilesPanel";
import { createAgentUiStateV2 } from "../../scripts/ui/state";

type Handler = (method: string, params: Record<string, unknown>) => Promise<Record<string, unknown>>;

/** Mimic the SDK's response envelope around the host business payload. */
function envelope(result: Record<string, unknown>): Record<string, unknown> {
  return { v: "MCBEWS/2", kind: "response", id: "p.epoch.1", result };
}

function bindSessionClient(handler: Handler) {
  bind({
    request: async (method: string, params: unknown) =>
      envelope(await handler(method, params as Record<string, unknown>)),
    stream: async () => ({
      [Symbol.asyncIterator]() {
        return { next: async () => ({ done: true, value: undefined }) };
      },
    }),
  });
}

function createFakePlayer() {
  const properties = new Map<string, unknown>();
  const messages: string[] = [];
  return {
    id: "player-1",
    name: "Alex",
    messages,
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

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

describe("conversation list panel", () => {
  beforeEach(() => {
    __resetDduiMock();
    __resetMinecraftServerMock();
    resetHostClientForTests();
  });

  it("requests the list action and renders the host's string short_id token", async () => {
    const calls: Array<{ method: string; params: Record<string, unknown> }> = [];
    bindSessionClient(async (method, params) => {
      calls.push({ method, params });
      return {
        ok: true,
        action: "list",
        data: {
          active_conversation_id: "c-9a3f1b2c",
          conversations: [
            {
              id: "c-9a3f1b2c",
              short_id: "c-9a3f1b",
              title: "旅行计划",
              message_count: 4,
              is_active: true,
            },
            { id: "default", short_id: "default", title: "默认会话", message_count: 0, is_active: false },
          ],
        },
      };
    });

    await showConversationListPanel(createFakePlayer() as never, createAgentUiStateV2());

    expect(calls[0]).toEqual({
      method: "host.session.request",
      params: { player_name: "Alex", action: "list" },
    });

    // The page body is rendered from `formatPage`, which uses the string token.
    const body = __getLastCustomForm()?.getLabelTexts().join("\n") ?? "";
    expect(body).toContain("#c-9a3f1b · 旅行计划 · 4条 [当前]");
    expect(body).toContain("#default · 默认会话 · 0条");
  });

  it("falls back to local conversations when the host list fails", async () => {
    bindSessionClient(async () => ({
      ok: false,
      action: "list",
      error: { code: "UNAUTHORIZED", message: "login required" },
    }));

    const player = createFakePlayer();
    const uiState = createAgentUiStateV2();
    uiState.conversations.default.history = [{ id: "h1", role: "user", content: "hi", createdAt: 1, source: "ui" }];

    await showConversationListPanel(player as never, uiState);

    const body = __getLastCustomForm()?.getLabelTexts().join("\n") ?? "";
    expect(body).toContain("默认会话");
    expect(body).toContain("1条");
  });

  it("creates a new conversation and adopts the host's conversation id", async () => {
    bindSessionClient(async (_method, params) => {
      if (params.action === "new") {
        return { ok: true, action: "new", data: { conversation_id: "c-new0001", short_id: "c-new000" } };
      }
      return { ok: true, action: "list", data: { conversations: [] } };
    });

    __setNextCustomFormInteraction({ clickButtonLabel: "＋ 新会话", autoCloseAfterButtonClick: true });
    const uiState = createAgentUiStateV2();

    await showConversationListPanel(createFakePlayer() as never, uiState);
    await flush();

    expect(uiState.activeConversationId).toBe("c-new0001");
    expect(uiState.conversations["c-new0001"]).toMatchObject({ shortLabel: "c-new000" });
    expect(uiState.conversationOrder).toContain("c-new0001");
  });
});

describe("session files panel", () => {
  beforeEach(() => {
    __resetDduiMock();
    __resetMinecraftServerMock();
    resetHostClientForTests();
  });

  it("reads saved sessions from data.sessions and renders their saved_at time", async () => {
    const calls: string[] = [];
    bindSessionClient(async (_method, params) => {
      calls.push(String(params.action));
      return {
        ok: true,
        action: "saved",
        data: {
          sessions: [
            {
              session_id: "s-abc123",
              title: "存档 A",
              message_count: 3,
              saved_at: "2026-12-01T10:20:30+00:00",
            },
          ],
        },
      };
    });

    await showSessionFilesPanel(createFakePlayer() as never, createAgentUiStateV2());

    const texts = __getLastCustomForm()?.getLabelTexts().join("\n") ?? "";
    expect(texts).toContain("存档 A");
    expect(texts).toContain("2026-12-01T10:20");
    expect(calls).toContain("saved");
  });

  it("saves the active conversation and reports the session id", async () => {
    bindSessionClient(async (_method, params) => {
      if (params.action === "save") {
        return { ok: true, action: "save", data: { session_id: "s-xyz789", title: "t", message_count: 2 } };
      }
      return { ok: true, action: "saved", data: { sessions: [] } };
    });

    __setNextCustomFormInteraction({ clickButtonLabel: "保存当前会话" });
    const player = createFakePlayer();
    const uiState = createAgentUiStateV2();
    uiState.activeConversationId = "c-live";

    await showSessionFilesPanel(player as never, uiState);
    await flush();

    const texts = __getLastCustomForm()?.getLabelTexts().join("\n") ?? "";
    expect(texts).toContain("s-xyz789");
  });

  it("restores a saved session by session_id", async () => {
    const restoreCalls: Array<Record<string, unknown>> = [];
    bindSessionClient(async (_method, params) => {
      if (params.action === "restore") {
        restoreCalls.push(params);
        return { ok: true, action: "restore", data: { conversation_id: "c-restored" } };
      }
      return {
        ok: true,
        action: "saved",
        data: { sessions: [{ session_id: "s-restore", title: "存档 B", message_count: 1, saved_at: "2026-12-01" }] },
      };
    });

    __setNextCustomFormInteraction({ clickButtonLabel: "恢复" });
    const player = createFakePlayer();

    await showSessionFilesPanel(player as never, createAgentUiStateV2());
    await flush();

    expect(restoreCalls[0]).toEqual({ player_name: "Alex", action: "restore", session_id: "s-restore" });
    expect(player.messages.join("\n")).toContain("会话已恢复");
  });

  it("shows an unavailable message when the host rejects the save", async () => {
    bindSessionClient(async (_method, params) => {
      if (params.action === "save") {
        return { ok: false, action: "save", error: { code: "SESSION_ERROR", message: "磁盘不可写" } };
      }
      return { ok: true, action: "saved", data: { sessions: [] } };
    });

    __setNextCustomFormInteraction({ clickButtonLabel: "保存当前会话" });

    await showSessionFilesPanel(createFakePlayer() as never, createAgentUiStateV2());
    await flush();

    const texts = __getLastCustomForm()?.getLabelTexts().join("\n") ?? "";
    expect(texts).toContain("SESSION_ERROR");
  });
});
