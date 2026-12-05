import { beforeEach, describe, expect, it } from "vitest";

import { __resetMinecraftServerMock } from "@minecraft/server";
import { __resetDduiMock, __setNextCustomFormInteraction } from "@minecraft/server-ui";

import { bind, resetHostClientForTests } from "../../scripts/bridge/hostClient";
import { resetHostSyncForTests } from "../../scripts/bridge/hostSync";
import { openAgentUi } from "../../scripts/ui/entry";
import { createAgentUiStateV2 } from "../../scripts/ui/state";
import { AGENT_UI_STATE_PROPERTY_KEY, saveAgentUiState } from "../../scripts/ui/storage";

type Handler = (method: string, params: Record<string, unknown>) => Promise<Record<string, unknown>>;

function envelope(result: Record<string, unknown>): Record<string, unknown> {
  return { v: "MCBEWS/2", kind: "response", id: "p.epoch.1", result };
}

function bindSessionClient(handler: Handler): void {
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

describe("openAgentUi host sync", () => {
  beforeEach(() => {
    __resetDduiMock();
    __resetMinecraftServerMock();
    resetHostClientForTests();
    resetHostSyncForTests();
  });

  it("loads the host's active conversation and transcript before showing panels", async () => {
    bindSessionClient(async (_method, params) => {
      if (params.action === "list") {
        return {
          ok: true,
          action: "list",
          data: {
            active_conversation_id: "c-2",
            conversations: [
              { id: "c-2", numeric_id: 2, title: "旅行计划", message_count: 2, is_active: true },
            ],
          },
        };
      }
      return {
        ok: true,
        action: "history",
        data: {
          conversation_id: "c-2",
          numeric_id: 2,
          title: "旅行计划",
          messages: [
            { role: "user", content: "你好" },
            { role: "assistant", content: "你好！" },
          ],
        },
      };
    });
    __setNextCustomFormInteraction({ closeReason: "UserClose" });

    const player = createFakePlayer();
    await openAgentUi(player as never);

    const persisted = JSON.parse(String(player.getDynamicProperty(AGENT_UI_STATE_PROPERTY_KEY)));
    expect(persisted.activeConversationId).toBe("c-2");
    const active = persisted.conversations.find((bucket: { id: string }) => bucket.id === "c-2");
    expect(active.numericId).toBe(2);
    expect(active.history.map((item: { content: string }) => item.content)).toEqual(["你好", "你好！"]);
    expect(player.messages.join("\n")).not.toContain("会话同步不可用");
  });

  it("keeps the local cache and shows a hint when the host is unreachable", async () => {
    bindSessionClient(async () => ({
      ok: false,
      action: "list",
      error: { code: "TIMEOUT", message: "slow" },
    }));
    __setNextCustomFormInteraction({ closeReason: "UserClose" });

    const player = createFakePlayer();
    const local = createAgentUiStateV2();
    local.conversations.default.history = [
      { id: "local-1", role: "user", content: "本地缓存", createdAt: 1, source: "ui" },
    ];
    saveAgentUiState(player, local);

    await openAgentUi(player as never);

    expect(player.messages.join("\n")).toContain("会话同步不可用");
    const persisted = JSON.parse(String(player.getDynamicProperty(AGENT_UI_STATE_PROPERTY_KEY)));
    expect(persisted.activeConversationId).toBe("default");
    const active = persisted.conversations.find((bucket: { id: string }) => bucket.id === "default");
    expect(active.history.map((item: { content: string }) => item.content)).toEqual(["本地缓存"]);
  });
});
