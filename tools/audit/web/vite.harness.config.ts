import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import { viteSingleFile } from "vite-plugin-singlefile";

/**
 * 组件级 harness 构建：每个组件一个 dev/<name>.html 入口，产物写到 /tmp，
 * **不碰** tools/audit/static（多个代理并行时不能互相覆盖产物）。
 *
 * 用法：
 *   HARNESS=ledger pnpm harness
 *   HARNESS=strip HARNESS_OUT=/tmp/audit-harness-strip pnpm harness
 *
 * 产物是单个 html，用 `python3 -m http.server` 起在本地端口后用 playwright-cli 截图。
 */
const name = process.env.HARNESS ?? "ledger";
const outDir = process.env.HARNESS_OUT ?? `/tmp/audit-harness-${name}`;
const cacheDir = process.env.HARNESS_CACHE ?? `/tmp/audit-vite-cache-${name}`;

export default defineConfig({
  base: "./",
  cacheDir,
  plugins: [react(), viteSingleFile({ removeViteModuleLoader: true })],
  build: {
    outDir,
    emptyOutDir: true,
    target: "es2022",
    cssCodeSplit: false,
    assetsInlineLimit: 100_000_000,
    rollupOptions: { input: `dev/${name}.html` },
  },
});
