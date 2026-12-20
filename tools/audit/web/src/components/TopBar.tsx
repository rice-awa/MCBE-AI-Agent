import { MenuOutlined, MoonOutlined, SunOutlined } from "@ant-design/icons";
import { useEffect, useState, type RefObject } from "react";
import type { LiveStatus } from "../store";
import type { ThemeMode } from "../theme";
import type { View } from "../url";

const LIVE_TEXT: Record<LiveStatus, string> = {
  connecting: "连接中",
  live: "实时",
  retry: "重连中",
  off: "离线",
};

interface TopBarProps {
  view: View;
  onViewChange: (view: View) => void;
  query: string;
  onQueryChange: (query: string) => void;
  live: LiveStatus;
  runningCount: number;
  themeMode: ThemeMode;
  onToggleTheme: () => void;
  onOpenSide: () => void;
  searchRef: RefObject<HTMLInputElement | null>;
}

/** 顶栏：品牌 / 实时状态 / 视图切换 / 搜索 / 主题。搜索输入自带 160ms 防抖。 */
export function TopBar({
  view,
  onViewChange,
  query,
  onQueryChange,
  live,
  runningCount,
  themeMode,
  onToggleTheme,
  onOpenSide,
  searchRef,
}: TopBarProps) {
  const usage = view === "usage" || view === "session-usage";
  const [draft, setDraft] = useState(query);

  useEffect(() => setDraft(query), [query]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      const next = draft.trim();
      if (next !== query) onQueryChange(next);
    }, 160);
    return () => window.clearTimeout(timer);
  }, [draft, query, onQueryChange]);

  return (
    <header className="audit-top">
      {!usage && <button type="button" className="audit-icon-btn audit-only-narrow" onClick={onOpenSide} aria-label="会话列表">
        <MenuOutlined />
      </button>}
      <div className="audit-brand">
        <span className="audit-logo" aria-hidden="true" />
        <b>MCBE Agent Audit</b>
      </div>
      <span className={`audit-live audit-live--${live}`}>
        <i aria-hidden="true" />
        {LIVE_TEXT[live]}
        {runningCount > 0 ? ` · ${runningCount} 个运行中` : ""}
      </span>
      <div className="audit-seg" role="tablist" aria-label="视图" data-active={usage ? "usage" : view}>
        <button type="button" role="tab" aria-selected={view === "sessions"} className={view === "sessions" ? "on" : ""} onClick={() => onViewChange("sessions")}>
          会话
        </button>
        <button type="button" role="tab" aria-selected={view === "requests"} className={view === "requests" ? "on" : ""} onClick={() => onViewChange("requests")}>
          全部请求
        </button>
        <button type="button" role="tab" aria-selected={usage} className={usage ? "on" : ""} onClick={() => onViewChange("usage")}>
          用量统计
        </button>
      </div>
      {!usage && <div className="audit-search">
        <input
          ref={searchRef}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="搜索会话、消息、工具…  按 /"
          aria-label="搜索"
          autoComplete="off"
        />
      </div>}
      <span className="audit-spacer" />
      <button
        type="button"
        className="audit-icon-btn"
        onClick={onToggleTheme}
        aria-label={themeMode === "dark" ? "切换到浅色" : "切换到深色"}
        title={themeMode === "dark" ? "切换到浅色" : "切换到深色"}
      >
        {themeMode === "dark" ? <SunOutlined /> : <MoonOutlined />}
      </button>
    </header>
  );
}
