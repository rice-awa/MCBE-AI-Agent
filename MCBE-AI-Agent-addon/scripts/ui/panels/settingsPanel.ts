import type { Player } from "@minecraft/server";

import { createCustomForm, createDduiObservable, showCustomFormSafely } from "../forms/formAdapter";
import { clearHistory } from "../history";
import type { AgentUiStateV2 } from "../state";
import { saveAgentUiState } from "../storage";
import { syncLocalHistoryCount } from "../stats";
import type { AgentPanelRoute } from "./routes";
import { CLOSE_ROUTE, MAIN_ROUTE } from "./routes";

/**
 * 设置面板。
 *
 * 只保留真正生效的 DDUI 偏好：对话回复由 Host 负责保存与投递，Addon 侧不再
 * 提供“自动保存 / 默认响应方式”这类无效开关。
 */
export async function showSettingsPanel(player: Player, uiState: AgentUiStateV2): Promise<AgentPanelRoute> {
  try {
    const showToolEvents = createDduiObservable(uiState.settings.showToolEvents);

    const form = createCustomForm(player, "MCBE AI Agent 设置")
      .closeButton()
      .label("调整当前面板偏好，关闭即返回主菜单。")
      .spacer()
      .divider()
      .spacer()
      .toggle("显示工具事件", showToolEvents, { description: "控制全量对话预览中是否显示工具事件" })
      .spacer()
      .button("保存", () => {
        uiState.settings = { showToolEvents: showToolEvents.getData() };
        const saveResult = saveAgentUiState(player, uiState);
        player.sendMessage(
          saveResult.ok ? "MCBE AI Agent: 设置已保存。" : "MCBE AI Agent: 设置保存失败，本次仅内存生效。"
        );
        form.close();
      })
      .button("清空本地显示记录", () => {
        // Only clears the local DDUI transcript for the active conversation;
        // the host keeps its own authoritative history.
        const activeBucket = uiState.conversations[uiState.activeConversationId];
        if (activeBucket) {
          activeBucket.history = clearHistory(activeBucket.history);
        }
        uiState.stats = syncLocalHistoryCount(uiState.stats, activeBucket?.history.length ?? 0);
        uiState.lastResponsePreview.setData("");
        saveAgentUiState(player, uiState);
        player.sendMessage("MCBE AI Agent: 本地聊天显示记录已清空。");
        form.close();
      });

    const shown = await showCustomFormSafely(player, form);
    if (!shown.ok) {
      saveAgentUiState(player, uiState);
      return CLOSE_ROUTE;
    }

    return MAIN_ROUTE;
  } catch {
    player.sendMessage("MCBE AI Agent: 表单暂时无法打开，请稍后再试。");
    saveAgentUiState(player, uiState);
    return CLOSE_ROUTE;
  }
}
