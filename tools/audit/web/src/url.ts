/**
 * 深链：把视图 / 会话 / 选中步骤 / 搜索 / 投影写进 URL query，刷新不丢状态。
 * 用 history.replaceState，不产生历史栈（浏览器后退不会一格格退回每次点击）。
 */
import type { StripMode } from "./types";

export type View = "sessions" | "requests" | "usage" | "session-usage";

export interface UrlState {
  view: View;
  player: string | null;
  conversation: string | null;
  stepId: string | null;
  query: string;
  mode: StripMode;
}

export function readUrl(): UrlState {
  const p = new URLSearchParams(window.location.search);
  const view = p.get("view");
  const mode = p.get("mode");
  return {
    view: view === "requests" || view === "usage" || (view === "session-usage" && p.get("p")) ? view : "sessions",
    player: p.get("p") || null,
    conversation: p.get("c") || null,
    stepId: p.get("step"),
    query: p.get("q") ?? "",
    mode: mode === "duration" || mode === "actual" ? mode : "equal",
  };
}

export function writeUrl(state: UrlState): void {
  const p = new URLSearchParams();
  if (state.view !== "sessions") p.set("view", state.view);
  if (state.player) p.set("p", state.player);
  if (state.conversation) p.set("c", state.conversation);
  if (state.stepId) p.set("step", state.stepId);
  if (state.query) p.set("q", state.query);
  if (state.mode !== "equal") p.set("mode", state.mode);
  const qs = p.toString();
  const next = qs ? `${window.location.pathname}?${qs}` : window.location.pathname;
  if (next !== `${window.location.pathname}${window.location.search}`) {
    window.history.replaceState(null, "", next);
  }
}
