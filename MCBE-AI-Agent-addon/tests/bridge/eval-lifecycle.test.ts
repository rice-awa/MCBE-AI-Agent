import { beforeEach, describe, expect, it, vi } from "vitest";

import { world } from "@minecraft/server";

import { handleEvalExecute, resetExecuteStateForTests } from "../../scripts/bridge/capabilities/eval/execute";
import {
  currentGeneration,
  isCurrentGeneration,
  markWorldReady,
  resetLifecycleForTests,
} from "../../scripts/bridge/capabilities/eval/lifecycle";
import { handleEvalPing, resetProbeForTests } from "../../scripts/bridge/capabilities/eval/probe";
import { handleEvalSubscribe, resetSubscriptionsForTests } from "../../scripts/bridge/capabilities/eval/subscriptions";
import { resetTimersForTests } from "../../scripts/bridge/capabilities/eval/timers";
import type { CapabilityContext } from "../../scripts/bridge/sdk";

function makeContext(): CapabilityContext {
  return {
    caller: { kind: "server" },
    requestVersion: 2,
    metadata: {},
    client: { request: vi.fn(), notify: vi.fn(), stream: vi.fn() },
  } as unknown as CapabilityContext;
}

function breakWorldReadiness(): void {
  vi.spyOn(world, "getAllPlayers").mockImplementation(() => {
    throw new Error("world is not loaded");
  });
}

describe("eval lifecycle", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    resetLifecycleForTests();
    resetProbeForTests();
    resetExecuteStateForTests();
    resetSubscriptionsForTests();
    resetTimersForTests();
  });

  it("returns WORLD_NOT_READY from execute, subscribe and ping before the world loads", async () => {
    breakWorldReadiness();

    await expect(handleEvalExecute({ code: "return 1" }, makeContext())).resolves.toMatchObject({
      ok: false,
      reason: "WORLD_NOT_READY",
    });
    await expect(
      handleEvalSubscribe({ key: "k", signal: "world.afterEvents.itemUse", code: "" }, makeContext())
    ).resolves.toMatchObject({ ok: false, reason: "WORLD_NOT_READY" });
    await expect(handleEvalPing()).resolves.toMatchObject({
      ok: false,
      reason: "WORLD_NOT_READY",
      world_ready: false,
    });
  });

  it("latches readiness when the fallback probe succeeds", async () => {
    breakWorldReadiness();
    await expect(handleEvalPing()).resolves.toMatchObject({ reason: "WORLD_NOT_READY" });

    vi.restoreAllMocks();
    await expect(handleEvalPing()).resolves.toMatchObject({ ok: true });
  });

  it("invalidates the previous generation on markWorldReady", () => {
    const before = currentGeneration();
    expect(isCurrentGeneration(before)).toBe(true);

    markWorldReady();
    expect(isCurrentGeneration(before)).toBe(false);
    expect(isCurrentGeneration(currentGeneration())).toBe(true);
  });

  it("probes lazily on the first ping and reuses the cache", async () => {
    markWorldReady();
    const getAllPlayers = vi.spyOn(world, "getAllPlayers");

    const first = await handleEvalPing();
    expect(first).toMatchObject({
      ok: true,
      eval_available: true,
      direct_subscribe: true,
      world_ready: true,
      mode_supported: ["function", "expr"],
    });

    const second = await handleEvalPing();
    expect(second).toEqual(first);
    expect(getAllPlayers).toHaveBeenCalledTimes(1);
  });
});
