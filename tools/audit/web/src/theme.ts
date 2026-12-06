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
