import { beforeEach, describe, expect, it, vi } from "vitest";

import { __emitAfterEvent, __resetMinecraftServerMock, system } from "@minecraft/server";

import {
  markWorldReady,
  resetLifecycleForTests,
  currentGeneration,
} from "../../scripts/bridge/capabilities/eval/lifecycle";
import { resetProbeForTests } from "../../scripts/bridge/capabilities/eval/probe";
import {
  handleEvalRegistry,
  handleEvalSubscribe,
  handleEvalUnsubscribe,
  clearTemporarySubscriptions,
  registerPlayerLeaveCleanup,
  resetSubscriptionsForTests,
} from "../../scripts/bridge/capabilities/eval/subscriptions";
import { resetTimersForTests } from "../../scripts/bridge/capabilities/eval/timers";
import type { CapabilityContext } from "../../scripts/bridge/sdk";
import { bind, resetHostClientForTests } from "../../scripts/bridge/hostClient";
import { encode } from "../../../mcbe-ws-sdk/addon/scripts/bridge/v2/codec";

type Harness = { context: CapabilityContext; notify: ReturnType<typeof vi.fn> };

/** Encode a capability result exactly as the MCBEWS/2 response path does. */
function encodeResult(result: Record<string, unknown>): string {
  return encode({ v: "MCBEWS/2", kind: "response", id: "p.test.1", result });
}

function decodeResult(wire: string): Record<string, unknown> {
  return (JSON.parse(wire) as { result: Record<string, unknown> }).result;
}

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
    resetHostClientForTests();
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

  it("rejects new registrations without evicting the oldest at capacity", async () => {
    const harness = makeHarness();
    for (let index = 0; index < 33; index += 1) {
      const result = await subscribe(harness, `k${index}`);
      if (index === 32) expect(result).toMatchObject({ ok: false, reason: "SUBSCRIPTION_LIMIT" });
    }

    const registry = handleEvalRegistry();
    expect(registry.size).toBe(32);
    const keys = (registry.entries as Array<{ key: string }>).map((entry) => entry.key);
    expect(keys).toContain("k0");
    expect(keys).not.toContain("k32");
  });

  it("does not evict another owner with the same key", async () => {
    const harness = makeHarness();
    for (let index = 0; index < 32; index += 1) {
      await subscribe(harness, `k${index}`, "", "player:rice");
    }

    const result = await subscribe(harness, "k0", "", "player:alex");
    expect(result).toMatchObject({ ok: false, reason: "SUBSCRIPTION_LIMIT" });

    const entries = handleEvalRegistry().entries as Array<{ key: string; owner: string }>;
    expect(entries).toHaveLength(32);
    expect(entries.some((entry) => entry.key === "k0" && entry.owner === "player:alex")).toBe(false);
    expect(entries.some((entry) => entry.key === "k0" && entry.owner === "player:rice")).toBe(true);
  });

  it("refuses capacity overflow instead of evicting live subscriptions", async () => {
    const harness = makeHarness();
    await subscribe(harness, "k0", "", "player:rice", 2);
    await subscribe(harness, "k1", "", "player:rice", 2);
    const third = await subscribe(harness, "k2", "", "player:rice", 2);

    expect(third).toMatchObject({ ok: false, reason: "SUBSCRIPTION_LIMIT" });
    expect(handleEvalRegistry().size).toBe(2);
  });

  it("rejects new subscriptions at the clamped limit", async () => {
    const harness = makeHarness();
    await subscribe(harness, "k0", "", "player:rice", 0);
    const second = await subscribe(harness, "k1", "", "player:rice", 0);

    expect(second).toMatchObject({ ok: false, reason: "SUBSCRIPTION_LIMIT" });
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
    expect(overflow).toMatchObject({ ok: false, reason: "SUBSCRIPTION_LIMIT" });
    expect(handleEvalRegistry().size).toBe(32);
  });

  it("keeps dispatching after a handler throws", async () => {
    const harness = makeHarness();
    await subscribe(harness, "k1", 'throw new Error("boom");');

    expect(() => __emitAfterEvent("itemUse", { source: { name: "rice" } })).not.toThrow();
    expect(() => __emitAfterEvent("itemUse", { source: { name: "rice" } })).not.toThrow();
    expect((handleEvalRegistry().entries as Array<{ hits: number }>)[0].hits).toBe(2);
  });

  it("records trigger identity and callback failures independently from event hits", async () => {
    const harness = makeHarness();
    await subscribe(harness, "stats", 'throw new Error("bad callback");');
    __emitAfterEvent("itemUse", { player: { name: "rice" } });

    expect(handleEvalRegistry().entries).toMatchObject([
      {
        owner: "player:rice",
        hits: 1,
        successes: 0,
        failures: 1,
        last_error: "bad callback",
        last_trigger_player: "rice",
      },
    ]);
  });

  it("runs player-owned subscriptions only for that owner", async () => {
    const harness = makeHarness();
    await handleEvalSubscribe(
      {
        key: "personal",
        signal: "world.afterEvents.itemUse",
        code: 'if (__ev.source.name !== "rice") throw new Error("wrong owner ran");',
        owner: "player:rice",
        temporary: true,
        request_id: "round-owner-filter",
      },
      harness.context
    );

    __emitAfterEvent("itemUse", {});
    __emitAfterEvent("itemUse", { source: { name: "alex" } });
    __emitAfterEvent("itemUse", { source: { name: "rice" } });

    expect(handleEvalRegistry().entries).toMatchObject([
      {
        owner: "player:rice",
        owner_only: true,
        hits: 3,
        successes: 1,
        failures: 0,
        last_trigger_player: "rice",
      },
    ]);
  });

  it("does not player-filter world-scoped deployments", async () => {
    const harness = makeHarness();
    await handleEvalSubscribe(
      {
        key: "world-handler",
        signal: "world.afterEvents.itemUse",
        code: "return { ok: true };",
        owner: "world-deployment:daily",
      },
      harness.context
    );

    __emitAfterEvent("itemUse", { source: { name: "alex" } });

    expect(handleEvalRegistry().entries).toMatchObject([
      { owner: "world-deployment:daily", owner_only: false, hits: 1, successes: 1 },
    ]);
  });

  it("cleans up request-scoped temporary subscriptions without touching persistent entries", async () => {
    const harness = makeHarness();
    await subscribe(harness, "stable", "", "player:rice");
    const temporary = await handleEvalSubscribe(
      {
        key: "probe",
        signal: "world.afterEvents.itemUse",
        code: "",
        owner: "player:rice",
        temporary: true,
        request_id: "round-1",
        version: 3,
      },
      harness.context
    );
    expect(temporary).toMatchObject({ ok: true });
    expect(clearTemporarySubscriptions("player:rice", "round-1", 3)).toBe(1);
    expect(handleEvalRegistry().entries).toMatchObject([{ key: "stable" }]);
    await expect(
      handleEvalSubscribe(
        {
          key: "late",
          signal: "world.afterEvents.itemUse",
          code: "",
          owner: "player:rice",
          temporary: true,
          request_id: "round-1",
          version: 3,
        },
        harness.context
      )
    ).resolves.toMatchObject({ ok: false, reason: "REQUEST_CLOSED" });
  });

  it("notifies bounded structured callback faults", async () => {
    const harness = makeHarness();
    bind(harness.context.client!);
    await handleEvalSubscribe({ key: "fault", owner_only: false, signal: "world.afterEvents.itemUse", owner: "player:rice",
      execution_id: "exec-fault", code: "if (__ev.id === 'go') throw Object.assign(new Error('boom'), {name: ''});" }, harness.context);
    __emitAfterEvent("itemUse", {id:"go"});
    expect(handleEvalRegistry().entries).toMatchObject([{ runtime: { state: "failed", event_failures: 1 } }]);
    await Promise.resolve();
    expect(harness.notify).toHaveBeenCalledWith("host.script.runtime_error", expect.objectContaining({
      phase: "event", signal: "world.afterEvents.itemUse", error: expect.objectContaining({ name: "Error" }),
    }));
  });

  it("sends at most one eval_event notification per key per tick", async () => {
    const harness = makeHarness();
    await subscribe(harness, "k1");

    system.currentTick = 0;
    __emitAfterEvent("itemUse", { source: { name: "rice" } });
    __emitAfterEvent("itemUse", { source: { name: "rice" } });
    expect(harness.notify).toHaveBeenCalledTimes(1);
    expect((handleEvalRegistry().entries as Array<{ hits: number }>)[0].hits).toBe(2);

    system.currentTick = 1;
    __emitAfterEvent("itemUse", { source: { name: "rice" } });
    expect(harness.notify).toHaveBeenCalledTimes(2);
  });

  it("drops handlers from a superseded generation", async () => {
    const harness = makeHarness();
    await subscribe(harness, "k1");

    markWorldReady();
    __emitAfterEvent("itemUse", {});

    expect(handleEvalRegistry().entries).toEqual([]);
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

    expect(handleEvalRegistry().size).toBe(0);
  });

  it("encodes an empty registry through the real codec", () => {
    const wire = encodeResult(handleEvalRegistry());
    expect(() => decodeResult(wire)).not.toThrow();
    expect(decodeResult(wire)).toMatchObject({ ok: true, size: 0, entries: [] });
  });

  it("omits unrecorded optional fields instead of encoding undefined", async () => {
    const harness = makeHarness();
    await subscribe(harness, "fresh", "return { ok: true }; // SOURCE_MARKER");

    const wire = encodeResult(handleEvalRegistry());
    expect(wire).not.toContain("SOURCE_MARKER");
    const [row] = decodeResult(wire).entries as Array<Record<string, unknown>>;
    expect(row).toMatchObject({
      key: "fresh",
      signal: "world.afterEvents.itemUse",
      owner: "player:rice",
      owner_only: true,
      hits: 0,
      successes: 0,
      failures: 0,
      async_tasks: 0,
      version: 1,
    });
    for (const key of ["last_error", "last_trigger_tick", "last_trigger_player", "temporary_request_id", "code"]) {
      expect(row).not.toHaveProperty(key);
    }
  });

  it("keeps measured zeros, trigger identity and temporary ids encodable", async () => {
    const harness = makeHarness();
    await subscribe(harness, "ok", "return { ok: true }; // SOURCE_MARKER");
    await subscribe(harness, "bad", 'throw new Error("bad callback"); // SOURCE_MARKER');
    await handleEvalSubscribe(
      {
        key: "temp",
        signal: "world.afterEvents.itemUse",
        code: "",
        owner: "player:rice",
        temporary: true,
        request_id: "round-9",
      },
      harness.context
    );
    system.currentTick = 7;
    __emitAfterEvent("itemUse", { source: { name: "rice" } });

    const wire = encodeResult(handleEvalRegistry());
    expect(wire).not.toContain("SOURCE_MARKER");
    const entries = decodeResult(wire).entries as Array<Record<string, unknown>>;
    expect(entries.find((entry) => entry.key === "ok")).toMatchObject({
      hits: 1,
      successes: 1,
      failures: 0,
      last_trigger_tick: 7,
      last_trigger_player: "rice",
    });
    expect(entries.find((entry) => entry.key === "ok")).not.toHaveProperty("last_error");
    expect(entries.find((entry) => entry.key === "ok")).not.toHaveProperty("temporary_request_id");
    expect(entries.find((entry) => entry.key === "bad")).toMatchObject({
      hits: 1,
      successes: 0,
      failures: 1,
      last_error: "bad callback",
    });
    expect(entries.find((entry) => entry.key === "temp")).toMatchObject({
      temporary_request_id: "round-9",
    });
  });

  it("starts one native loop per target event instead of per bridge event", async () => {
    const runInterval = vi.spyOn(system, "runInterval");
    const harness = makeHarness();
    await subscribe(
      harness,
      "loop",
      ['if (__ev.id !== "game:start") return;', "system.runInterval(() => {}, 1);"].join("\n")
    );

    __emitAfterEvent("itemUse", { id: "game:start", source: { name: "rice" } });
    __emitAfterEvent("itemUse", { id: "bridge:noise", source: { name: "rice" } });
    __emitAfterEvent("itemUse", { id: "bridge:noise", source: { name: "rice" } });

    expect(runInterval).toHaveBeenCalledTimes(1);
  });

  it("reclaims native runs on unsubscribe and refuses late re-scheduling", async () => {
    const runInterval = vi.spyOn(system, "runInterval");
    const clearRun = vi.spyOn(system, "clearRun");
    const harness = makeHarness();
    await subscribe(
      harness,
      "loop",
      [
        'if (__ev.id !== "go") return;',
        "system.runInterval(() => { system.runInterval(() => {}, 1); }, 1);",
      ].join("\n")
    );

    __emitAfterEvent("itemUse", { id: "go", source: { name: "rice" } });
    expect(runInterval).toHaveBeenCalledTimes(1);
    const handle = runInterval.mock.results[0].value as number;
    const lateCallback = runInterval.mock.calls[0][0] as () => void;

    expect(handleEvalUnsubscribe({ key: "loop", owner: "player:rice" })).toMatchObject({ removed: true });
    expect(clearRun).toHaveBeenCalledWith(handle);

    lateCallback();
    expect(runInterval).toHaveBeenCalledTimes(1);
  });

  it("reclaims the replaced registration's native loop", async () => {
    const runInterval = vi.spyOn(system, "runInterval");
    const clearRun = vi.spyOn(system, "clearRun");
    const harness = makeHarness();
    const code = 'if (__ev.id !== "go") return; system.runInterval(() => {}, 1);';

    await subscribe(harness, "loop", code);
    __emitAfterEvent("itemUse", { id: "go", source: { name: "rice" } });
    const first = runInterval.mock.results[0].value as number;

    await subscribe(harness, "loop", code);
    expect(clearRun).toHaveBeenCalledWith(first);

    __emitAfterEvent("itemUse", { id: "go", source: { name: "rice" } });
    expect(runInterval).toHaveBeenCalledTimes(2);
    expect(handleEvalRegistry()).toMatchObject({ size: 1, entries: [{ key: "loop" }] });
  });

  it("reclaims runTimeout and runJob handles created by the handler", async () => {
    const runTimeout = vi.spyOn(system, "runTimeout");
    const runJob = vi.spyOn(system, "runJob");
    const clearRun = vi.spyOn(system, "clearRun");
    const clearJob = vi.spyOn(system, "clearJob");
    const harness = makeHarness();
    await subscribe(
      harness,
      "handles",
      [
        'if (__ev.id !== "go") return;',
        "system.runTimeout(() => {}, 5);",
        "system.runJob((function* () { yield; })());",
      ].join("\n")
    );

    __emitAfterEvent("itemUse", { id: "go", source: { name: "rice" } });
    const timeoutId = runTimeout.mock.results[0].value as number;
    const jobId = runJob.mock.results[0].value as number;

    handleEvalUnsubscribe({ key: "handles", owner: "player:rice" });
    expect(clearRun).toHaveBeenCalledWith(timeoutId);
    expect(clearJob).toHaveBeenCalledWith(jobId);
  });

  it("keeps other owners' native loops when one subscription is removed", async () => {
    const runInterval = vi.spyOn(system, "runInterval");
    const clearRun = vi.spyOn(system, "clearRun");
    const harness = makeHarness();
    const code = 'if (__ev.id !== "go") return; system.runInterval(() => {}, 1);';

    await subscribe(harness, "loop", code, "player:rice");
    await subscribe(harness, "loop", code, "player:alex");
    __emitAfterEvent("itemUse", { id: "go", source: { name: "rice" } });
    __emitAfterEvent("itemUse", { id: "go", source: { name: "alex" } });
    expect(runInterval).toHaveBeenCalledTimes(2);
    const [riceHandle, alexHandle] = runInterval.mock.results.map((result) => result.value as number);

    expect(handleEvalUnsubscribe({ key: "loop", owner: "player:rice" })).toMatchObject({ removed: true });
    expect(clearRun.mock.calls.map((call) => call[0])).toEqual([riceHandle]);
    expect(clearRun).not.toHaveBeenCalledWith(alexHandle);
    expect(handleEvalRegistry().entries).toMatchObject([{ owner: "player:alex" }]);
  });

  it("tracks system.run callbacks and suppresses a queued recursion after cancel", async () => {
    const queued: Array<() => void> = [];
    const run = vi.spyOn(system, "run").mockImplementation((callback: () => void) => {
      queued.push(callback);
      return 900 + queued.length;
    });
    const clearRun = vi.spyOn(system, "clearRun");
    const harness = makeHarness();
    await subscribe(
      harness,
      "run-loop",
      [
        'if (__ev.id !== "go") return;',
        'system.run(() => { throw new Error("must not run after cancel"); });',
      ].join("\n")
    );

    __emitAfterEvent("itemUse", { id: "go", source: { name: "rice" } });
    expect(run).toHaveBeenCalledTimes(1);
    const handle = run.mock.results[0].value as number;

    handleEvalUnsubscribe({ key: "run-loop", owner: "player:rice" });
    expect(clearRun).toHaveBeenCalledWith(handle);
    // The engine may fire an already-queued callback once after unsubscribing;
    // the view must swallow it instead of letting user code write the world.
    expect(() => queued[0]()).not.toThrow();
    expect(run).toHaveBeenCalledTimes(1);
  });

  it("delegates currentTick and afterEvents to the engine object", async () => {
    const harness = makeHarness();
    await subscribe(
      harness,
      "delegate",
      [
        'if (__ev.id !== "go") return;',
        "if (system.currentTick !== 11) throw new Error('currentTick lost');",
        "if (!system.afterEvents) throw new Error('afterEvents lost');",
      ].join("\n")
    );

    system.currentTick = 11;
    __emitAfterEvent("itemUse", { id: "go", source: { name: "rice" } });
    const [entry] = handleEvalRegistry().entries as Array<Record<string, unknown>>;
    expect(entry.successes).toBe(1);
    expect(entry.failures).toBe(0);
  });
});
