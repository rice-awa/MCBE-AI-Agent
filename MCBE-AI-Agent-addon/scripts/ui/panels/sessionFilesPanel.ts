import type { Player } from "@minecraft/server";

import {
  createActionForm,
  createCustomForm,
  createDduiObservable,
  showActionFormSafely,
  showCustomFormSafely,
} from "../forms/formAdapter";
import type { AgentUiStateV2 } from "../state";
import { saveAgentUiState } from "../storage";
import { formatHostError, requestSession } from "../../bridge/hostClient";
import type { SessionSavedInfo } from "../../bridge/hostClient";
import type { AgentPanelRoute } from "./routes";
import { CLOSE_ROUTE, MAIN_ROUTE } from "./routes";

const PAGE_SIZE = 5;

/**
 * 会话文件管理面板。
 * 保存当前会话 + saved 列表 + 恢复/删除（二次确认）。
 */
export async function showSessionFilesPanel(player: Player, uiState: AgentUiStateV2): Promise<AgentPanelRoute> {
  try {
    let nextRoute: AgentPanelRoute = CLOSE_ROUTE;
    const saveStatus = createDduiObservable("");
    const listBody = createDduiObservable("");

    // Fetch saved sessions list. The host returns them under `data.sessions`;
    // `data.saved` is tolerated for older payloads.
    const fetchSaved = async (): Promise<SessionSavedInfo[]> => {
      const resp = await requestSession(player.name, "saved");
      if (!resp.ok) {
        listBody.setData("会话同步不可用。");
        return [];
      }
      const saved = readSavedSessions(resp.data);
      listBody.setData(saved.length > 0 ? formatSavedList(saved, 0, PAGE_SIZE) : "暂无保存的会话。");
      return saved;
    };

    // Initial fetch
    await fetchSaved();

    const form = createCustomForm(player, "会话文件管理")
      .closeButton()
      .label(saveStatus)
      .spacer()
      .divider()
      .spacer()
      .label(listBody)
      .spacer()
      .divider()
      .spacer()
      .button("保存当前会话", async () => {
        const resp = await requestSession(player.name, "save", uiState.activeConversationId);
        if (resp.ok && resp.data?.session_id) {
          const sid = resp.data.session_id as string;
          saveStatus.setData(`✅ 已保存: ${sid}`);
          await fetchSaved();
        } else {
          saveStatus.setData(`❌ 保存失败: ${formatHostError(resp.error)}`);
        }
      })
      .spacer()
      .button("返回", () => {
        saveAgentUiState(player, uiState);
        form.close();
      });

    // Reuse the list already fetched above; the host sorts newest first, but
    // re-sort defensively by the timestamp it actually provides.
    const savedList = (await fetchSaved()).slice();
    savedList.sort((a, b) => savedTimestamp(b).localeCompare(savedTimestamp(a)));

    // Paginated: only first PAGE_SIZE shown (simple approach)
    const pageItems = savedList.slice(0, PAGE_SIZE);

    if (pageItems.length === 0) {
      form.label("暂无已保存的会话记录。");
    }

    for (const item of pageItems) {
      const displayLabel = `${item.title || "未命名"} · ${item.message_count}条 · ${formatSavedTimestamp(item)}`;
      form
        .label(displayLabel)
        .button("恢复", () => {
          const doRestore = async () => {
            const restoreResp = await requestSession(player.name, "restore", undefined, item.session_id);
            if (restoreResp.ok) {
              player.sendMessage("MCBE AI Agent: 会话已恢复。");
              saveAgentUiState(player, uiState);
            } else {
              player.sendMessage(`MCBE AI Agent: 恢复失败: ${formatHostError(restoreResp.error)}`);
            }
            nextRoute = MAIN_ROUTE;
            form.close();
          };
          void doRestore();
        })
        .button("删除", () => {
          const confirmDelete = async () => {
            const confirmResp = await showActionFormSafely(
              player,
              createActionForm("确认删除", `确定要删除会话「${item.title || "未命名"}」吗？`)
                .button("删除")
                .button("取消")
            );
            if (!confirmResp || confirmResp.selection !== 0) {
              return;
            }
            const delResp = await requestSession(player.name, "delete", undefined, item.session_id);
            if (delResp.ok) {
              player.sendMessage("MCBE AI Agent: 已删除会话。");
              nextRoute = { panel: "sessionFiles" };
              form.close();
            } else {
              player.sendMessage(`MCBE AI Agent: 删除失败: ${formatHostError(delResp.error)}`);
            }
          };
          void confirmDelete();
        });
    }

    const shown = await showCustomFormSafely(player, form);
    if (!shown.ok && nextRoute.panel === "close") {
      saveAgentUiState(player, uiState);
      return CLOSE_ROUTE;
    }

    return nextRoute;
  } catch {
    player.sendMessage("MCBE AI Agent: 表单暂时无法打开，请稍后再试。");
    saveAgentUiState(player, uiState);
    return CLOSE_ROUTE;
  }
}

/** The host returns saved sessions under `data.sessions`; tolerate `data.saved`. */
function readSavedSessions(data: Record<string, unknown>): SessionSavedInfo[] {
  const candidate = data.sessions ?? data.saved;
  return Array.isArray(candidate) ? (candidate as SessionSavedInfo[]) : [];
}

/** The host timestamps saved sessions as `saved_at`; tolerate `updated_at`. */
function savedTimestamp(item: SessionSavedInfo): string {
  return item.saved_at ?? item.updated_at ?? "";
}

function formatSavedTimestamp(item: SessionSavedInfo): string {
  const stamp = savedTimestamp(item);
  return stamp ? stamp.slice(0, 16) : "时间未知";
}

function formatSavedList(saved: SessionSavedInfo[], pageIndex: number, _pageSize: number): string {
  if (saved.length === 0) {
    return "暂无保存的会话。";
  }

  return saved
    .slice(pageIndex * _pageSize, (pageIndex + 1) * _pageSize)
    .map((item) => {
      const title = item.title || "未命名";
      return `${title} · ${item.message_count}条 · ${formatSavedTimestamp(item)}`;
    })
    .join("\n\n---\n\n");
}
