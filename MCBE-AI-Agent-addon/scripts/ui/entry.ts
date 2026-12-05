import { system, world } from "@minecraft/server";
import type { Player } from "@minecraft/server";

import { isUiTriggerItem } from "./commands";
import { showAgentConsole } from "./panels/agentConsole";
import { showMorePanel } from "./panels/morePanel";
import type { AgentPanelRoute } from "./panels/routes";
import { showSettingsPanel } from "./panels/settingsPanel";
import { showStatsPanel } from "./panels/statsPanel";
import { showConversationPreviewPanel } from "./panels/conversationPreviewPanel";
import { showConversationListPanel } from "./panels/conversationListPanel";
import { loadAgentUiState, saveAgentUiState } from "./storage";
import type { AgentUiStateV2 } from "./state";
import { recordUiOpened } from "./stats";
import { isReady } from "../bridge/hostClient";
import { setActiveUiState, clearActiveUiState, syncActiveConversation } from "../bridge/hostSync";

const OPEN_COOLDOWN_TICKS = 20;
const lastOpenedTicks = new Map<string, number>();
const openPanels = new Set<string>();
let isUiEntryRegistered = false;

export function registerUiEntry(): void {
  if (isUiEntryRegistered) return;
  isUiEntryRegistered = true;
  world.afterEvents.itemUse.subscribe((event) => {
    if (!isUiTriggerItem(event.itemStack.typeId)) {
      return;
    }

    const player = event.source;
    const currentTick = system.currentTick;
    const lastOpenedTick = lastOpenedTicks.get(player.id) ?? -OPEN_COOLDOWN_TICKS;
    if (currentTick - lastOpenedTick < OPEN_COOLDOWN_TICKS) {
      return;
    }

    lastOpenedTicks.set(player.id, currentTick);
    void openAgentUi(player).catch(() => {
      player.sendMessage("MCBE AI Agent: 面板打开失败，请稍后再试。");
    });
  });

  // 玩家下线时清理其打开状态，避免模块级 Map/Set 泄漏与后续误判“面板已打开”。
  world.afterEvents.playerLeave.subscribe((event) => {
    lastOpenedTicks.delete(event.playerId);
    openPanels.delete(event.playerId);
  });
}

export async function openAgentUi(player: Player): Promise<void> {
  if (openPanels.has(player.id)) {
    player.sendMessage("MCBE AI Agent: 面板已打开。");
    return;
  }

  if (!isReady()) {
    player.sendMessage("MCBE AI Agent: 尚未连接 AI 服务，请等待连接就绪后再试。");
    return;
  }

  openPanels.add(player.id);
  const uiState: AgentUiStateV2 = loadAgentUiState(player);
  uiState.stats = recordUiOpened(uiState.stats);
  saveAgentUiState(player, uiState);

  // 注册活跃 UI 状态，以便响应同步模块实时更新
  setActiveUiState(player.id, uiState, player.name);

  // Pull the host's active conversation and transcript before showing any
  // panel, so a conversation started (or switched) in game chat is visible.
  // On failure the local DynamicProperty cache stays in place with a hint.
  const synced = await syncActiveConversation(player, uiState);
  if (!synced) {
    player.sendMessage("MCBE AI Agent: 会话同步不可用，已显示本地缓存。");
  }
  saveAgentUiState(player, uiState);

  try {
    let route: AgentPanelRoute = { panel: "main" };
    while (route.panel !== "close") {
      switch (route.panel) {
        case "main":
          route = await showAgentConsole(player, uiState);
          break;
        case "more":
          route = await showMorePanel(player, uiState);
          break;
        case "settings":
          route = await showSettingsPanel(player, uiState);
          break;
        case "stats":
          route = await showStatsPanel(player, uiState);
          break;
        case "conversationList":
          route = await showConversationListPanel(player, uiState);
          break;
        case "conversationPreview":
          route = await showConversationPreviewPanel(player, uiState);
          break;
      }
    }

    saveAgentUiState(player, uiState);
  } finally {
    clearActiveUiState(player.id);
    openPanels.delete(player.id);
  }
}
