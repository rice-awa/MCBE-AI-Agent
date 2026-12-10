#!/usr/bin/env node

/**
 * Verify that the sibling mcbe-ws-sdk addon TypeScript source is available.
 *
 * The product addon imports the SDK source directly (same tag as the Python
 * wheel); it does not vendor a copy of the codec or transport. This check
 * fails fast with a clear message when that checkout is missing.
 */

import { existsSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const addonRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const sdkRoot = process.env.MCBEWS_SDK_SOURCE_DIR
  ? resolve(process.env.MCBEWS_SDK_SOURCE_DIR)
  : resolve(addonRoot, "..", "mcbe-ws-sdk", "addon", "scripts");

const required = [
  "bootstrap.ts",
  "bridge/router.ts",
  "bridge/capabilityRegistry.ts",
  "bridge/v2/runtime.ts",
  "bridge/v2/streams.ts",
  "bridge/v2/transport.ts",
  "bridge/v2/assets.ts",
];

const missing = required.filter((relative) => {
  const path = join(sdkRoot, relative);
  return !existsSync(path) || readFileSync(path, "utf8").length === 0;
});

if (missing.length > 0) {
  throw new Error(
    `MCBE-WS-SDK addon source not found under ${sdkRoot}. Missing: ${missing.join(", ")}. ` +
      "Install or check out the matching mcbe-ws-sdk tag, or set MCBEWS_SDK_SOURCE_DIR."
  );
}

console.log(`MCBE-WS-SDK addon source is available: ${sdkRoot}`);
