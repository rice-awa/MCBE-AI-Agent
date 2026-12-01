import { beforeEach, describe, expect, it } from "vitest";

import { __getLastCustomForm, __resetDduiMock, __setNextCustomFormInteraction } from "@minecraft/server-ui";

import { showSettingsPanel } from "../../scripts/ui/panels/settingsPanel";
import { createAgentUiStateV2 } from "../../scripts/ui/state";
import { AGENT_UI_STATE_PROPERTY_KEY } from "../../scripts/ui/storage";

describe("settings panel", () => {
  beforeEach(() => {
    __resetDduiMock();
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

  it("clears the local display history from settings", async () => {
    __setNextCustomFormInteraction({
      clickButtonLabel: "清空本地显示记录",
      autoCloseAfterButtonClick: true,
    });

    const player = createFakePlayer();
    const uiState = createAgentUiStateV2();
    uiState.conversations.default.history = [
      {
        id: "history-1",
        role: "user",
        content: "hello",
        createdAt: 1,
        source: "ui",
      },
    ];
    uiState.stats.localHistoryCount = 1;
    uiState.lastResponsePreview.setData("world");

    const route = await showSettingsPanel(player, uiState);

    expect(route).toEqual({ panel: "main" });
    expect(uiState.conversations.default.history).toEqual([]);
    expect(uiState.stats.localHistoryCount).toBe(0);
    expect(uiState.lastResponsePreview.getData()).toBe("");
    expect(player.messages).toContain("MCBE AI Agent: 本地聊天显示记录已清空。");

    const persisted = JSON.parse(String(player.getDynamicProperty(AGENT_UI_STATE_PROPERTY_KEY)));
    expect(persisted.conversations[0].history).toEqual([]);
    expect(persisted.stats.localHistoryCount).toBe(0);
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
