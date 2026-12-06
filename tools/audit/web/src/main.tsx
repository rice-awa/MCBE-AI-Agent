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
  transitionThemeToDocument,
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
    // 先把 <html> 的颜色过渡挂起来，再让 antd 跟着换主题。
    transitionThemeToDocument(next);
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
