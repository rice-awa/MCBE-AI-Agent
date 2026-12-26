import type { Player } from "@minecraft/server";

import { formatHostError, LOGIN_HINT, parseNumericId, requestSession, submitChat } from "../../bridge/hostClient";
import { createHistoryId, getRecentTurns } from "../history";
import type { AgentUiStateV2 } from "../state";
import { bucketDisplayId, getActiveBucket } from "../state";
import { createCustomForm, createDduiObservable, showCustomFormSafely } from "../forms/formAdapter";
import { saveAgentUiState } from "../storage";
import { recordPromptSent, syncLocalHistoryCount } from "../stats";
import type { AgentPanelRoute } from "./routes";
import { CLOSE_ROUTE, MAIN_ROUTE } from "./routes";

const RECENT_TURNS_COUNT = 5;

/**
 * 主面板。
 *
 * 布局：
 * 1. 标题行: ✦ #numeric_id · 标题 [切换]
 * 2. 状态行: 桥接状态 / 生成中 / 完成+token
 * 3. 最近 5 轮完整对话（无 tool）
 * 4. 输入框 + [发送] [新会话] [全部对话] [更多]
 */
export async function showAgentConsole(player: Player, uiState: AgentUiStateV2): Promise<AgentPanelRoute> {
  try {
    const titleLine = createDduiObservable(buildTitleLine(uiState));
    const statusLine = createDduiObservable(buildStatusLine(uiState));
    const conversationBody = createDduiObservable(buildConversationBody(uiState));
    const messageValue = createDduiObservable("");
    let loginRequired = false;
    let nextRoute: AgentPanelRoute = MAIN_ROUTE;

    // ── Refresh function (injected into uiState for external calls) ──
    const refreshConversation = () => {
      titleLine.setData(buildTitleLine(uiState));
      statusLine.setData(loginRequired ? LOGIN_HINT : buildStatusLine(uiState));
      conversationBody.setData(buildConversationBody(uiState));
    };
    uiState.refreshConversation = refreshConversation;

    // ── Build form ──
    const form = createCustomForm(player, "MCBE AI Agent")
      .closeButton()
      // Title row
      .label(titleLine)
      .button("切换", () => {
        nextRoute = { panel: "conversationList" };
        saveAgentUiState(player, uiState);
        form.close();
      })
      .spacer()
      // Status row
      .label(statusLine)
      .spacer()
      .divider()
      .spacer()
      // Conversation body
      .label(conversationBody)
      .spacer()
      .divider()
      .spacer()
      // Input field
      .textField("消息内容", messageValue, { description: "发送后面板会保持打开" })
      .spacer()
      // Four buttons row
      .button("发送", () => {
        // Disable send when streaming
        if (uiState.isStreaming) {
          player.sendMessage("MCBE AI Agent: 正在生成回复，请稍后。");
          return;
        }

        const message = messageValue.getData().trim();
        if (!message) {
          player.sendMessage("MCBE AI Agent: 消息不能为空。");
          return;
        }

        loginRequired = false;
        uiState.bridgeStatus.setData("connecting");
        messageValue.setData("");
        refreshConversation();

        const conversationId = uiState.activeConversationId;
        // The host records the turn server-side and streams the answer back;
        // only accept the local echo once it confirms the turn was accepted, so
        // a rejected submit never leaves a phantom user line in the UI.
        void submitChat(player.name, conversationId, message).then((result) => {
          if (result.ok && result.accepted) {
            const now = Date.now();
            const bucket = getActiveBucket(uiState);
            bucket.history = [
              ...bucket.history,
              {
                id: createHistoryId("ui", now),
                role: "user",
                content: message,
                createdAt: now,
                source: "ui",
              },
            ];
            uiState.lastPrompt.setData(message);
            uiState.stats = syncLocalHistoryCount(recordPromptSent(uiState.stats, now), bucket.history.length);
            uiState.bridgeStatus.setData("sent");
            player.sendMessage("MCBE AI Agent: 消息已发送至 AI 服务。");
          } else {
            loginRequired = result.reason === "UNAUTHORIZED";
            uiState.bridgeStatus.setData("error");
            // Restore the text so the player can retry without retyping.
            messageValue.setData(message);
            if (result.reason === "BUSY" || result.reason === "QUEUE_FULL") {
              player.sendMessage("MCBE AI Agent: AI 正忙，请稍后再试。");
            } else if (result.error) {
              player.sendMessage(`MCBE AI Agent: 发送失败: ${formatHostError(result.error)}`);
            } else {
              player.sendMessage(`MCBE AI Agent: 发送失败: ${describeReason(result.reason)}`);
            }
          }
          uiState.refreshConversation?.();
          const saveResult = saveAgentUiState(player, uiState);
          if (!saveResult.ok) {
            player.sendMessage("MCBE AI Agent: 保存历史失败，本次仅内存生效。");
          }
        });
      })
      .button("新会话", () => {
        const createNew = async () => {
          const resp = await requestSession(player.name, "new");
          if (resp.ok) {
            const data = resp.data as {
              conversation_id?: string;
              numeric_id?: number | string | null;
              short_id?: string;
              title?: string;
            };
            if (data.conversation_id) {
              // Switch local state to new conversation using the host's id.
              uiState.activeConversationId = data.conversation_id;
              const numericId = parseNumericId(data.numeric_id);
              const bucket = uiState.conversations[data.conversation_id] ?? {
                id: data.conversation_id,
                shortLabel: data.short_id ?? "",
                title: data.title ?? "",
                history: [],
                lastActiveAt: Date.now(),
              };
              if (numericId !== null) bucket.numericId = numericId;
              if (data.short_id) bucket.shortLabel = data.short_id;
              if (data.title) bucket.title = data.title;
              uiState.conversations[data.conversation_id] = bucket;
              if (!uiState.conversationOrder.includes(data.conversation_id)) {
                uiState.conversationOrder.unshift(data.conversation_id);
              }
              // Reset streaming state
              uiState.isStreaming = false;
              uiState.streamingConversationId = null;
              uiState.streamingChars = 0;
              uiState.streamingText = "";
              // Reset token stats for session
              uiState.stats = {
                ...uiState.stats,
                sessionInputTokens: 0,
                sessionOutputTokens: 0,
                sessionTokensCombined: 0,
                roundInputTokens: 0,
                roundOutputTokens: 0,
                roundTokensCombined: 0,
              };
              refreshConversation();
              saveAgentUiState(player, uiState);
            }
          } else {
            player.sendMessage(`MCBE AI Agent: 新建会话失败: ${formatHostError(resp.error)}`);
          }
        };
        void createNew();
      })
      .button("全部对话", () => {
        nextRoute = { panel: "conversationPreview" };
        saveAgentUiState(player, uiState);
        form.close();
      })
      .button("更多", () => {
        nextRoute = { panel: "more" };
        saveAgentUiState(player, uiState);
        form.close();
      })
      .spacer()
      .divider();

    // ── Show form ──
    const shown = await showCustomFormSafely(player, form);
    if (!shown.ok || (shown.closedByUser && nextRoute.panel === "main")) {
      saveAgentUiState(player, uiState);
      uiState.refreshConversation = undefined;
      return CLOSE_ROUTE;
    }

    if (nextRoute.panel !== "main") {
      uiState.refreshConversation = undefined;
    }
    return nextRoute;
  } catch {
    player.sendMessage("MCBE AI Agent: 表单暂时无法打开，请稍后再试。");
    saveAgentUiState(player, uiState);
    uiState.refreshConversation = undefined;
    return CLOSE_ROUTE;
  }
}

// ── Build functions ──

/** Map a host submit rejection reason to a readable Chinese hint. */
function describeReason(reason: string): string {
  switch (reason) {
    case "BRIDGE_NOT_READY":
      return "尚未连接 AI 服务，请等待连接就绪";
    case "SHUTTING_DOWN":
      return "服务正在关闭";
    case "CONNECTION_CLOSED":
      return "连接已断开，请重新连接";
    case "UNAUTHORIZED":
      return LOGIN_HINT;
    case "INVALID_PLAYER":
      return "无法识别玩家身份";
    case "EMPTY_MESSAGE":
      return "消息不能为空";
    case "UNKNOWN_PROVIDER":
      return "当前模型配置无效";
    default:
      return reason || "未知原因";
  }
}

function buildTitleLine(uiState: AgentUiStateV2): string {
  const bucket = getActiveBucket(uiState);

  if (uiState.isStreaming) {
    const chars = uiState.streamingChars ?? 0;
    return `✦ 生成中 ${chars} chars`;
  }

  const displayId = bucketDisplayId(bucket);
  const title = bucket.title || "未命名";
  return displayId ? `✦ ${displayId} · ${title}` : `✦ ${title}`;
}

function buildStatusLine(uiState: AgentUiStateV2): string {
  if (uiState.isStreaming) {
    const chars = uiState.streamingChars ?? 0;
    return `⏳ 生成中… (${chars} chars) · 新建或切换会话会取消未完成的请求`;
  }

  const stats = uiState.stats;
  if (stats.roundTokensCombined > 0) {
    return `✓ 完成 · 本轮 ${stats.roundInputTokens}/${stats.roundOutputTokens} tokens (合计${stats.roundTokensCombined})`;
  }

  return `桥接状态: ${uiState.bridgeStatus.getData()} · 消息数: ${getActiveBucket(uiState).history.length}`;
}

function buildConversationBody(uiState: AgentUiStateV2): string {
  const bucket = getActiveBucket(uiState);
  const items = getRecentTurns(bucket.history, RECENT_TURNS_COUNT * 2);

  if (items.length === 0 && !uiState.isStreaming) {
    return "暂无对话记录。输入消息开始聊天。";
  }

  const lines = items.map((item) => {
    const roleLabel = item.role === "user" ? "你" : "AI";
    return `${roleLabel}: ${item.content}`;
  });

  // Append streaming text with cursor (typewriter effect)
  if (uiState.isStreaming && uiState.streamingText) {
    lines.push(`AI: ${uiState.streamingText}▌`);
  }

  return lines.join("\n\n---\n\n");
}
