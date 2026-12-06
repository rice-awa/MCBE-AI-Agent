import { App as AntdApp, ConfigProvider } from "antd";
import zhCN from "antd/locale/zh_CN";
import { StrictMode, useEffect, useMemo, useState } from "react";
import { createRoot } from "react-dom/client";
import AuditApp from "./App";
import {
  applyThemeToDocument,
  auditThemeConfig,
  initialTheme,
  persistTheme,
  readStoredTheme,
  systemTheme,
  type ThemeMode,
} from "./theme";
import "./styles/tokens.css";
import "./styles/atoms.css";
import "./styles/app.css";

function Root() {
  const [mode, setMode] = useState<ThemeMode>(initialTheme);

  useEffect(() => {
    applyThemeToDocument(mode);
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = () => {
      if (!readStoredTheme()) setMode(systemTheme());
    };
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, [mode]);

  const themeConfig = useMemo(() => auditThemeConfig(mode), [mode]);

  const toggleTheme = () => {
    const next: ThemeMode = mode === "dark" ? "light" : "dark";
    persistTheme(next);
    // 同步翻转 CSS 变量：antd 会在同一次渲染里换主题，两边必须同一帧生效，
    // 否则会有一帧「antd 已深色、自定义边框还是浅色」的白边。
    applyThemeToDocument(next);
    setMode(next);
  };

  return (
    <ConfigProvider locale={zhCN} theme={themeConfig}>
      <AntdApp>
        <AuditApp themeMode={mode} onToggleTheme={toggleTheme} />
      </AntdApp>
    </ConfigProvider>
  );
}

// Apply the persisted/system theme before the first paint to avoid a flash.
applyThemeToDocument(initialTheme());

const container = document.getElementById("root");
if (!container) throw new Error("#root element is missing");

createRoot(container).render(
  <StrictMode>
    <Root />
  </StrictMode>,
);
