import { beforeEach, describe, expect, it } from "vitest";

import { __resetMinecraftServerMock, __setMockPlayers } from "@minecraft/server";
import { __getLastCustomForm, __resetDduiMock, __setNextCustomFormInteraction } from "@minecraft/server-ui";

import { bind, resetHostClientForTests } from "../../scripts/bridge/hostClient";
import { showAgentConsole } from "../../scripts/ui/panels/agentConsole";
import { CLOSE_ROUTE } from "../../scripts/ui/panels/routes";
import { createAgentUiStateV2 } from "../../scripts/ui/state";
import type { AgentUiStateV2 } from "../../scripts/ui/state";
import { AGENT_UI_STATE_PROPERTY_KEY } from "../../scripts/ui/storage";

function envelope(result: Record<string, unknown>): Record<string, unknown> {
  return { v: "MCBEWS/2", kind: "response", id: "p.epoch.1", result };
}

function bindAcceptingClient() {
  bind({
    request: async () => envelope({ ok: true, accepted: true, reason: "ACCEPTED", response_id: "resp-1" }),
    stream: async () => ({
      [Symbol.asyncIterator]() {
        return {
          next: async () => ({ done: true, value: undefined }),
        };
      },
    }),
  });
}

describe("agent console panel", () => {
  beforeEach(() => {
    __resetDduiMock();
    __resetMinecraftServerMock();
    __setMockPlayers([]);
    resetHostClientForTests();
    bindAcceptingClient();
  });

  it("sends a message from the main panel without closing it", async () => {
    __setNextCustomFormInteraction({
      clickButtonLabel: "发送",
      fieldValues: {
        消息内容: "  你好 AI  ",
      },
    });

    const player = createFakePlayer();
    const uiState = createAgentUiStateV2();

    const route = await showAgentConsole(player, uiState);

    expect(route).toEqual({ panel: "main" });
    expect(uiState.conversations.default.history).toHaveLength(1);
    expect(uiState.conversations.default.history[0]).toMatchObject({
      role: "user",
      content: "你好 AI",
      source: "ui",
    });
    expect(uiState.lastPrompt.getData()).toBe("你好 AI");
    expect(uiState.bridgeStatus.getData()).toBe("sent");
    expect(uiState.stats.sentCount).toBe(1);
    expect(__getLastCustomForm()?.getFieldData("消息内容")).toBe("");
    expect(player.messages).toContain("MCBE AI Agent: 消息已发送至 AI 服务。");
  });

  it.each([
    ["BUSY", "AI 正忙"],
    ["UNAUTHORIZED", "请先在聊天框发送 #login <password>"],
  ])("explains %s without echoing the rejected user line", async (reason, hint) => {
    resetHostClientForTests();
    bind({
      request: async () => envelope(
        reason === "UNAUTHORIZED"
          ? { ok: false, error: { code: "UNAUTHORIZED", message: "login required" } }
          : { ok: true, accepted: false, reason, response_id: null }
      ),
      stream: async () => ({
        [Symbol.asyncIterator]: () => ({ next: async () => ({ done: true, value: undefined }) }),
      }),
    });
    __setNextCustomFormInteraction({ clickButtonLabel: "发送", fieldValues: { 消息内容: "你好" } });

    const player = createFakePlayer();
    const uiState = createAgentUiStateV2();
    await showAgentConsole(player, uiState);
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(uiState.conversations.default.history).toHaveLength(0);
    expect(uiState.bridgeStatus.getData()).toBe("error");
    expect(player.messages.join("\n")).toContain(hint);
    if (reason === "UNAUTHORIZED") {
      expect(__getLastCustomForm()?.getLabelTexts().join("\n")).toContain(hint);
      expect(player.messages.join("\n")).not.toContain("login required");
    }
    // The text is restored for retry.
    expect(__getLastCustomForm()?.getFieldData("消息内容")).toBe("你好");
  });

  it("warns about cancellation while generating", async () => {
    const uiState = createAgentUiStateV2();
    uiState.isStreaming = true;
    await showAgentConsole(createFakePlayer(), uiState);
    expect(__getLastCustomForm()?.getLabelTexts().join("\n")).toContain("切换会话会取消未完成的请求");
  });

  it("shows the numeric conversation id in the title line", async () => {
    const uiState = createAgentUiStateV2();
    uiState.conversations.default.numericId = 2;
    uiState.conversations.default.title = "旅行计划";

    await showAgentConsole(createFakePlayer(), uiState);

    const labels = __getLastCustomForm()?.getLabelTexts().join("\n") ?? "";
    expect(labels).toContain("✦ #2 · 旅行计划");
  });

  it("creates a new conversation using the host's numeric id", async () => {
    resetHostClientForTests();
    bind({
      request: async (_method: string, params: unknown) =>
        envelope(
          (params as Record<string, unknown>).action === "new"
            ? {
                ok: true,
                action: "new",
                data: { conversation_id: "c-new", numeric_id: 3, title: "新会话" },
              }
            : { ok: false, action: "list", error: { code: "UNEXPECTED", message: "unexpected" } }
        ),
      stream: async () => ({
        [Symbol.asyncIterator]: () => ({ next: async () => ({ done: true, value: undefined }) }),
      }),
    });
    __setNextCustomFormInteraction({ clickButtonLabel: "新会话", autoCloseAfterButtonClick: true });

    const uiState = createAgentUiStateV2();

    await showAgentConsole(createFakePlayer(), uiState);
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(uiState.activeConversationId).toBe("c-new");
    expect(uiState.conversations["c-new"]).toMatchObject({ numericId: 3, title: "新会话" });
    expect(uiState.conversationOrder[0]).toBe("c-new");
  });

  it("shows all expected buttons on the main panel", async () => {
    await showAgentConsole(createFakePlayer(), createAgentUiStateV2());

    const buttons = __getLastCustomForm()
      ?.getComponents()
      .filter((component) => component.startsWith("button:"));

    expect(buttons).toEqual(["button:切换", "button:发送", "button:新会话", "button:全部对话", "button:更多"]);
  });

  it("routes to the conversation list from the 切换 button", async () => {
    __setNextCustomFormInteraction({
      clickButtonLabel: "切换",
      autoCloseAfterButtonClick: true,
    });

    const route = await showAgentConsole(createFakePlayer(), createAgentUiStateV2());

    expect(route).toEqual({ panel: "conversationList" });
  });

  it("routes to the more menu from the 更多 button", async () => {
    __setNextCustomFormInteraction({
      clickButtonLabel: "更多",
      autoCloseAfterButtonClick: true,
    });

    const route = await showAgentConsole(createFakePlayer(), createAgentUiStateV2());

    expect(route).toEqual({ panel: "more" });
  });

  it("routes to conversation preview from the 全部对话 button", async () => {
    __setNextCustomFormInteraction({
      clickButtonLabel: "全部对话",
      autoCloseAfterButtonClick: true,
    });

    const route = await showAgentConsole(createFakePlayer(), createAgentUiStateV2());

    expect(route).toEqual({ panel: "conversationPreview" });
  });

  it("keeps the main panel open when the message is empty", async () => {
    __setNextCustomFormInteraction({
      clickButtonLabel: "发送",
      fieldValues: {
        消息内容: "   ",
      },
    });

    const player = createFakePlayer();
    const uiState = createAgentUiStateV2();

    const route = await showAgentConsole(player, uiState);

    expect(route).toEqual({ panel: "main" });
    expect(uiState.conversations.default.history).toEqual([]);
    expect(player.messages).toContain("MCBE AI Agent: 消息不能为空。");
  });

  it("routes to close when the player dismisses the form without pressing a panel button", async () => {
    __setNextCustomFormInteraction({
      closeReason: "UserClose",
    });

    const player = createFakePlayer();
    const uiState = createAgentUiStateV2();
    uiState.lastPrompt.setData("hello");

    const route = await showAgentConsole(player, uiState);

    expect(route).toEqual(CLOSE_ROUTE);
    expect(player.getDynamicProperty(AGENT_UI_STATE_PROPERTY_KEY)).toBeTypeOf("string");
  });

  it("adds spacing between dense main panel sections", async () => {
    await showAgentConsole(createFakePlayer(), createAgentUiStateV2());

    const form = __getLastCustomForm();

    expect(form?.getComponents().filter((component) => component === "spacer").length).toBeGreaterThanOrEqual(4);
  });

  it("closes cleanly when the DDUI observable api is unavailable", async () => {
    __setNextCustomFormInteraction({
      failOnObservableCreate: true,
    });

    const player = createFakePlayer();
    const uiState = createAgentUiStateV2();

    await expect(showAgentConsole(player, uiState)).resolves.toEqual(CLOSE_ROUTE);
    expect(player.messages).toContain("MCBE AI Agent: 表单暂时无法打开，请稍后再试。");
  });
});

function createFakePlayer(initialProperties: Record<string, unknown> = {}) {
  const properties = new Map(Object.entries(initialProperties));
  const messages: string[] = [];

  return {
    id: "player-1",
    name: "TestPlayer",
    messages,
    getDynamicProperty(identifier: string) {
      return properties.get(identifier);
    },
    setDynamicProperty(identifier: string, value: unknown) {
      if (value === undefined) {
        properties.delete(identifier);
        return;
      }
      properties.set(identifier, value);
    },
    sendMessage(message: string) {
      messages.push(message);
    },
  };
}
