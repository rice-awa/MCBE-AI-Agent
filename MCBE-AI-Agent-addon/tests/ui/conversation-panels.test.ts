import { beforeEach, describe, expect, it } from "vitest";

import { __resetMinecraftServerMock } from "@minecraft/server";
import { __getLastCustomForm, __resetDduiMock, __setNextCustomFormInteraction } from "@minecraft/server-ui";

import { bind, resetHostClientForTests } from "../../scripts/bridge/hostClient";
import { showConversationListPanel } from "../../scripts/ui/panels/conversationListPanel";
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

  it("requests the list action and renders the host's numeric id", async () => {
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
              numeric_id: 2,
              short_id: "c-9a3f1b",
              title: "旅行计划",
              message_count: 4,
              is_active: true,
            },
            {
              id: "c-default",
              numeric_id: "1",
              short_id: "default",
              title: "默认会话",
              message_count: 0,
              is_active: false,
            },
          ],
        },
      };
    });

    await showConversationListPanel(createFakePlayer() as never, createAgentUiStateV2());

    expect(calls[0]).toEqual({
      method: "host.session.request",
      params: { player_name: "Alex", action: "list" },
    });

    // The numeric id wins over the opaque short token.
    const body = __getLastCustomForm()?.getLabelTexts().join("\n") ?? "";
    expect(body).toContain("#2 · 旅行计划 · 4条 [当前]");
    expect(body).toContain("新建或切换会话会取消未完成的请求");
    expect(body).toContain("#1 · 默认会话 · 0条");
    expect(body).not.toContain("c-9a3f1b");
  });

  it("falls back to the opaque short token when the host sends no numeric id", async () => {
    bindSessionClient(async () => ({
      ok: true,
      action: "list",
      data: {
        conversations: [
          { id: "c-legacy", short_id: "c-legacy", title: "旧会话", message_count: 1, is_active: true },
        ],
      },
    }));

    await showConversationListPanel(createFakePlayer() as never, createAgentUiStateV2());

    const body = __getLastCustomForm()?.getLabelTexts().join("\n") ?? "";
    expect(body).toContain("#c-legacy · 旧会话 · 1条 [当前]");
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
    uiState.conversations.default.numericId = 1;

    await showConversationListPanel(player as never, uiState);

    const body = __getLastCustomForm()?.getLabelTexts().join("\n") ?? "";
    expect(body).toContain("#1 · 默认会话");
    expect(body).toContain("#login <password>");
    expect(body).toContain("1条");
  });

  it("creates a new conversation and adopts the host's numeric id", async () => {
    bindSessionClient(async (_method, params) => {
      if (params.action === "new") {
        return {
          ok: true,
          action: "new",
          data: { conversation_id: "c-new0001", numeric_id: 4, title: "新会话" },
        };
      }
      return { ok: true, action: "list", data: { conversations: [] } };
    });

    __setNextCustomFormInteraction({ clickButtonLabel: "＋ 新会话", autoCloseAfterButtonClick: true });
    const uiState = createAgentUiStateV2();

    await showConversationListPanel(createFakePlayer() as never, uiState);
    await flush();

    expect(uiState.activeConversationId).toBe("c-new0001");
    expect(uiState.conversations["c-new0001"]).toMatchObject({ numericId: 4, title: "新会话" });
    expect(uiState.conversationOrder).toContain("c-new0001");
  });

  it("resumes a conversation through the resume action", async () => {
    const calls: Array<Record<string, unknown>> = [];
    bindSessionClient(async (_method, params) => {
      calls.push(params);
      if (params.action === "resume") {
        return {
          ok: true,
          action: "resume",
          data: { conversation_id: "c-2", numeric_id: 2, title: "旅行计划" },
        };
      }
      return {
        ok: true,
        action: "list",
        data: {
          active_conversation_id: "c-1",
          conversations: [
            { id: "c-2", numeric_id: 2, title: "旅行计划", message_count: 4, is_active: false },
            { id: "c-1", numeric_id: 1, title: "默认会话", message_count: 0, is_active: true },
          ],
        },
      };
    });

    __setNextCustomFormInteraction({
      clickButtonLabel: "#2 · 旅行计划 · 4轮",
      autoCloseAfterButtonClick: true,
    });
    const uiState = createAgentUiStateV2();

    await showConversationListPanel(createFakePlayer() as never, uiState);
    await flush();

    expect(calls.find((params) => params.action === "resume")).toEqual({
      player_name: "Alex",
      action: "resume",
      conversation_id: "c-2",
    });
    expect(uiState.activeConversationId).toBe("c-2");
    expect(uiState.conversations["c-2"]).toMatchObject({ numericId: 2, title: "旅行计划" });
  });
});
