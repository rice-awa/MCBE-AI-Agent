import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import { viteSingleFile } from "vite-plugin-singlefile";

// The committed build artifact is served unchanged by tools/audit/server.py,
// so everything must end up in a single tools/audit/static/index.html.
export default defineConfig({
  base: "./",
  plugins: [react(), viteSingleFile({ removeViteModuleLoader: true })],
  build: {
    outDir: "../static",
    emptyOutDir: false,
    target: "es2022",
    cssCodeSplit: false,
    assetsInlineLimit: 100_000_000,
  },
  server: {
    port: 5174,
    proxy: {
      "/api": "http://127.0.0.1:8765",
    },
  },
});
