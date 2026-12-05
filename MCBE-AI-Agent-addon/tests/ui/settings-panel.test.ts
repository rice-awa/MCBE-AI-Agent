import { beforeEach, describe, expect, it } from "vitest";

import { __getLastCustomForm, __resetDduiMock, __setNextCustomFormInteraction } from "@minecraft/server-ui";

import { bind, resetHostClientForTests } from "../../scripts/bridge/hostClient";
import { showSettingsPanel } from "../../scripts/ui/panels/settingsPanel";
import { createAgentUiStateV2 } from "../../scripts/ui/state";
import { AGENT_UI_STATE_PROPERTY_KEY } from "../../scripts/ui/storage";

function envelope(result: Record<string, unknown>): Record<string, unknown> {
  return { v: "MCBEWS/2", kind: "response", id: "p.epoch.1", result };
}

function bindSessionClient(listResult: Record<string, unknown>, historyResult: Record<string, unknown>) {
  bind({
    request: async (_method: string, params: unknown) => {
      const action = (params as Record<string, unknown>).action;
      return envelope(action === "history" ? historyResult : listResult);
    },
    stream: async () => ({
      [Symbol.asyncIterator]() {
        return { next: async () => ({ done: true, value: undefined }) };
      },
    }),
  });
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

describe("settings panel", () => {
  beforeEach(() => {
    __resetDduiMock();
    resetHostClientForTests();
  });

  it("only exposes the tool-event preference", async () => {
    await showSettingsPanel(createFakePlayer(), createAgentUiStateV2());

    const form = __getLastCustomForm();
    const toggles = form?.getComponents().filter((component) => component === "toggle") ?? [];
    expect(toggles).toHaveLength(1);
    expect(form?.getComponents().some((component) => component === "dropdown")).toBe(false);
  });

  it("saves the tool-event preference through the DDUI save action", async () => {
    __setNextCustomFormInteraction({
      clickButtonLabel: "保存",
      autoCloseAfterButtonClick: true,
      fieldValues: {
        显示工具事件: true,
      },
    });

    const player = createFakePlayer();
    const uiState = createAgentUiStateV2();
    expect(uiState.settings.showToolEvents).toBe(false);

    const route = await showSettingsPanel(player, uiState);

    expect(route).toEqual({ panel: "main" });
    expect(uiState.settings.showToolEvents).toBe(true);
    expect(player.messages).toContain("MCBE AI Agent: 设置已保存。");

    const persisted = JSON.parse(String(player.getDynamicProperty(AGENT_UI_STATE_PROPERTY_KEY)));
    expect(persisted.settings).toEqual({ showToolEvents: true });
  });

  it("refreshes the display from the host instead of clearing local history", async () => {
    bindSessionClient(
      {
        ok: true,
        action: "list",
        data: {
          active_conversation_id: "c-2",
          conversations: [
            { id: "c-2", numeric_id: 2, title: "旅行计划", message_count: 2, is_active: true },
          ],
        },
      },
      {
        ok: true,
        action: "history",
        data: {
          conversation_id: "c-2",
          numeric_id: 2,
          title: "旅行计划",
          messages: [
            { role: "user", content: "宿主消息" },
            { role: "assistant", content: "宿主回复" },
          ],
        },
      }
    );

    __setNextCustomFormInteraction({ clickButtonLabel: "刷新显示" });

    const player = createFakePlayer();
    const uiState = createAgentUiStateV2();
    uiState.conversations.default.history = [
      { id: "history-1", role: "user", content: "本地旧缓存", createdAt: 1, source: "ui" },
    ];

    const route = await showSettingsPanel(player, uiState);
    await flush();

    expect(route).toEqual({ panel: "main" });
    expect(uiState.activeConversationId).toBe("c-2");
    expect(uiState.conversations["c-2"].history.map((item) => item.content)).toEqual([
      "宿主消息",
      "宿主回复",
    ]);
    expect(player.messages).toContain("MCBE AI Agent: 显示已刷新。");

    const persisted = JSON.parse(String(player.getDynamicProperty(AGENT_UI_STATE_PROPERTY_KEY)));
    expect(persisted.activeConversationId).toBe("c-2");
  });

  it("keeps the local cache when the refresh cannot reach the host", async () => {
    __setNextCustomFormInteraction({ clickButtonLabel: "刷新显示" });

    const player = createFakePlayer();
    const uiState = createAgentUiStateV2();
    uiState.conversations.default.history = [
      { id: "history-1", role: "user", content: "本地缓存", createdAt: 1, source: "ui" },
    ];

    await showSettingsPanel(player, uiState);
    await flush();

    expect(uiState.conversations.default.history.map((item) => item.content)).toEqual(["本地缓存"]);
    expect(player.messages).toContain("MCBE AI Agent: 会话同步不可用，已保留本地显示。");
  });

  it("returns to the main panel when the player dismisses settings", async () => {
    __setNextCustomFormInteraction({ closeReason: "UserClose" });

    const route = await showSettingsPanel(createFakePlayer(), createAgentUiStateV2());

    expect(route).toEqual({ panel: "main" });
  });

  it("closes cleanly when the DDUI beta api is unavailable", async () => {
    __setNextCustomFormInteraction({ failOnObservableCreate: true });

    const player = createFakePlayer();
    const uiState = createAgentUiStateV2();

    await expect(showSettingsPanel(player, uiState)).resolves.toEqual({ panel: "close" });
    expect(player.messages).toContain("MCBE AI Agent: 表单暂时无法打开，请稍后再试。");
  });
});

function createFakePlayer(initialProperties: Record<string, unknown> = {}) {
  const properties = new Map(Object.entries(initialProperties));
  const messages: string[] = [];

  return {
    messages,
    getDynamicProperty(identifier: string) {
      return properties.get(identifier);
    },
    setDynamicProperty(identifier: string, value?: string) {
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
