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

function subscribe(
  harness: Harness,
  key: string,
  code = "",
  owner = "player:rice",
  maxSubscriptions?: unknown
): Promise<Record<string, unknown>> {
  const payload: Record<string, unknown> = { key, signal: "world.afterEvents.itemUse", code, owner };
  if (maxSubscriptions !== undefined) payload.max_subscriptions = maxSubscriptions;
  return handleEvalSubscribe(payload, harness.context);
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
      owner: "player:rice",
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

  it("removes only the matching (owner, key) on unsubscribe", async () => {
    const harness = makeHarness();
    await subscribe(harness, "k1");

    expect(handleEvalUnsubscribe({ key: "k1", owner: "player:rice" })).toEqual({
      ok: true,
      key: "k1",
      owner: "player:rice",
      removed: true,
    });
    __emitAfterEvent("itemUse", {});
    expect(handleEvalRegistry().size).toBe(0);
    expect(handleEvalUnsubscribe({ key: "missing", owner: "player:rice" })).toEqual({
      ok: true,
      key: "missing",
      owner: "player:rice",
      removed: false,
    });
  });

  it("keeps the same key isolated per owner", async () => {
    const harness = makeHarness();
    await subscribe(harness, "shared", "", "player:rice");
    await subscribe(harness, "shared", "", "player:alex");

    expect(handleEvalRegistry().size).toBe(2);
    __emitAfterEvent("itemUse", {});
    const entries = handleEvalRegistry().entries as Array<{ key: string; owner: string; hits: number }>;
    expect(entries.find((entry) => entry.owner === "player:rice")?.hits).toBe(1);
    expect(entries.find((entry) => entry.owner === "player:alex")?.hits).toBe(1);

    expect(handleEvalUnsubscribe({ key: "shared", owner: "player:alex" })).toMatchObject({
      ok: true,
      removed: true,
    });
    __emitAfterEvent("itemUse", {});
    const remaining = handleEvalRegistry().entries as Array<{ key: string; owner: string; hits: number }>;
    expect(remaining).toHaveLength(1);
    expect(remaining[0]).toMatchObject({ key: "shared", owner: "player:rice", hits: 2 });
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

  it("evicts by insertion order across owners, not by raw key", async () => {
    const harness = makeHarness();
    for (let index = 0; index < 32; index += 1) {
      await subscribe(harness, `k${index}`, "", "player:rice");
    }

    const result = await subscribe(harness, "k0", "", "player:alex");
    expect(result).toMatchObject({ ok: true, key: "k0", owner: "player:alex", evicted: "k0" });

    const entries = handleEvalRegistry().entries as Array<{ key: string; owner: string }>;
    expect(entries).toHaveLength(32);
    expect(entries.some((entry) => entry.key === "k0" && entry.owner === "player:alex")).toBe(true);
    expect(entries.some((entry) => entry.key === "k0" && entry.owner === "player:rice")).toBe(false);
  });

  it("honors the max_subscriptions payload limit", async () => {
    const harness = makeHarness();
    await subscribe(harness, "k0", "", "player:rice", 2);
    await subscribe(harness, "k1", "", "player:rice", 2);
    const third = await subscribe(harness, "k2", "", "player:rice", 2);

    expect(third).toMatchObject({ ok: true, evicted: "k0" });
    expect(handleEvalRegistry().size).toBe(2);
  });

  it("clamps a numeric max_subscriptions into 1..256", async () => {
    const harness = makeHarness();
    await subscribe(harness, "k0", "", "player:rice", 0);
    const second = await subscribe(harness, "k1", "", "player:rice", 0);

    expect(second).toMatchObject({ ok: true, evicted: "k0" });
    expect(handleEvalRegistry().size).toBe(1);
  });

  it("falls back to 32 when max_subscriptions is invalid", async () => {
    const harness = makeHarness();
    await subscribe(harness, "k0", "", "player:rice", "nope");
    await subscribe(harness, "k1", "", "player:rice", "nope");
    await subscribe(harness, "k2", "", "player:rice");
    expect(handleEvalRegistry().size).toBe(3);

    for (let index = 3; index < 32; index += 1) {
      await subscribe(harness, `k${index}`, "", "player:rice", "nope");
    }
    const overflow = await subscribe(harness, "k32", "", "player:rice", "nope");
    expect(overflow).toMatchObject({ ok: true, evicted: "k0" });
    expect(handleEvalRegistry().size).toBe(32);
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
    await subscribe(harness, "shared", "", "player:rice");
    await subscribe(harness, "shared", "", "player:alex");

    registerPlayerLeaveCleanup();
    await new Promise((resolve) => setTimeout(resolve, 0));
    __emitAfterEvent("playerLeave", { playerName: "rice" });

    const registry = handleEvalRegistry();
    expect(registry.size).toBe(1);
    expect((registry.entries as Array<{ owner: string }>)[0].owner).toBe("player:alex");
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
