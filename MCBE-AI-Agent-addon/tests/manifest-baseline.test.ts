import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

type PackageJson = { dependencies: Record<string, string> };
type ModuleDependency = { module_name: string; version: string };
type PackManifest = {
  header: { min_engine_version: number[] };
  dependencies?: Array<ModuleDependency>;
};

/**
 * Approved Script API baseline for the 1.26.30 engine (see mcbe-ws-sdk
 * tests/manifest.test.ts). Requesting a newer module version than the engine
 * bundles makes Minecraft fail with "failed to create context" before any
 * addon code runs — including simulated-player creation.
 */
const APPROVED_SERVER_MODULE = "2.8.0";
const APPROVED_SERVER_UI_MODULE = "2.1.0";
const APPROVED_GAMETEST_MODULE = "1.0.0-beta";
const APPROVED_MIN_ENGINE_VERSION = [1, 26, 30];

const readJson = <T>(relativePath: string): T =>
  JSON.parse(
    readFileSync(fileURLToPath(new URL(`../${relativePath}`, import.meta.url)), "utf-8"),
  ) as T;

const moduleVersions = (manifest: PackManifest): Record<string, string> =>
  Object.fromEntries(
    (manifest.dependencies ?? [])
      .filter((item) => typeof item.module_name === "string")
      .map((item) => [item.module_name, item.version]),
  );

const BEHAVIOR_MANIFEST = "behavior_packs/MCBE-AI-Agent/manifest.json";
const RESOURCE_MANIFEST = "resource_packs/MCBE-AI-Agent/manifest.json";

describe("addon engine baseline", () => {
  it("requests the module versions bundled by the 1.26.30 engine", () => {
    const packageJson = readJson<PackageJson>("package.json");
    const versions = moduleVersions(readJson<PackManifest>(BEHAVIOR_MANIFEST));

    expect(packageJson.dependencies["@minecraft/server"]).toBe(APPROVED_SERVER_MODULE);
    expect(packageJson.dependencies["@minecraft/server-ui"]).toBe(APPROVED_SERVER_UI_MODULE);

    expect(versions["@minecraft/server"]).toBe(APPROVED_SERVER_MODULE);
    expect(versions["@minecraft/server-ui"]).toBe(APPROVED_SERVER_UI_MODULE);
    expect(versions["@minecraft/server-gametest"]).toBe(APPROVED_GAMETEST_MODULE);
  });

  it("declares the engine that provides those module versions", () => {
    for (const manifestPath of [BEHAVIOR_MANIFEST, RESOURCE_MANIFEST]) {
      expect(
        readJson<PackManifest>(manifestPath).header.min_engine_version,
        manifestPath,
      ).toEqual(APPROVED_MIN_ENGINE_VERSION);
    }
  });
});
