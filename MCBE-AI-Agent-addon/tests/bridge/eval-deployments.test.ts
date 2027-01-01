import { activeBody, activeParts, paddedRows, seedSnapshot } from "./deployment-store";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  __emitAfterEvent,
  __emitBeforeEvent,
  __flushRuns,
  __listenerCount,
  __resetMinecraftServerMock,
  system,
  world,
} from "@minecraft/server";
import {
  deployWorldScript,
  listWorldDeployments,
  removeWorldDeployment,
  resetDeploymentStateForTests,
  restoreWorldDeployments,
  setWorldDeploymentEnabled,
  WORLD_DEPLOYMENTS_MAX_BYTES,
  WORLD_DEPLOYMENTS_PROPERTY,
} from "../../scripts/bridge/capabilities/eval/deployments";
import { registerEvalCapabilities } from "../../scripts/bridge/capabilities/eval";
import { markWorldReady, resetLifecycleForTests } from "../../scripts/bridge/capabilities/eval/lifecycle";
import { resetProbeForTests } from "../../scripts/bridge/capabilities/eval/probe";
import { handleEvalRegistry, resetSubscriptionsForTests } from "../../scripts/bridge/capabilities/eval/subscriptions";
import { encode } from "../../../mcbe-ws-sdk/addon/scripts/bridge/v2/codec";

const values = new Map<string, unknown>();
const worldRecord = world as unknown as Record<string, unknown>;

/** Encode a capability result exactly as the MCBEWS/2 response path does. */
function encodeResult(result: Record<string, unknown>): string {
  return encode({ v: "MCBEWS/2", kind: "response", id: "p.test.1", result });
}

function decodeResult(wire: string): Record<string, unknown> {
  return (JSON.parse(wire) as { result: Record<string, unknown> }).result;
}

describe("world-level eval deployments", () => {
  beforeEach(() => {
    values.clear();
    worldRecord.getDynamicProperty = (key: string) => values.get(key);
    worldRecord.setDynamicProperty = (key: string, value: unknown) => {
      if (value === undefined) values.delete(key);
      else values.set(key, value);
    };
    resetLifecycleForTests();
    markWorldReady();
    resetProbeForTests();
    resetSubscriptionsForTests();
    resetDeploymentStateForTests();
    __resetMinecraftServerMock();
  });

  afterEach(() => {
    delete worldRecord.getDynamicProperty;
    delete worldRecord.setDynamicProperty;
    delete worldRecord.getDynamicPropertyTotalByteCount;
  });

  it("persists a deployment before activating it and restores idempotently", async () => {
    await expect(
      deployWorldScript({ deployment_id: "daily", signal: "world.afterEvents.itemUse", code: "" })
    ).resolves.toMatchObject({ ok: true, version: 1, status: "ready" });
    expect(typeof values.get(WORLD_DEPLOYMENTS_PROPERTY)).toBe("string");
    expect(handleEvalRegistry().size).toBe(1);

    resetSubscriptionsForTests();
    await restoreWorldDeployments();
    await restoreWorldDeployments();
    expect(handleEvalRegistry().size).toBe(1);
  });

  it("keeps the previous deployment when the serialized budget is exceeded", async () => {
    await deployWorldScript({ deployment_id: "keep", signal: "world.afterEvents.itemUse", code: "" });
    const oldValue = values.get(WORLD_DEPLOYMENTS_PROPERTY);
    const oversized = "x".repeat(WORLD_DEPLOYMENTS_MAX_BYTES);
    const result = await deployWorldScript({
      deployment_id: "keep",
      signal: "world.afterEvents.itemUse",
      code: oversized,
    });
    expect(result).toMatchObject({ ok: false, reason: "STORAGE_BUDGET_EXCEEDED",
      deployment_storage_bytes: Buffer.byteLength(activeBody(values)), storage_limit_bytes: 262_144,
      storage_required_bytes: expect.any(Number), storage_shortfall_bytes: expect.any(Number) });
    expect(encodeResult(result)).not.toContain("xxxxxxxx");
    expect(values.get(WORLD_DEPLOYMENTS_PROPERTY)).toBe(oldValue);
  });

  it("disables and removes only the explicitly addressed persistent deployment", async () => {
    await deployWorldScript({ deployment_id: "one", signal: "world.afterEvents.itemUse", code: "" });
    await deployWorldScript({ deployment_id: "two", signal: "world.afterEvents.itemUse", code: "" });
    await setWorldDeploymentEnabled("one", false);
    expect(handleEvalRegistry().size).toBe(1);
    await expect(listWorldDeployments()).resolves.toMatchObject({ ok: true });
    await removeWorldDeployment("two");
    expect((await listWorldDeployments()).deployments).toHaveLength(1);
  });

  it("keeps world deployments independent from player-owner filtering after re-enable", async () => {
    await deployWorldScript({ deployment_id: "world-script", signal: "world.afterEvents.itemUse", code: "" });
    await setWorldDeploymentEnabled("world-script", false);
    await setWorldDeploymentEnabled("world-script", true);

    expect(handleEvalRegistry().entries).toMatchObject([
      { owner: "world-deployment:world-script", owner_only: false },
    ]);
  });

  it("reports corrupt records without overwriting them", async () => {
    const corrupt = "not-json";
    values.set(WORLD_DEPLOYMENTS_PROPERTY, corrupt);
    await expect(listWorldDeployments()).resolves.toMatchObject({ ok: false, reason: "STORAGE_INVALID" });
    await restoreWorldDeployments();
    expect(values.get(WORLD_DEPLOYMENTS_PROPERTY)).toBe(corrupt);
  });

  it("persists a failed restore state and does not retry again in the same generation", async () => {
    resetSubscriptionsForTests();
    const before = JSON.stringify({
      schema: 1,
      deployments: [
        {
          deployment_id: "bad",
          schema: 1,
          version: 1,
          signal: "world.afterEvents.missing",
          code: "",
          enabled: true,
          status: "ready",
          updated_at: 1,
        },
      ],
    });
    values.set(WORLD_DEPLOYMENTS_PROPERTY, before);
    await restoreWorldDeployments();
    const afterFailure = JSON.parse(activeBody(values)) as {
      deployments: Array<{ status: string }>;
    };
    expect(afterFailure.deployments[0].status).toBe("failed");
    const failedRecord = String(values.get(WORLD_DEPLOYMENTS_PROPERTY));
    await restoreWorldDeployments();
    expect(String(values.get(WORLD_DEPLOYMENTS_PROPERTY))).toBe(failedRecord);
    expect(failedRecord).not.toBe(before);
  });

  it("reports the entire deployment budget as available before the first write", async () => {
    const result = await listWorldDeployments();
    expect(result).not.toHaveProperty("storage_bytes");
    expect(decodeResult(encodeResult(result))).toMatchObject({
      ok: true, schema: 2, deployments: [], deployment_storage_bytes: 0,
      storage_limit_bytes: WORLD_DEPLOYMENTS_MAX_BYTES,
      storage_remaining_bytes: WORLD_DEPLOYMENTS_MAX_BYTES,
    });
  });

  it("projects public fields through the real codec and never exposes stored code", async () => {
    worldRecord.getDynamicPropertyTotalByteCount = () => 321;
    await deployWorldScript({
      deployment_id: "daily",
      signal: "world.afterEvents.itemUse",
      code: 'const SOURCE_MARKER = "not-on-the-wire";',
    });

    const result = await listWorldDeployments();
    const raw = activeBody(values);
    const wire = encodeResult(result);
    expect(wire).not.toContain("SOURCE_MARKER");
    expect(wire).not.toContain('"code"');
    expect(decodeResult(wire)).toMatchObject({
      ok: true,
      storage_bytes: 321,
      deployment_storage_bytes: Buffer.byteLength(raw),
      storage_remaining_bytes: WORLD_DEPLOYMENTS_MAX_BYTES - Buffer.byteLength(raw),
      deployments: [
        {
          deployment_id: "daily",
          schema: 1,
          storage_bytes: Buffer.byteLength(JSON.stringify(JSON.parse(raw).deployments[0])),
          version: 1,
          signal: "world.afterEvents.itemUse",
          enabled: true,
          status: "ready",
          runtime_status: "ready",
        },
      ],
    });
    const [row] = decodeResult(wire).deployments as Array<Record<string, unknown>>;
    expect(row).not.toHaveProperty("code");
    expect(row).not.toHaveProperty("error");
    expect(typeof row.updated_at).toBe("number");
  });

  it("shuffles 25 entries on a managed event tick and stops on disable", async () => {
    vi.useFakeTimers();
    try {
      const steps: number[] = [];
      const code = `const tiles = Array.from({length:25}, (_, i) => i);
        ctx.every("dance", 2, () => {
          for(let i=24;i>0;i--){
            const j=Math.floor(Math.random()*(i+1)), a=tiles[i];
            tiles[i]=tiles[j]; tiles[j]=a;
            __ev.steps.push(i);
          }
        });`;
      const input = { deployment_id: "shuffle", signal: "world.afterEvents.itemUse", code };
      expect(await deployWorldScript(input)).toMatchObject({ ok: true });
      __emitAfterEvent("itemUse", { steps });
      vi.advanceTimersByTime(1);
      expect(steps).toEqual([]);
      vi.advanceTimersByTime(1);
      expect(steps).toEqual(Array.from({ length: 24 }, (_, i) => 24 - i));
      expect(await setWorldDeploymentEnabled("shuffle", false)).toMatchObject({ ok: true });
      vi.advanceTimersByTime(4);
      expect(steps).toHaveLength(24);
    } finally {
      vi.useRealTimers();
    }
  });

  it("reports live version stats without names, exceptions or stale counters", async () => {
    const input = { deployment_id: "diamond", signal: "world.afterEvents.itemUse", code: 'if (__ev.bad) throw Error("SECRET");' };
    const read = async () => (decodeResult(encodeResult(await listWorldDeployments())).deployments as Record<string, unknown>[])[0];
    await deployWorldScript(input);
    expect(await read()).toMatchObject({ hits: 0, successes: 0, failures: 0, async_tasks: 0 });
    expect(await read()).not.toHaveProperty("last_trigger_tick");
    __emitAfterEvent("itemUse", {});
    __emitAfterEvent("itemUse", { bad: true, source: { name: "PrivateName" } });
    const old = await read();
    expect(old).toMatchObject({ hits: 2, successes: 1, failures: 1, last_trigger_tick: system.currentTick, last_error: "HANDLER_THROW" });
    expect(JSON.stringify(old)).not.toMatch(/SECRET|PrivateName|owner/);
    expect(await deployWorldScript({ ...input, code: "const =" })).toMatchObject({ ok: false });
    expect(await read()).toEqual(old);
    await deployWorldScript({ ...input, code: "return {ok:false};" });
    expect(await read()).toMatchObject({ version: 2, hits: 0 });
    expect(await read()).not.toHaveProperty("last_error");
    __emitAfterEvent("itemUse", {});
    expect(await read()).toMatchObject({ failures: 1, last_error: "HANDLER_RETURNED_FALSE" });
    resetSubscriptionsForTests();
    expect(await read()).toMatchObject({ runtime_status: "not-restored" });
    expect(await read()).not.toHaveProperty("hits");
    await restoreWorldDeployments();
    expect(await read()).toMatchObject({ version: 2, hits: 0 });
    await setWorldDeploymentEnabled("diamond", false);
    expect(await read()).not.toHaveProperty("hits");
    await setWorldDeploymentEnabled("diamond", true);
    expect(await read()).toMatchObject({ version: 2, hits: 0 });
  });

  it("keeps disabled and failed records queryable through the codec", async () => {
    await deployWorldScript({ deployment_id: "daily", signal: "world.afterEvents.itemUse", code: "return;" });
    await setWorldDeploymentEnabled("daily", false);
    const stored = JSON.parse(activeBody(values)) as { deployments: unknown[] };
    values.set(
      WORLD_DEPLOYMENTS_PROPERTY,
      JSON.stringify({
        schema: 1,
        deployments: [
          ...stored.deployments,
          {
            deployment_id: "broken",
            schema: 1,
            version: 2,
            signal: "world.afterEvents.missing",
            code: "SOURCE_MARKER_TOO",
            enabled: true,
            status: "failed",
            updated_at: 3,
            error: "REGISTRATION_FAILED",
          },
        ],
      })
    );

    const wire = encodeResult(await listWorldDeployments());
    const rows = decodeResult(wire).deployments as Array<Record<string, unknown>>;
    expect(rows.find((row) => row.deployment_id === "daily")).toMatchObject({
      enabled: false,
      status: "disabled",
      runtime_status: "disabled",
    });
    expect(rows.find((row) => row.deployment_id === "broken")).toMatchObject({
      status: "failed",
      error: "REGISTRATION_FAILED",
    });
    expect(wire).not.toContain("SOURCE_MARKER");
    expect(wire).not.toContain('"code"');
  });

  it("restores and activates a world beforeEvents deployment idempotently", async () => {
    await expect(
      deployWorldScript({
        deployment_id: "break-guard",
        signal: "world.beforeEvents.playerBreakBlock",
        code: 'if (__ev.player && __ev.player.name === "rice") __ev.cancel = true;',
        player: "alice",
      })
    ).resolves.toMatchObject({ ok: true, version: 1, status: "ready" });
    expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(1);
    const event = { player: { name: "rice" }, cancel: false };
    __emitBeforeEvent("playerBreakBlock", event);
    expect(event.cancel).toBe(true);
    expect(handleEvalRegistry().entries).toMatchObject([
      { owner: "world-deployment:break-guard", owner_only: false, hits: 1, successes: 1 },
    ]);

    resetSubscriptionsForTests();
    await restoreWorldDeployments();
    await restoreWorldDeployments();
    expect(handleEvalRegistry().size).toBe(1);
    expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(1);
  });

  it("keeps the previous beforeEvents deployment when a new version fails to persist", async () => {
    await deployWorldScript({
      deployment_id: "guard",
      signal: "world.beforeEvents.playerBreakBlock",
      code: 'if (__ev.player && __ev.player.name === "rice") __ev.cancel = true;',
    });
    const stored = String(values.get(WORLD_DEPLOYMENTS_PROPERTY));
    const originalSet = worldRecord.setDynamicProperty as (key: string, value: unknown) => void;
    worldRecord.setDynamicProperty = () => {
      throw new Error("storage write failed");
    };
    const result = await deployWorldScript({
      deployment_id: "guard",
      signal: "world.beforeEvents.playerBreakBlock",
      code: 'if (__ev.player && __ev.player.name === "alex") __ev.cancel = true;',
    });
    worldRecord.setDynamicProperty = originalSet;
    expect(result).toMatchObject({ ok: false, reason: "STORAGE_WRITE_FAILED", previous_verified: true });
    expect(values.get(WORLD_DEPLOYMENTS_PROPERTY)).toBe(stored);
    expect(handleEvalRegistry().size).toBe(1);
    expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(1);

    const event = { player: { name: "rice" }, cancel: false };
    __emitBeforeEvent("playerBreakBlock", event);
    expect(event.cancel).toBe(true);
    const alexEvent = { player: { name: "alex" }, cancel: false };
    __emitBeforeEvent("playerBreakBlock", alexEvent);
    expect(alexEvent.cancel).toBe(false);
  });

  it("releases beforeEvents listeners when disabled, deleted or replaced", async () => {
    await deployWorldScript({
      deployment_id: "guard",
      signal: "world.beforeEvents.playerBreakBlock",
      code: "return;",
    });
    expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(1);

    await deployWorldScript({
      deployment_id: "guard",
      signal: "world.beforeEvents.playerBreakBlock",
      code: "return;",
    });
    expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(1);

    await setWorldDeploymentEnabled("guard", false);
    expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(0);
    __emitBeforeEvent("playerBreakBlock", { player: { name: "rice" } });
    expect(handleEvalRegistry().size).toBe(0);

    await setWorldDeploymentEnabled("guard", true);
    expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(1);
    await removeWorldDeployment("guard");
    expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(0);
    __flushRuns();
    expect(handleEvalRegistry().size).toBe(0);
  });

  it("retries a beforeEvents deployment unbind after a restricted phase failure", async () => {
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
    await deployWorldScript({
      deployment_id: "guard",
      signal: "world.beforeEvents.playerBreakBlock",
      code: "return;",
    });
    await setWorldDeploymentEnabled("guard", false);
    expect(attempts).toBeGreaterThanOrEqual(1);
    expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(0);
    __flushRuns();
    expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(0);
    expect(handleEvalRegistry().size).toBe(0);
  });

  it("records a failed restore for an unavailable beforeEvents signal", async () => {
    resetSubscriptionsForTests();
    values.set(
      WORLD_DEPLOYMENTS_PROPERTY,
      JSON.stringify({
        schema: 1,
        deployments: [
          {
            deployment_id: "missing",
            schema: 1,
            version: 1,
            signal: "world.beforeEvents.doesNotExist",
            code: "",
            enabled: true,
            status: "ready",
            updated_at: 1,
          },
        ],
      })
    );
    await restoreWorldDeployments();
    const stored = JSON.parse(activeBody(values)) as {
      deployments: Array<{ status: string; error?: string }>;
    };
    expect(stored.deployments[0]).toMatchObject({ status: "failed", error: "UNKNOWN_SIGNAL" });
    expect(__listenerCount("world.beforeEvents.doesNotExist")).toBe(0);
  });

  it("identifies the stopped execution in both wire receipts", async () => {
    const expected = JSON.parse(readFileSync(join(__dirname, "../../../tests/fixtures/deployment-stop.json"), "utf8"));
    const input = { deployment_id: "project", player: "Admin", execution_id: "old" };
    expect(await deployWorldScript({ ...input, signal: "world.afterEvents.itemUse", code: "" })).toMatchObject({ ok: true });
    expect(decodeResult(encodeResult(await setWorldDeploymentEnabled("project", false)))).toEqual(expected.disable);
    expect(decodeResult(encodeResult(await removeWorldDeployment("project")))).toEqual(expected.delete);
  });

  it("registers the persistent deployment and temporary cleanup capability contracts", () => {
    const registrations = new Map<
      string,
      { handler: (...args: unknown[]) => unknown; options?: Record<string, unknown> }
    >();
    registerEvalCapabilities(((name, handler, options) => {
      registrations.set(name, { handler: handler as (...args: unknown[]) => unknown, options });
    }) as never);

    expect([...registrations.keys()]).toEqual(
      expect.arrayContaining([
        "eval_cleanup",
        "eval_deployment_put",
        "eval_deployment_list",
        "eval_deployment_disable",
        "eval_deployment_delete",
      ])
    );
    expect(
      registrations.get("eval_cleanup")?.options?.validate?.({ owner: "player:rice", request_id: "r1", version: 2 })
    ).toBeNull();
    expect(
      registrations.get("eval_deployment_put")?.options?.validate?.({
        deployment_id: "d1",
        signal: "world.afterEvents.itemUse",
        code: "return;",
      })
    ).toBeNull();
  });

  const event = { deployment_id: "live", signal: "world.afterEvents.itemUse", code: "return;" };
  const previous = { ...event, schema: 1, version: 3, enabled: true, status: "ready", updated_at: 1 };

  it.each(["first", "middle", "last", "switch", "readback", "cleanup"])(
    "recovers only a complete active snapshot after %s failure", async stage => {
      seedSnapshot(values, paddedRows([previous], 253_000));
      const baseline = activeBody(values);
      await restoreWorldDeployments();
      const root = WORLD_DEPLOYMENTS_PROPERTY;
      const oldKeys = activeParts(values);
      expect(oldKeys).toHaveLength(11);
      let failed = false;
      let changed = false;
      const n = new Map([["first", 0], ["middle", 5], ["last", 10]]).get(stage);
      const fail = () => { failed = true; throw new Error("private-player-fault"); };
      worldRecord.setDynamicProperty = (key: string, value: unknown) => {
        if (stage === "cleanup" && value === undefined) fail();
        if (stage === "switch" && key === root) fail();
        if (key === root) changed = true;
        values.set(key, value);
        if (n !== undefined && key === `${root}_B_${n}`) fail();
      };
      worldRecord.getDynamicProperty = (key: string) => {
        if (!failed && stage === "readback" && key === root && changed) fail();
        return values.get(key);
      };
      const reply = await deployWorldScript({ ...event, code: "/* replacement */" });
      expect(failed).toBe(true);
      expect(encodeResult(reply)).not.toContain("private-player-fault");
      if (stage === "cleanup") {
        expect(reply).toMatchObject({ ok: true, version: 4 });
        expect(values.has(oldKeys[0])).toBe(true);
      } else {
        expect(reply).toMatchObject({ ok: false, reason: "STORAGE_WRITE_FAILED", previous_verified: true });
        expect(activeBody(values)).toBe(baseline);
      }
      expect(__listenerCount(event.signal)).toBe(1);
      worldRecord.getDynamicProperty = (key: string) => values.get(key);
      worldRecord.setDynamicProperty = (key: string, value: unknown) => {
        if (value === undefined) values.delete(key);
        else values.set(key, value);
      };
      markWorldReady();
      await restoreWorldDeployments();
      await restoreWorldDeployments();
      const version = stage === "cleanup" ? 4 : 3;
      expect(await listWorldDeployments()).toMatchObject({ deployments: expect.arrayContaining([
        expect.objectContaining({ deployment_id: "live", runtime_status: "ready", version }),
      ]) });
      expect(__listenerCount(event.signal)).toBe(1);
      expect(await deployWorldScript(event)).toMatchObject({ ok: true, version: version + 1 });
      expect(__listenerCount(event.signal)).toBe(1);
      expect(values.size).toBe(12);
    });

  it.each(["missing root", "missing part", "wrong order", "same length", "format", "group", "count", "bytes"])(
    "refuses to repair %s from stale data", async fault => {
      seedSnapshot(values, paddedRows([previous], 80_000));
      const root = WORLD_DEPLOYMENTS_PROPERTY;
      const [first, second, third] = activeParts(values);
      const index = JSON.parse(String(values.get(root)));
      if (fault === "missing root") values.delete(root);
      else if (fault === "missing part") values.delete(first);
      else if (fault === "wrong order") {
        const part = values.get(second);
        values.set(second, values.get(third));
        values.set(third, part);
      } else if (fault === "same length") values.set(first, String(values.get(first)).replace("live", "evil"));
      else values.set(root, JSON.stringify({ ...index, [fault]: 99 }));
      const original = new Map(values);
      markWorldReady();
      await restoreWorldDeployments();
      expect(__listenerCount(event.signal)).toBe(0);
      expect(await listWorldDeployments()).toMatchObject({ reason: "STORAGE_INVALID" });
      expect(await deployWorldScript(event)).toMatchObject({ reason: "STORAGE_INVALID" });
      expect(values).toEqual(original);
    });

  it.each(["legacy", "sharded"])("refuses ambiguous IDs in a %s store", async kind => {
    const rows = [previous, { ...previous, version: 4 }];
    if (kind === "legacy") values.set(WORLD_DEPLOYMENTS_PROPERTY, JSON.stringify({ schema: 1, deployments: rows }));
    else seedSnapshot(values, rows);
    const original = new Map(values);
    await restoreWorldDeployments();
    expect(__listenerCount(event.signal)).toBe(0);
    expect(await deployWorldScript(event)).toMatchObject({ reason: "STORAGE_INVALID" });
    expect(values).toEqual(original);
  });

  it.each(["empty", "legacy"])("retains a verified %s baseline on interrupted migration", async kind => {
    const root = WORLD_DEPLOYMENTS_PROPERTY;
    const baseline = kind === "empty" ? JSON.stringify({schema: 2, deployments: []})
      : JSON.stringify({ schema: 1, deployments: [previous] }, null, 2);
    if (kind === "legacy") values.set(root, baseline);
    expect(await listWorldDeployments()).toMatchObject({ deployment_storage_bytes: kind === "empty" ? 0 : Buffer.byteLength(baseline) });
    expect(values.size).toBe(kind === "empty" ? 0 : 1);
    const set = worldRecord.setDynamicProperty;
    worldRecord.setDynamicProperty = (key: string, value: string) => {
      values.set(key, value);
      if (key !== root) throw new Error("interrupted");
    };
    expect(await deployWorldScript(event)).toMatchObject({ reason: "STORAGE_WRITE_FAILED", previous_verified: true });
    expect(values.get(root)).toBe(baseline);
    worldRecord.setDynamicProperty = set;
    markWorldReady();
    await restoreWorldDeployments();
    expect(__listenerCount(event.signal)).toBe(kind === "empty" ? 0 : 1);
    expect(await deployWorldScript(event)).toMatchObject({ ok: true, version: kind === "empty" ? 1 : 4 });
  });

  it("blocks further writes if the old index is restored but its data is damaged", async () => {
    expect(await deployWorldScript(event)).toMatchObject({ ok: true });
    const root = WORLD_DEPLOYMENTS_PROPERTY;
    const oldRoot = values.get(root);
    const [oldPart] = activeParts(values);
    const set = worldRecord.setDynamicProperty;
    worldRecord.setDynamicProperty = (key: string, value: string) => {
      values.set(key, value);
      if (key === root && value !== oldRoot) {
        values.set(oldPart, String(values.get(oldPart)).replace("live", "evil"));
        throw new Error("switch interrupted");
      }
    };
    expect(await deployWorldScript(event)).toMatchObject({ reason: "STORAGE_STATE_UNKNOWN" });
    expect(values.get(root)).toBe(oldRoot);
    expect(values.size).toBe(3);
    expect(__listenerCount(event.signal)).toBe(1);
    worldRecord.setDynamicProperty = set;
    const before = new Map(values);
    expect(await removeWorldDeployment("live")).toMatchObject({ reason: "STORAGE_STATE_UNKNOWN" });
    markWorldReady();
    await restoreWorldDeployments();
    expect(__listenerCount(event.signal)).toBe(0);
    expect(await deployWorldScript(event)).toMatchObject({ reason: "STORAGE_INVALID" });
    expect(values).toEqual(before);
  });

  it("can disable a full 24 KiB legacy snapshot without deleting other records", async () => {
    const rows = paddedRows([previous], 24_576);
    const raw = JSON.stringify({ schema: 1, deployments: rows });
    values.set(WORLD_DEPLOYMENTS_PROPERTY, raw);
    await restoreWorldDeployments();
    expect(await setWorldDeploymentEnabled("live", false)).toMatchObject({ ok: true });
    expect(await listWorldDeployments()).toMatchObject({ schema: 2, deployment_storage_bytes: 24_592 });
    expect(JSON.parse(activeBody(values)).deployments.slice(1)).toEqual(rows.slice(1));
  });
});
