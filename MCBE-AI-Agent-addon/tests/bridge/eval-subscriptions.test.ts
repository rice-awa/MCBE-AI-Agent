import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  __emitAfterEvent,
  __emitBeforeEvent,
  __emitScriptEvent,
  __flushRuns,
  __listenerCount,
  __resetMinecraftServerMock,
  system,
  world,
} from "@minecraft/server";

import {
  markWorldReady,
  resetLifecycleForTests,
  currentGeneration,
} from "../../scripts/bridge/capabilities/eval/lifecycle";
import { resetProbeForTests } from "../../scripts/bridge/capabilities/eval/probe";
import { registryResult } from "../../scripts/bridge/capabilities/eval";
import {
  handleEvalRegistry,
  handleEvalSubscribe,
  handleEvalUnsubscribe,
  clearTemporarySubscriptions,
  registerPlayerLeaveCleanup,
  resetSubscriptionsForTests,
} from "../../scripts/bridge/capabilities/eval/subscriptions";
import { resetTimersForTests } from "../../scripts/bridge/capabilities/eval/timers";
import { pendingReleasesForTests } from "../../scripts/bridge/capabilities/eval/release";
import { handleEvalExecute, resetExecuteStateForTests, cleanupTurn } from "../../scripts/bridge/capabilities/eval/execute";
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
    resetExecuteStateForTests();
    resetHostClientForTests();
    __resetMinecraftServerMock();
    markWorldReady();
  });

  it("checks counted loops before registering handlers", async () => {
    const harness = makeHarness();
    await expect(subscribe(harness, "scan", "for(let i=0;i<256;i++){}" )).resolves.toMatchObject({ok:true});
    await expect(subscribe(harness, "over", "for(let i=0;i<257;i++){}" )).resolves.toMatchObject({reason:"GUARD_REJECTED"});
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

  it("accepts world.beforeEvents signals and rejects unsupported paths", async () => {
    const harness = makeHarness();
    await expect(
      handleEvalSubscribe({ key: "k", signal: "world.beforeEvents.playerBreakBlock", code: "" }, harness.context)
    ).resolves.toMatchObject({ ok: true, signal: "world.beforeEvents.playerBreakBlock", active: true });
    expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(1);

    await expect(
      handleEvalSubscribe({ key: "system-before", signal: "system.beforeEvents.startup", code: "" }, harness.context)
    ).resolves.toMatchObject({
      ok: false,
      reason: "BEFORE_EVENTS_UNSUPPORTED",
      error: { message: expect.stringContaining("world.beforeEvents") },
    });
    for (const signal of [
      "world.afterEvents.nope",
      "world.beforeEvents.nope",
      "somewhere.afterEvents.x",
      "world.events.itemUse",
      "world.beforeEvents",
      "world.beforeEvents.item-use",
    ]) {
      await expect(
        handleEvalSubscribe({ key: "bad", signal, code: "" }, harness.context)
      ).resolves.toMatchObject({
        ok: false,
        reason: "UNKNOWN_SIGNAL",
        error: { message: expect.stringContaining("world.beforeEvents") },
      });
    }
    expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(1);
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
    __emitAfterEvent("itemUse", { source: { name: "rice" } });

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

  it.each(["scriptEventReceive", "entityHitEntity", "entityHurt"])("filters by the actor of %s", async name => {
    const signal = name === "scriptEventReceive" ? "system.afterEvents." + name : "world.afterEvents." + name;
    const mine = { name: "rice", typeId: "minecraft:player" };
    const emit = (actor?: unknown) => {
      if (name === "scriptEventReceive") __emitScriptEvent({ id: "test:a", message: "", sourceEntity: actor });
      else if (name === "entityHitEntity") __emitAfterEvent(name, { damagingEntity: actor, hitEntity: mine });
      else __emitAfterEvent(name, { damageSource: { damagingEntity: actor }, hurtEntity: mine });
    };
    await handleEvalSubscribe({ key:"actor", owner:"player:rice", signal,
      code: 'if (world.getDynamicProperty("ran")) throw new Error("again"); world.setDynamicProperty("ran", "yes");'
    }, makeHarness().context);
    emit();
    emit({name:"rice"});
    emit({...mine, typeId:"minecraft:zombie"});
    expect(world.getDynamicProperty("ran")).toBeUndefined();
    emit(mine);
    emit(mine);
    emit({...mine, name:"alex"});
    expect(world.getDynamicProperty("ran")).toBe("yes");
    const result = registryResult({player:"rice"});
    expect(result.entries).toMatchObject([{ hits:6, filtered:4, successes:1, failures:1 }]);
    expect(encodeResult(result)).not.toContain("alex");
  });

  it.each(["entityItemPickup", "entityItemDrop"])("dispatches personal %s only for the acting player", async (name) => {
    const signal = "world.afterEvents." + name;
    await expect(handleEvalSubscribe({
      key: "personal", owner: "player:rice", signal,
      code: 'world.setDynamicProperty("runs", (world.getDynamicProperty("runs") ?? "") + "x");',
    }, makeHarness().context)).resolves.toMatchObject({ ok: true });

    const mine = { typeId: "minecraft:player", name: "rice" };
    __emitAfterEvent(name, { entity: { ...mine, name: "alex" }, items: [] });
    __emitAfterEvent(name, { entity: { ...mine, typeId: "minecraft:zombie" }, items: [] });
    __emitAfterEvent(name, { items: [], source: mine });
    expect(world.getDynamicProperty("runs")).toBeUndefined();
    __emitAfterEvent(name, { entity: mine, items: [] });
    const result = registryResult({ player: "rice" });
    expect(result.entries).toMatchObject([{ hits: 4, filtered: 3, successes: 1, failures: 0 }]);
    expect(encodeResult(result)).not.toContain("alex");
    expect(world.getDynamicProperty("runs")).toBe("x");

    const invalid = { typeId: "minecraft:player", get name() { throw new Error("invalid entity"); } };
    __emitAfterEvent(name, { entity: invalid, items: [] });
    expect(handleEvalRegistry().entries).toMatchObject([{ hits: 5, filtered: 4, successes: 1, failures: 0 }]);
    expect(world.getDynamicProperty("runs")).toBe("x");
  });

  it("removes a long key outside the registry budget for its owner only", async () => {
    const harness = makeHarness();
    expect(registryResult({player:"rice"})).toMatchObject({size:0, schedule_size:0, entries:[], schedules:[]});
    await expect(handleEvalExecute({
      player: "rice", request_id: "schedule", deployment_id: "game",
      code: Array.from({length: 8}, (_, i) => `ctx.every("loop${i}", 4000, () => {});`).join("\n"),
    }, harness.context)).resolves.toMatchObject({ok:true});
    const prefix = "界".repeat(124);
    const key = prefix + "159";
    for (let i = 0; i < 160; i++) {
      await handleEvalSubscribe({ key: prefix + i, signal:"world.afterEvents.itemUse", code:"", owner:"player:rice",
        max_subscriptions:256, execution_id:"run-" + i }, harness.context);
    }
    await subscribe(harness, key, "", "player:alex", 256);
    const list = registryResult({player:"rice"});
    expect(list).toMatchObject({owner:"player:rice", size:160, schedule_size:8, truncated:true});
    expect(list.schedules.length).toBeLessThan(8);
    expect(registryResult({})).toMatchObject({size:0, entries:[]});
    expect(encodeResult(list)).not.toContain(key);
    expect(Buffer.byteLength(encodeResult(list))).toBeLessThan(64 * 1024);
    const params = { owner:"player:rice", key };
    expect(handleEvalUnsubscribe(params)).toMatchObject({removed:true, stopped_execution_id:"run-159"});
    expect(handleEvalUnsubscribe(params)).toMatchObject({removed:false});
    expect(handleEvalRegistry("alex").entries).toMatchObject([{key}]);
    resetTimersForTests();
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

  it.each(["itemUse", "entityItemPickup", "entityItemDrop"])("does not player-filter world-scoped %s", async (name) => {
    const harness = makeHarness();
    await handleEvalSubscribe(
      {
        key: "world-handler",
        signal: "world.afterEvents." + name,
        code: "return { ok: true };",
        owner: "world-deployment:daily",
        player: "rice",
      },
      harness.context
    );

    const alex = { typeId: "minecraft:player", name: "alex" };
    __emitAfterEvent(name, name === "itemUse" ? { source: alex } : { entity: alex, items: [] });

    expect(handleEvalRegistry().entries).toMatchObject([
      { owner: "world-deployment:daily", owner_only: false, hits: 1, filtered: 0, successes: 1 },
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

  describe("beforeEvents", () => {
    function subscribeBefore(
      harness: Harness,
      key: string,
      code: string,
      owner = "player:rice",
      extra: Record<string, unknown> = {}
    ) {
      return handleEvalSubscribe(
        {
          key,
          signal: "world.beforeEvents.playerBreakBlock",
          code,
          owner,
          ...extra,
        },
        harness.context
      );
    }

    it("passes the raw event to the handler so cancel happens before returning", async () => {
      const harness = makeHarness();
      await expect(
        subscribeBefore(
          harness,
          "guard",
          'if (__ev.player.name === "rice" && __ev.block.typeId === "minecraft:diamond_block") __ev.cancel = true;',
          "player:rice",
          { owner_only: false }
        )
      ).resolves.toMatchObject({ ok: true });

      const event = {
        player: { name: "rice" },
        block: { typeId: "minecraft:diamond_block" },
        cancel: false,
      };
      __emitBeforeEvent("playerBreakBlock", event);
      expect(event.cancel).toBe(true);
      expect(handleEvalRegistry().entries).toMatchObject([{ hits: 1, successes: 1, failures: 0 }]);
    });

    it.each([
      { typeId: "minecraft:player", name: "rice", cancel: true },
      { typeId: "minecraft:player", name: "alex", cancel: false },
      { typeId: "minecraft:zombie", name: "rice", cancel: false },
    ])("filters personal pickups by the picking entity ($typeId, $name)", async ({ typeId, name, cancel }) => {
      await expect(subscribeBefore(makeHarness(), "pickup", "__ev.cancel = true;", "player:rice", {
        signal: "world.beforeEvents.entityItemPickup",
      })).resolves.toMatchObject({ ok: true });
      const event = { entity: { typeId, name }, item: { typeId: "minecraft:item" }, cancel: false };
      __emitBeforeEvent("entityItemPickup", event);
      expect(event.cancel).toBe(cancel);
      expect(handleEvalRegistry().entries).toMatchObject([
        { hits: 1, filtered: cancel ? 0 : 1, successes: cancel ? 1 : 0, failures: 0 },
      ]);
    });

    it("delivers personal before subscriptions only for the matching player", async () => {
      const harness = makeHarness();
      await subscribeBefore(harness, "mine", "return { ok: true };", "player:rice");

      __emitBeforeEvent("playerBreakBlock", { player: { name: "alex" } });
      __emitBeforeEvent("playerBreakBlock", {});
      __emitBeforeEvent("playerBreakBlock", { entity: { typeId: "minecraft:player", name: "rice" } });
      expect(handleEvalRegistry().entries).toMatchObject([{ hits: 3, filtered: 3, successes: 0, failures: 0 }]);

      __emitBeforeEvent("playerBreakBlock", { player: { name: "rice" } });
      expect(handleEvalRegistry().entries).toMatchObject([{ hits: 4, filtered: 3, successes: 1, failures: 0 }]);
    });

    it("does not filter world deployments by publisher", async () => {
      const harness = makeHarness();
      await handleEvalSubscribe(
        {
          key: "world-guard",
          signal: "world.beforeEvents.playerBreakBlock",
          code: 'if (__ev.player && __ev.player.name === "alex") __ev.cancel = true;',
          owner: "world-deployment:world-guard",
          player: "rice",
        },
        harness.context
      );

      const event = { player: { name: "alex" }, cancel: false };
      __emitBeforeEvent("playerBreakBlock", event);
      expect(event.cancel).toBe(true);
      expect(handleEvalRegistry().entries).toMatchObject([
        { owner: "world-deployment:world-guard", owner_only: false, hits: 1, successes: 1 },
      ]);
    });

    it("defers hit notifications and health reports out of restricted execution", async () => {
      const harness = makeHarness();
      bind(harness.context.client!);
      await subscribeBefore(
        harness,
        "notify",
        'throw new Error("restricted boom");',
        "player:rice",
        { execution_id: "exec-before", owner_only: false }
      );

      __emitBeforeEvent("playerBreakBlock", { player: { name: "rice" } });
      expect(harness.notify).not.toHaveBeenCalled();

      __flushRuns();
      await Promise.resolve();
      await Promise.resolve();
      expect(harness.notify).toHaveBeenCalledWith("eval_event", expect.objectContaining({ key: "notify" }));
      expect(harness.notify).toHaveBeenCalledWith(
        "host.script.runtime_error",
        expect.objectContaining({
          phase: "event",
          signal: "world.beforeEvents.playerBreakBlock",
          error: expect.objectContaining({ message: "restricted boom" }),
        })
      );
    });

    it("allows deferred world writes while direct writes fail in restricted execution", async () => {
      const harness = makeHarness();
      await subscribeBefore(
        harness,
        "deferred",
        [
          'if (__ev.player.name !== "rice") return;',
          'system.run(() => { world.setDynamicProperty("before:key", __ev.player.name); });',
        ].join("\n"),
        "player:rice",
        { owner_only: false }
      );
      await subscribeBefore(
        harness,
        "direct",
        'world.setDynamicProperty("before:direct", "bad");',
        "player:rice",
        { owner_only: false }
      );

      __emitBeforeEvent("playerBreakBlock", { player: { name: "rice" } });
      expect(world.getDynamicProperty("before:key")).toBeUndefined();
      const entries = handleEvalRegistry().entries as Array<Record<string, unknown>>;
      expect(entries.find((entry) => entry.key === "deferred")).toMatchObject({ successes: 1, failures: 0 });
      expect(entries.find((entry) => entry.key === "direct")).toMatchObject({ failures: 1 });

      __flushRuns();
      expect(world.getDynamicProperty("before:key")).toBe("rice");
      expect(world.getDynamicProperty("before:direct")).toBeUndefined();
    });

    it("keeps failure and success statistics for sync, rejected and business failures", async () => {
      const harness = makeHarness();
      await subscribeBefore(
        harness,
        "stats",
        [
          'if (__ev.kind === "sync") throw new Error("sync boom");',
          'if (__ev.kind === "reject") return Promise.reject(new Error("async boom"));',
          'if (__ev.kind === "business") return { ok: false, reason: "denied" };',
          "return { ok: true };",
        ].join("\n"),
        "player:rice",
        { owner_only: false }
      );

      __emitBeforeEvent("playerBreakBlock", { kind: "sync" });
      __emitBeforeEvent("playerBreakBlock", { kind: "reject" });
      __emitBeforeEvent("playerBreakBlock", { kind: "business" });
      await Promise.resolve();
      await Promise.resolve();
      expect(handleEvalRegistry().entries).toMatchObject([
        { hits: 3, successes: 0, failures: 3, last_error: "async boom" },
      ]);
      __emitBeforeEvent("playerBreakBlock", { kind: "ok" });
      expect(handleEvalRegistry().entries).toMatchObject([{ hits: 4, successes: 1, failures: 3 }]);
    });

    it("defers a native listener unbind from a before callback to a writable phase", async () => {
      const harness = makeHarness();
      const executed = await handleEvalExecute(
        {
          player: "alex",
          request_id: "native-unbind",
          code: [
            "const { world: w } = __mc;",
            "const listener = (event) => {",
            '  if (event.player && event.player.name === "rice") w.beforeEvents.playerBreakBlock.unsubscribe(listener);',
            "};",
            "w.beforeEvents.playerBreakBlock.subscribe(listener);",
          ].join("\n"),
        },
        harness.context
      );
      expect(executed).toMatchObject({ ok: true });

      expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(1);
      __emitBeforeEvent("playerBreakBlock", { player: { name: "rice" } });
      // Calling the script's unbind in restricted execution fails; the bridge
      // must not leave the engine listener attached after cleanup completes.
      expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(1);
      __flushRuns();
      expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(0);
      expect(pendingReleasesForTests()).toBe(0);
      __emitBeforeEvent("playerBreakBlock", { player: { name: "rice" } });
      cleanupTurn("player:alex", "native-unbind");
    });

    it("retries a root subscription unbind triggered from its own before callback", async () => {
      const harness = makeHarness();
      await subscribeBefore(harness, "root-unbind", "", "player:rice");
      const hub = world.beforeEvents.playerBreakBlock as unknown as {
        subscribe: (callback: (event: unknown) => void) => { unsubscribe: () => void };
      };
      const originalSubscribe = hub.subscribe.bind(hub);
      // An unbind that fails on its first attempt must be retried on a
      // writable schedule without depending on the cancelled owner.
      let attempts = 0;
      vi.spyOn(hub, "subscribe").mockImplementation((callback) => {
        const token = originalSubscribe(callback);
        return {
          unsubscribe: () => {
            attempts += 1;
            if (attempts === 1) throw new Error("restricted root unbind");
            token.unsubscribe();
          },
        };
      });
      await subscribeBefore(harness, "root-retry", "", "player:rice");
      expect(handleEvalUnsubscribe({ key: "root-retry", owner: "player:rice" })).toMatchObject({ removed: true });
      expect(handleEvalRegistry().size).toBe(1);
      expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(2);
      __flushRuns();
      expect(attempts).toBe(2);
      expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(1);
      expect(pendingReleasesForTests()).toBe(0);
    });

    it("retries a failing engine unbind without the cancelled owner or user quota", async () => {
      const harness = makeHarness();
      await subscribeBefore(harness, "stuck", "", "player:rice");
      const hub = world.beforeEvents.playerBreakBlock as unknown as {
        subscribe: (callback: (event: unknown) => void) => { unsubscribe: () => void };
      };
      const originalSubscribe = hub.subscribe.bind(hub);
      let attempts = 0;
      vi.spyOn(hub, "subscribe").mockImplementation((callback) => {
        const token = originalSubscribe(callback);
        return {
          unsubscribe: () => {
            attempts += 1;
            if (attempts === 1) throw new Error("restricted unbind");
            token.unsubscribe();
          },
        };
      });

      await subscribeBefore(harness, "retry", "", "player:rice");
      expect(handleEvalUnsubscribe({ key: "retry", owner: "player:rice" })).toMatchObject({ removed: true });
      expect(attempts).toBe(1);
      expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(2);
      __flushRuns();
      expect(attempts).toBe(2);
      expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(1);
      expect(pendingReleasesForTests()).toBe(0);
    });

    it("reports a bounded cleanup failure without leaking player text or code", async () => {
      const harness = makeHarness();
      bind(harness.context.client!);
      await subscribeBefore(
        harness,
        "fails",
        'if (__ev.player.name === "rice") return { ok: true }; // SOURCE_MARKER',
        "player:rice",
        { execution_id: "exec-cleanup", owner_only: false }
      );
      const hub = world.beforeEvents.playerBreakBlock as unknown as {
        subscribe: (callback: (event: unknown) => void) => { unsubscribe: () => void };
      };
      const originalSubscribe = hub.subscribe.bind(hub);
      vi.spyOn(hub, "subscribe").mockImplementation((callback) => {
        originalSubscribe(callback);
        return {
          unsubscribe: () => {
            throw new Error("unbind permanently failed");
          },
        };
      });
      // Re-register with the spy in place.
      await subscribeBefore(harness, "fails", "", "player:rice", { execution_id: "exec-cleanup", owner_only: false });
      expect(handleEvalUnsubscribe({ key: "fails", owner: "player:rice" })).toMatchObject({ removed: true });
      for (let index = 0; index < 12; index += 1) __flushRuns();
      await Promise.resolve();
      await Promise.resolve();
      expect(pendingReleasesForTests()).toBe(0);
      expect(harness.notify).toHaveBeenCalledWith(
        "host.script.runtime_error",
        expect.objectContaining({
          phase: "event",
          stage: "cleanup",
          attempts: 8,
          error: expect.objectContaining({ message: expect.stringContaining("unbind permanently failed") }),
        })
      );
      expect(JSON.stringify(harness.notify.mock.calls)).not.toContain("SOURCE_MARKER");
    });

    it("removes only the old instance when replacing a subscription", async () => {
      const harness = makeHarness();
      await subscribeBefore(harness, "race", "", "player:rice");
      const hub = world.beforeEvents.playerBreakBlock as unknown as {
        subscribe: (callback: (event: unknown) => void) => { unsubscribe: () => void };
      };
      const originalSubscribe = hub.subscribe.bind(hub);
      let oldUnbindCalls = 0;
      vi.spyOn(hub, "subscribe").mockImplementation((callback) => {
        const token = originalSubscribe(callback);
        return {
          unsubscribe: () => {
            oldUnbindCalls += 1;
            token.unsubscribe();
          },
        };
      });
      await subscribeBefore(harness, "race", "", "player:rice");
      await subscribeBefore(harness, "race", "", "player:rice");
      expect(oldUnbindCalls).toBe(1);
      expect(handleEvalRegistry().size).toBe(1);
      expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(1);
      __emitBeforeEvent("playerBreakBlock", { player: { name: "rice" } });
      expect(handleEvalRegistry().entries).toMatchObject([{ key: "race", hits: 1, successes: 1 }]);
    });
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
