import { build } from "esbuild";

await build({
  entryPoints: ["scripts/main.ts"],
  bundle: true,
  format: "esm",
  platform: "neutral",
  target: "es2022",
  external: ["@minecraft/*"],
  outfile: "behavior_packs/{{PACK_NAME}}/scripts/main.js",
  logLevel: "info",
});
