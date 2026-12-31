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
    expect(result).toMatchObject({ ok: false, reason: "STORAGE_BUDGET_EXCEEDED" });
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
    const afterFailure = JSON.parse(String(values.get(WORLD_DEPLOYMENTS_PROPERTY))) as {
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
    const raw = String(values.get(WORLD_DEPLOYMENTS_PROPERTY));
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
    const stored = JSON.parse(String(values.get(WORLD_DEPLOYMENTS_PROPERTY))) as { deployments: unknown[] };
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
    expect(result).toMatchObject({ ok: false, reason: "STORAGE_WRITE_FAILED" });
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
    const stored = JSON.parse(String(values.get(WORLD_DEPLOYMENTS_PROPERTY))) as {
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
});
