import { beforeEach, describe, expect, it, vi } from "vitest";

import { __emitAfterEvent, __resetMinecraftServerMock, system } from "@minecraft/server";

import { markWorldReady, resetLifecycleForTests, currentGeneration } from "../../scripts/bridge/capabilities/eval/lifecycle";
import { resetProbeForTests } from "../../scripts/bridge/capabilities/eval/probe";
import {
  handleEvalRegistry,
  handleEvalSubscribe,
  handleEvalUnsubscribe,
  registerPlayerLeaveCleanup,
  resetSubscriptionsForTests,
} from "../../scripts/bridge/capabilities/eval/subscriptions";
import { resetTimersForTests } from "../../scripts/bridge/capabilities/eval/timers";
import type { CapabilityContext } from "../../scripts/bridge/sdk";

type Harness = { context: CapabilityContext; notify: ReturnType<typeof vi.fn> };

function makeHarness(): Harness {
  const notify = vi.fn(async () => {});
  const context = {
    caller: { kind: "server" },
    requestVersion: 2,
    metadata: {},
    client: { request: vi.fn(), notify, stream: vi.fn() },
  } as unknown as CapabilityContext;
  return { context, notify };
}

function subscribe(harness: Harness, key: string, code = "", owner = "player:rice"): Promise<Record<string, unknown>> {
  return handleEvalSubscribe(
    { key, signal: "world.afterEvents.itemUse", code, owner },
    harness.context
  );
}

describe("eval subscriptions", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    resetLifecycleForTests();
    resetProbeForTests();
    resetSubscriptionsForTests();
    resetTimersForTests();
    __resetMinecraftServerMock();
    markWorldReady();
  });

  it("registers a handler and reports hits without leaking code", async () => {
    const harness = makeHarness();
    await expect(subscribe(harness, "k1")).resolves.toMatchObject({
      ok: true,
      key: "k1",
      signal: "world.afterEvents.itemUse",
      active: true,
    });

    __emitAfterEvent("itemUse", { itemStack: { typeId: "minecraft:diamond" } });

    const registry = handleEvalRegistry();
    expect(registry).toMatchObject({
      ok: true,
      size: 1,
      entries: [{ key: "k1", signal: "world.afterEvents.itemUse", owner: "player:rice", hits: 1 }],
    });
    expect(JSON.stringify(registry)).not.toContain("ctx");
  });

  it("is idempotent per key", async () => {
    const harness = makeHarness();
    await subscribe(harness, "k1");
    await subscribe(harness, "k1");
    await subscribe(harness, "k1");

    expect(handleEvalRegistry().size).toBe(1);
    __emitAfterEvent("itemUse", {});
    expect((handleEvalRegistry().entries as Array<{ hits: number }>)[0].hits).toBe(1);
  });

  it("removes the handler on unsubscribe", async () => {
    const harness = makeHarness();
    await subscribe(harness, "k1");

    expect(handleEvalUnsubscribe({ key: "k1" })).toEqual({ ok: true, key: "k1", removed: true });
    __emitAfterEvent("itemUse", {});
    expect(handleEvalRegistry().size).toBe(0);
    expect(handleEvalUnsubscribe({ key: "missing" })).toEqual({ ok: true, key: "missing", removed: false });
  });

  it("rejects unknown and before-event signals", async () => {
    const harness = makeHarness();
    await expect(
      handleEvalSubscribe({ key: "k", signal: "world.afterEvents.nope", code: "" }, harness.context)
    ).resolves.toMatchObject({ ok: false, reason: "UNKNOWN_SIGNAL" });
    await expect(
      handleEvalSubscribe({ key: "k", signal: "world.beforeEvents.itemUse", code: "" }, harness.context)
    ).resolves.toMatchObject({ ok: false, reason: "BEFORE_EVENTS_UNSUPPORTED" });
    await expect(
      handleEvalSubscribe({ key: "k", signal: "somewhere.afterEvents.x", code: "" }, harness.context)
    ).resolves.toMatchObject({ ok: false, reason: "UNKNOWN_SIGNAL" });
  });

  it("evicts the oldest registration past the limit", async () => {
    const harness = makeHarness();
    for (let index = 0; index < 33; index += 1) {
      const result = await subscribe(harness, `k${index}`);
      if (index === 32) expect(result).toMatchObject({ ok: true, evicted: "k0" });
    }

    const registry = handleEvalRegistry();
    expect(registry.size).toBe(32);
    const keys = (registry.entries as Array<{ key: string }>).map((entry) => entry.key);
    expect(keys).not.toContain("k0");
    expect(keys).toContain("k32");
  });

  it("keeps dispatching after a handler throws", async () => {
    const harness = makeHarness();
    await subscribe(harness, "k1", 'throw new Error("boom");');

    expect(() => __emitAfterEvent("itemUse", {})).not.toThrow();
    expect(() => __emitAfterEvent("itemUse", {})).not.toThrow();
    expect((handleEvalRegistry().entries as Array<{ hits: number }>)[0].hits).toBe(2);
  });

  it("sends at most one eval_event notification per key per tick", async () => {
    const harness = makeHarness();
    await subscribe(harness, "k1");

    system.currentTick = 0;
    __emitAfterEvent("itemUse", {});
    __emitAfterEvent("itemUse", {});
    expect(harness.notify).toHaveBeenCalledTimes(1);
    expect((handleEvalRegistry().entries as Array<{ hits: number }>)[0].hits).toBe(2);

    system.currentTick = 1;
    __emitAfterEvent("itemUse", {});
    expect(harness.notify).toHaveBeenCalledTimes(2);
  });

  it("drops handlers from a superseded generation", async () => {
    const harness = makeHarness();
    await subscribe(harness, "k1");

    markWorldReady();
    __emitAfterEvent("itemUse", {});

    expect((handleEvalRegistry().entries as Array<{ hits: number }>)[0].hits).toBe(0);
  });

  it("runs playerLeave cleanup under the generation created by markWorldReady", async () => {
    expect(currentGeneration()).toBeGreaterThan(0);
    const harness = makeHarness();
    await subscribe(harness, "rice-key", "", "player:rice");
    await subscribe(harness, "alex-key", "", "player:alex");

    registerPlayerLeaveCleanup();
    await new Promise((resolve) => setTimeout(resolve, 0));
    __emitAfterEvent("playerLeave", { playerName: "rice" });

    const registry = handleEvalRegistry();
    expect(registry.size).toBe(1);
    expect((registry.entries as Array<{ key: string }>)[0].key).toBe("alex-key");
  });

  it("ignores playerLeave cleanup from a superseded generation", async () => {
    const harness = makeHarness();
    await subscribe(harness, "rice-key", "", "player:rice");

    registerPlayerLeaveCleanup();
    await new Promise((resolve) => setTimeout(resolve, 0));
    markWorldReady();
    __emitAfterEvent("playerLeave", { playerName: "rice" });

    expect(handleEvalRegistry().size).toBe(1);
  });
});
