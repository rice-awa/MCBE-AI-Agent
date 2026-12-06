import { theme as antdTheme, type ThemeConfig } from "antd";

export type ThemeMode = "light" | "dark";

const STORAGE_KEY = "mcbe-audit-theme";

export function readStoredTheme(): ThemeMode | null {
  try {
    const value = window.localStorage.getItem(STORAGE_KEY);
    return value === "light" || value === "dark" ? value : null;
  } catch {
    return null;
  }
}

export function systemTheme(): ThemeMode {
  try {
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  } catch {
    return "light";
  }
}

export function initialTheme(): ThemeMode {
  return readStoredTheme() ?? systemTheme();
}

export function persistTheme(mode: ThemeMode): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, mode);
  } catch {
    // Storage can be unavailable in hardened browser contexts; keep the session value.
  }
}

export function applyThemeToDocument(mode: ThemeMode): void {
  document.documentElement.dataset.theme = mode;
  document.documentElement.style.colorScheme = mode;
}

/** 切换主题期间挂在 <html> 上的 class（样式在 styles/tokens.css）。 */
const THEME_SWITCH_CLASS = "audit-theme-switching";
/** 略大于 --dur-base（200ms）：等颜色过渡跑完再撤掉 class。 */
const THEME_SWITCH_MS = 260;
let themeSwitchTimer: number | undefined;

/**
 * 带过渡地切换主题。
 *
 * 颜色过渡只在切换的这一小段时间里对全页生效（`html.audit-theme-switching *`），
 * 平时不生效，所以不影响「高频交互瞬时」的那些决定。
 *
 * 必须先挂 class 再强制一次样式计算：两者放在同一帧里，浏览器只看得到新颜色，
 * 不会启动过渡。
 */
export function transitionThemeToDocument(mode: ThemeMode): void {
  const root = document.documentElement;
  if (root.dataset.theme === mode) return;
  root.classList.add(THEME_SWITCH_CLASS);
  // 强制样式计算：让「旧颜色 + 已有 transition」成为过渡的起点。
  void root.offsetWidth;
  applyThemeToDocument(mode);
  window.clearTimeout(themeSwitchTimer);
  themeSwitchTimer = window.setTimeout(() => {
    root.classList.remove(THEME_SWITCH_CLASS);
  }, THEME_SWITCH_MS);
}

const CJK_FONT_FAMILY =
  '"PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", "Source Han Sans SC", ' +
  "system-ui, -apple-system, \"Segoe UI\", sans-serif";

export function auditThemeConfig(mode: ThemeMode): ThemeConfig {
  return {
    algorithm: mode === "dark" ? antdTheme.darkAlgorithm : antdTheme.defaultAlgorithm,
    token: {
      colorPrimary: mode === "dark" ? "#9a97ff" : "#4f46e5",
      colorInfo: mode === "dark" ? "#9a97ff" : "#4f46e5",
      colorSuccess: mode === "dark" ? "#4ade80" : "#0f7b5f",
      colorError: mode === "dark" ? "#f87171" : "#c0362c",
      colorWarning: mode === "dark" ? "#facc15" : "#a16207",
      borderRadius: 10,
      fontFamily: CJK_FONT_FAMILY,
      fontSize: 13,
      lineHeight: 1.5,
    },
    components: {
      Layout: {
        headerBg: "transparent",
        bodyBg: "transparent",
        siderBg: "transparent",
      },
      Table: {
        cellPaddingBlockSM: 7,
        cellPaddingInlineSM: 10,
      },
      Tabs: {
        horizontalMargin: "0 0 14px 0",
      },
    },
  };
}
