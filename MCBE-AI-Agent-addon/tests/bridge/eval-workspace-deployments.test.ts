import { activeBody, activeParts, paddedRows, seedSnapshot } from "./deployment-store";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  __emitAfterEvent,
  __flushRuns,
  __listenerCount,
  __resetMinecraftServerMock,
  system,
  world,
} from "@minecraft/server";
import { encode } from "../../../mcbe-ws-sdk/addon/scripts/bridge/v2/codec";
import { CapabilityRegistry } from "../../../mcbe-ws-sdk/addon/scripts/bridge/capabilityRegistry";
import {
  deploymentCapacity,
  deployWorldScript,
  deployWorkspaceDeployment,
  listWorldDeployments,
  removeWorldDeployment,
  resetDeploymentStateForTests,
  restoreWorldDeployments,
  setWorldDeploymentEnabled,
  WORLD_DEPLOYMENTS_MAX_BYTES,
  WORLD_DEPLOYMENTS_PROPERTY,
} from "../../scripts/bridge/capabilities/eval/deployments";
import { registerEvalCapabilities, registryResult } from "../../scripts/bridge/capabilities/eval";
import * as workspace from "../../scripts/bridge/capabilities/eval/workspaceDeployments";
import { markWorldReady, resetLifecycleForTests } from "../../scripts/bridge/capabilities/eval/lifecycle";
import { resetProbeForTests } from "../../scripts/bridge/capabilities/eval/probe";
import { handleEvalRegistry, resetSubscriptionsForTests } from "../../scripts/bridge/capabilities/eval/subscriptions";
import { runtimeRegistry } from "../../scripts/bridge/capabilities/eval/timers";
import { bind, resetHostClientForTests } from "../../scripts/bridge/hostClient";

const values = new Map<string, unknown>();
const worldRecord = world as unknown as Record<string, unknown>;

function encodeResult(result: Record<string, unknown>): string {
  return encode({ v: "MCBEWS/2", kind: "response", id: "p.test.1", result });
}

function decodeResult(wire: string): Record<string, unknown> {
  return (JSON.parse(wire) as { result: Record<string, unknown> }).result;
}

async function settle(times = 20): Promise<void> {
  for (let i = 0; i < times; i += 1) await Promise.resolve();
}

async function until(check: () => boolean, attempts = 200): Promise<void> {
  for (let i = 0; i < attempts; i += 1) {
    if (check()) return;
    await Promise.resolve();
  }
  throw new Error("condition was not reached");
}

const LOOP_CODE = 'ctx.every("loop", 40, () => { world.setDynamicProperty("ticks", String(Number(world.getDynamicProperty("ticks") ?? "0") + 1)); });';

describe("workspace world deployments", () => {
  it("checks counted loops before running persistent code", async () => {
    const code = 'world.setDynamicProperty("ran", true); for(let i=0;i<257;i++){}';
    await expect(deployWorkspaceDeployment({deployment_id:"over",code})).resolves.toMatchObject({reason:"GUARD_REJECTED"});
    expect(values.has("ran")).toBe(false);
  });

  it("attests the stored execution on workspace disable and delete", async () => {
    const input = { deployment_id: "project", player: "Admin", execution_id: "old", code: LOOP_CODE };
    expect(await deployWorkspaceDeployment(input)).toMatchObject({ ok: true });
    for (const receipt of [await setWorldDeploymentEnabled("project", false), await removeWorldDeployment("project")]) {
      expect(decodeResult(encodeResult(receipt))).toMatchObject({ ok: true, stopped_execution_id: "old" });
    }
  });

  beforeEach(() => {
    vi.useFakeTimers();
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
    resetHostClientForTests();
  });

  afterEach(() => {
    resetDeploymentStateForTests();
    resetSubscriptionsForTests();
    resetHostClientForTests();
    vi.useRealTimers();
    vi.restoreAllMocks();
    delete worldRecord.getDynamicProperty;
    delete worldRecord.setDynamicProperty;
  });

  it("keeps metadata with its published version across recovery and replacement", async () => {
    const registry = new CapabilityRegistry();
    registerEvalCapabilities(registry.register.bind(registry));
    const context = { caller: { kind: "server" }, requestVersion: 2 } as const;
    const put = (metadata: Record<string, unknown>) => registry.dispatch("eval_deployment_put", {
      kind: "workspace", deployment_id: "game", code: '/* private-source */' + LOOP_CODE,
      player: "PrivatePlayer", execution_id: "private-execution", ...metadata,
    }, context);
    const metadata = { entry: "src/玩法🌍.ts", compile_hash: "a1".repeat(32) };
    expect(await put(metadata)).toMatchObject({ ok: true, version: 1 });
    const raw = activeBody(values);
    const [stored] = JSON.parse(raw).deployments;
    expect(stored).toMatchObject(metadata);
    resetDeploymentStateForTests();
    await restoreWorldDeployments();
    const wire = encodeResult(await registry.dispatch("eval_deployment_list", {}, context));
    expect(wire).not.toMatch(/private-source|PrivatePlayer|private-execution/);
    expect(decodeResult(wire)).toMatchObject({
      deployment_storage_bytes: Buffer.byteLength(raw),
      storage_limit_bytes: WORLD_DEPLOYMENTS_MAX_BYTES,
      storage_remaining_bytes: WORLD_DEPLOYMENTS_MAX_BYTES - Buffer.byteLength(raw),
      deployments: [{ ...metadata, version: 1, runtime_status: "ready", storage_bytes: Buffer.byteLength(JSON.stringify(stored)) }],
    });

    expect(await put({ entry: "main.ts" })).toMatchObject({ ok: true, version: 2 });
    const [replacement] = (await listWorldDeployments()).deployments as Record<string, unknown>[];
    expect(replacement).toMatchObject({ entry: "main.ts", version: 2 });
    expect(replacement).not.toHaveProperty("compile_hash");
  });

  it.each(["ts", "tsx", "mts", "js", "mjs", "jsx"])("persists the normalized .%s workspace entry", async suffix => {
    const entry = `src/game.${suffix}`;
    const result = await deployWorkspaceDeployment({
      deployment_id: "game", entry: ` ./src//./game.${suffix} `, code: LOOP_CODE,
    });
    expect(result).toMatchObject({ ok: true });
    expect(await listWorldDeployments()).toMatchObject({ deployments: [{ entry }] });
  });

  it.each([
    { entry: "/main.ts" }, { entry: "src/../main.ts" }, { entry: "C:\\main.ts" },
    { entry: "types.d.ts" }, { entry: "types.d.mts" }, { entry: "main.cjs" }, { entry: null },
    { entry: "src/.tsx" }, { entry: "src/main.js\n" }, { entry: "src/a?.jsx" },
    { compile_hash: "a".repeat(63) }, { compile_hash: "A".repeat(64) }, { compile_hash: 1 },
  ])("rejects invalid workspace metadata before execution: %j", async metadata => {
    const result = await deployWorldScript({
      kind: "workspace", deployment_id: "bad", code: 'world.setDynamicProperty("ran", true);', ...metadata,
    });
    expect(result).toMatchObject({ ok: false, reason: "INVALID_PARAMS" });
    expect(values.has("ran")).toBe(false);
    expect(values.has(WORLD_DEPLOYMENTS_PROPERTY)).toBe(false);
  });

  it("keeps legacy schema-1 event records readable and preserves them when adding a workspace", async () => {
    const legacy = {
      deployment_id: "legacy",
      schema: 1,
      version: 1,
      signal: "world.afterEvents.itemUse",
      code: 'world.setDynamicProperty("legacy-ran", "yes");',
      enabled: true,
      status: "ready",
      updated_at: 1,
    };
    values.set(WORLD_DEPLOYMENTS_PROPERTY, JSON.stringify({ schema: 1, deployments: [legacy] }));

    const before = await listWorldDeployments();
    expect(before).toMatchObject({
      ok: true,
      schema: 1,
      deployments: [{ deployment_id: "legacy", kind: "event", version: 1, status: "ready" }],
    });
    // Listing must not rewrite or migrate storage.
    expect(JSON.parse(String(values.get(WORLD_DEPLOYMENTS_PROPERTY))).schema).toBe(1);

    await expect(deployWorkspaceDeployment({ deployment_id: "project", code: LOOP_CODE }))
      .resolves.toMatchObject({ ok: true, kind: "workspace", version: 1, persistent: true, restore_on_reload: true });
    const stored = JSON.parse(activeBody(values)) as {
      schema: number;
      deployments: Array<Record<string, unknown>>;
    };
    expect(stored.schema).toBe(2);
    expect(stored.deployments.find((row) => row.deployment_id === "legacy")).toEqual(legacy);
    expect(stored.deployments.find((row) => row.deployment_id === "project")).toMatchObject({
      kind: "workspace",
      version: 1,
      enabled: true,
    });

    const listed = await listWorldDeployments();
    expect(listed).toMatchObject({ ok: true, schema: 2 });
    const wire = encodeResult(listed);
    expect(wire).not.toContain("LOOP_CODE");
    expect(wire).not.toContain('"code"');
    const rows = decodeResult(wire).deployments as Array<Record<string, unknown>>;
    expect(rows.map((row) => [row.deployment_id, row.kind])).toEqual([
      ["legacy", "event"],
      ["project", "workspace"],
    ]);
    expect(rows[1]).toMatchObject({ runtime_status: "ready", listeners: 0, active_tasks: 1 });
    expect(rows[1]).not.toHaveProperty("entry");
    expect(rows[1]).not.toHaveProperty("compile_hash");
  });

  it("rejects the same deployment_id across event and workspace kinds", async () => {
    await deployWorkspaceDeployment({ deployment_id: "shared", code: LOOP_CODE });
    const before = String(values.get(WORLD_DEPLOYMENTS_PROPERTY));
    await expect(deployWorldScript({
      deployment_id: "shared",
      signal: "world.afterEvents.itemUse",
      code: "return;",
    })).resolves.toMatchObject({ ok: false, reason: "KIND_CONFLICT" });
    expect(String(values.get(WORLD_DEPLOYMENTS_PROPERTY))).toBe(before);

    await deployWorldScript({
      deployment_id: "event-only",
      signal: "world.afterEvents.itemUse",
      code: "return;",
    });
    await expect(deployWorkspaceDeployment({ deployment_id: "event-only", code: LOOP_CODE }))
      .resolves.toMatchObject({ ok: false, reason: "KIND_CONFLICT" });
  });

  it.each([24_576, 24_577, 262_144])("reserves %i bytes including a 7,727-byte artifact", async target => {
    const signal = "world.afterEvents.itemUse";
    const base = { schema: 1, version: 1, signal, code: "", enabled: true, status: "ready",
      deployment_id: "base", updated_at: 1 } as const;
    const prefix = 'world.setDynamicProperty("started",true);' + LOOP_CODE + '/*游戏🌍\\"';
    const code = prefix + "a".repeat(7727 - Buffer.byteLength(prefix) - 2) + "*/";
    const input = { deployment_id: "fit", code, entry: "src/游戏.ts", compile_hash: "b".repeat(64) };
    const probe = { ...input, schema: 1, kind: "workspace", version: 1, enabled: true,
      status: "ready", updated_at: Date.now() } as const;
    const filler = Array.from({ length: target > 24_577 ? 16 : 1 }, (_, i) => ({ ...base,
      deployment_id: `other${i}`, enabled: false, status: "disabled" as const, code: "" }));
    const rows = [base, ...filler];
    const reserved = () => JSON.stringify({ schema: 2, deployments: [...rows, probe].map(row => row.enabled
      ? { ...row, enabled: false, status: "disabled", updated_at: Date.now() } : row) });
    let padding = target - Buffer.byteLength(reserved());
    for (const row of filler) {
      const n = Math.min(16_384, padding);
      row.code = "界🌍".repeat(Math.floor(n / 7)) + "x".repeat(n % 7);
      padding -= n;
    }
    expect(Buffer.byteLength(reserved())).toBe(target);
    const previous = JSON.stringify({ schema: 2, deployments: rows });
    if (target <= 24_577) {
      values.set(WORLD_DEPLOYMENTS_PROPERTY, previous);
      expect(deploymentCapacity(previous, [...rows, probe], 24_576)).toEqual({
        deployment_storage_bytes: Buffer.byteLength(previous), storage_limit_bytes: 24_576,
        storage_remaining_bytes: 24_576 - Buffer.byteLength(previous), storage_required_bytes: target,
        storage_shortfall_bytes: target - 24_576,
      });
    } else seedSnapshot(values, rows);
    await restoreWorldDeployments();
    expect(__listenerCount(signal)).toBe(1);
    expect(await deployWorkspaceDeployment(input)).toMatchObject({ ok: true, version: 1 });
    expect(Buffer.byteLength(activeBody(values))).toBe(target - 20);
    if (target !== 262_144) return;
    expect(activeParts(values)).toHaveLength(11);
    for (const key of activeParts(values)) {
      const part = String(values.get(key));
      expect(Buffer.byteLength(part)).toBeLessThanOrEqual(24_576);
      expect(Buffer.from(part).toString()).toBe(part);
    }
    expect(JSON.parse(activeBody(values)).deployments.slice(0,-1)).toEqual(rows);
    values.delete("started");
    const over = await deployWorkspaceDeployment({ ...input, code: code + " " });
    expect(decodeResult(encodeResult(over))).toMatchObject({ ok: false, reason: "STORAGE_BUDGET_EXCEEDED",
      phase: "not_started", persisted: false, side_effects: "none", deployment_storage_bytes: target - 20,
      storage_limit_bytes: target, storage_remaining_bytes: 20, storage_required_bytes: target + 1, storage_shortfall_bytes: 1 });
    expect(values.has("started")).toBe(false);
    expect(vi.getTimerCount()).toBe(1);
    expect(await setWorldDeploymentEnabled("fit", false)).toMatchObject({ ok: true });
    expect(await setWorldDeploymentEnabled("base", false)).toMatchObject({ ok: true });
    expect(Buffer.byteLength(activeBody(values))).toBe(target);
    expect(await listWorldDeployments()).toMatchObject({ storage_remaining_bytes: 0 });
    resetDeploymentStateForTests();
    await restoreWorldDeployments();
    expect(__listenerCount(signal)).toBe(0);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("keeps a full store live until the user frees space", async () => {
    const signal = "world.afterEvents.itemUse";
    const base = { schema: 1, version: 1, signal, code: "", enabled: true, status: "ready", updated_at: Date.now() };
    const rows = paddedRows([{ ...base, deployment_id: "row0", code: "return;" }], 262_144);
    seedSnapshot(values, rows);
    await restoreWorldDeployments();
    const before = activeBody(values);
    const result = await setWorldDeploymentEnabled("row0", false);
    const receipts = JSON.parse(readFileSync(join(__dirname, "../../../tests/fixtures/deployment-stop.json"), "utf8"));
    expect(decodeResult(encodeResult(result))).toMatchObject({ ...receipts.disable_full,
      deployment_storage_bytes: 262_144, storage_remaining_bytes: 0, storage_limit_bytes: 262_144,
      storage_required_bytes: 262_148, storage_shortfall_bytes: 4 });
    expect(activeBody(values)).toBe(before);
    expect(__listenerCount(signal)).toBe(1);
    expect(await removeWorldDeployment("filler1")).toMatchObject({ok: true});
    expect(await setWorldDeploymentEnabled("row0", false)).toMatchObject({ok: true});
    expect(__listenerCount(signal)).toBe(0);
  });

  it("rejects guarded workspace code before either entry", async () => {
    const code = 'world.setDynamicProperty("ran", true); return; while (true) {}';
    await expect(deployWorkspaceDeployment({deployment_id: "bad", code})).resolves.toMatchObject({reason:"GUARD_REJECTED"});
    values.set(WORLD_DEPLOYMENTS_PROPERTY, JSON.stringify({schema: 2, deployments: [{
      schema: 1, deployment_id: "bad", version: 1, kind: "workspace", enabled: true, code, status: "ready", updated_at: 1,
    }]}));
    await restoreWorldDeployments();
    expect(values.get("ran")).toBeUndefined();
    expect(activeBody(values)).toContain("GUARD_REJECTED");
  });

  it("disarms failed watchdog unbinds for both publication and restore", async () => {
    const schedule = vi.spyOn(system, "runTimeout");
    const clear = vi.spyOn(system, "clearRun");
    for (const restore of [false, true]) {
      clear.mockImplementationOnce(() => { throw new Error("restricted"); });
      schedule.mockClear();
      if (restore) await restoreWorldDeployments();
      else await expect(deployWorkspaceDeployment({deployment_id:"loop", code: LOOP_CODE})).resolves.toMatchObject({ok:true});
      const monitor = schedule.mock.calls[0][0];
      const count = schedule.mock.calls.length;
      monitor();
      expect(schedule.mock.calls.length).toBe(count);
      vi.advanceTimersByTime(3100);
      monitor();
      const ticks = Number(values.get("ticks"));
      vi.advanceTimersByTime(40);
      expect(Number(values.get("ticks"))).toBe(ticks + 1);
      resetSubscriptionsForTests();
    }
  });

  it("reports unknown schema, corrupt data and oversized raw records without overwriting", async () => {
    for (const raw of [
      "not-json",
      JSON.stringify({ schema: 3, deployments: [] }),
      JSON.stringify({ schema: 1, deployments: [{ deployment_id: "x" }] }),
      JSON.stringify({ schema: 1, deployments: [] }).padEnd(24_577, " "),
    ]) {
      values.set(WORLD_DEPLOYMENTS_PROPERTY, raw);
      await expect(listWorldDeployments()).resolves.toMatchObject({ ok: false, reason: "STORAGE_INVALID" });
      await expect(deployWorkspaceDeployment({ deployment_id: "new", code: LOOP_CODE }))
        .resolves.toMatchObject({ ok: false, reason: "STORAGE_INVALID" });
      await restoreWorldDeployments();
      expect(values.get(WORLD_DEPLOYMENTS_PROPERTY)).toBe(raw);
    }
  });

  it("keeps the old version active when a new candidate fails or storage write fails", async () => {
    await deployWorkspaceDeployment({
      deployment_id: "project",
      code: 'world.setDynamicProperty("v", "1"); ctx.every("v1", 40, () => {});',
    });
    const stored = String(values.get(WORLD_DEPLOYMENTS_PROPERTY));
    expect(vi.getTimerCount()).toBe(1);

    const failed = await deployWorkspaceDeployment({
      deployment_id: "project",
      code: 'world.setDynamicProperty("entry", "ran"); throw new Error("candidate failed");',
    });
    expect(values.get("entry")).toBe("ran");
    expect(failed).toMatchObject({ ok: false, reason: "ENTRY_FAILED", phase: "running", side_effects: "possible", persisted: false });
    expect(values.get(WORLD_DEPLOYMENTS_PROPERTY)).toBe(stored);
    expect(values.get("v")).toBe("1");
    expect(vi.getTimerCount()).toBe(1);

    const originalSet = worldRecord.setDynamicProperty as (key: string, value: unknown) => void;
    worldRecord.setDynamicProperty = () => {
      throw new Error("storage write failed");
    };
    const writeFailed = await deployWorkspaceDeployment({
      deployment_id: "project",
      code: 'ctx.every("v2", 40, () => {});',
    });
    worldRecord.setDynamicProperty = originalSet;
    expect(writeFailed).toMatchObject({ ok: false, reason: "STORAGE_WRITE_FAILED" });
    expect(values.get(WORLD_DEPLOYMENTS_PROPERTY)).toBe(stored);
    expect(vi.getTimerCount()).toBe(1);

    const listed = await listWorldDeployments();
    expect(listed).toMatchObject({
      deployments: [{ deployment_id: "project", version: 1, status: "ready", runtime_status: "ready" }],
    });
  });

  it.each(["business", "timeout"] as const)("reports entered %s without claiming persistence", async (kind) => {
    values.set("wait", new Promise<void>(() => {}));
    const write = 'world.setDynamicProperty("started", true); ';
    const code = write + (kind === "business" ? 'return {ok:false,reason:"fixture"};' : 'await world.getDynamicProperty("wait");');
    const reply = deployWorkspaceDeployment({ deployment_id: "test", code });
    await until(() => values.get("started") === true);
    if (kind === "timeout") await vi.advanceTimersByTimeAsync(3100);
    expect(await reply).toMatchObject({ ok: false, reason: kind === "timeout" ? "ENTRY_TIMEOUT" : "ENTRY_FAILED",
      phase: "running", side_effects: "possible", persisted: false });
    expect(values.get(WORLD_DEPLOYMENTS_PROPERTY)).toBeUndefined();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("restores a persisted read-back mismatch and reports unknown when rollback cannot be confirmed", async () => {
    await deployWorkspaceDeployment({ deployment_id: "project", code: 'ctx.every("loop", 40, () => {});' });
    const stored = String(values.get(WORLD_DEPLOYMENTS_PROPERTY));

    const originalSet = worldRecord.setDynamicProperty as (key: string, value: unknown) => void;
    // First write is corrupted by the engine; the rollback write restores the old record.
    let writes = 0;
    worldRecord.setDynamicProperty = (key: string, value: unknown) => {
      if (key !== WORLD_DEPLOYMENTS_PROPERTY) return originalSet(key, value);
      writes += 1;
      if (writes === 1) originalSet(key, "corrupted-read-back");
      else originalSet(key, value);
    };
    const mismatch = await deployWorkspaceDeployment({ deployment_id: "project", code: 'ctx.every("new", 40, () => {});' });
    worldRecord.setDynamicProperty = originalSet;
    expect(mismatch).toMatchObject({ ok: false, reason: "STORAGE_WRITE_FAILED",
      previous_verified: true, phase: "completed", side_effects: "possible", persisted: false });
    expect(values.get(WORLD_DEPLOYMENTS_PROPERTY)).toBe(stored);
    expect(vi.getTimerCount()).toBe(1);

    let rollbackBroken = 0;
    worldRecord.setDynamicProperty = (key: string, value: unknown) => {
      if (key !== WORLD_DEPLOYMENTS_PROPERTY) return originalSet(key, value);
      rollbackBroken += 1;
      originalSet(key, rollbackBroken === 1 ? "corrupted-read-back" : "rollback-also-broken");
    };
    const unknown = await deployWorkspaceDeployment({ deployment_id: "project", code: 'ctx.every("again", 40, () => {});' });
    worldRecord.setDynamicProperty = originalSet;
    expect(unknown).toMatchObject({ ok: false, reason: "STORAGE_STATE_UNKNOWN",
      phase: "completed", side_effects: "possible", persisted: "unknown" });
    expect(values.get(WORLD_DEPLOYMENTS_PROPERTY)).toBe("rollback-also-broken");
    await expect(deployWorkspaceDeployment({ deployment_id: "other", code: LOOP_CODE }))
      .resolves.toMatchObject({ ok: false, reason: "STORAGE_STATE_UNKNOWN" });
    expect(values.get(WORLD_DEPLOYMENTS_PROPERTY)).toBe("rollback-also-broken");
    expect(vi.getTimerCount()).toBe(1);

    // A reload clears the unknown flag only after the world state is reloaded.
    values.set(WORLD_DEPLOYMENTS_PROPERTY, stored);
    resetLifecycleForTests();
    markWorldReady();
    resetDeploymentStateForTests();
    await restoreWorldDeployments();
    expect(vi.getTimerCount()).toBe(1);
  });

  it("replaces instances without stacking listeners or timers", async () => {
    const listenerCode = (marker: string) => `
      world.afterEvents.itemUse.subscribe(() => { world.setDynamicProperty("marker", "${marker}"); });
      ctx.every("loop", 40, () => {});
    `;
    await deployWorkspaceDeployment({ deployment_id: "project", code: listenerCode("v1") });
    expect(__listenerCount("world.afterEvents.itemUse")).toBe(1);
    expect(vi.getTimerCount()).toBe(1);
    const first = decodeResult(encodeResult(await listWorldDeployments())).deployments as Array<Record<string, unknown>>;
    expect(first[0]).toMatchObject({ version: 1, listeners: 1, active_tasks: 1 });

    await deployWorkspaceDeployment({ deployment_id: "project", code: listenerCode("v2") });
    expect(__listenerCount("world.afterEvents.itemUse")).toBe(1);
    expect(vi.getTimerCount()).toBe(1);
    __emitAfterEvent("itemUse", {});
    expect(values.get("marker")).toBe("v2");
    const second = decodeResult(encodeResult(await listWorldDeployments())).deployments as Array<Record<string, unknown>>;
    expect(second[0]).toMatchObject({ version: 2, listeners: 1, active_tasks: 1, runtime_status: "ready" });
    const firstRuntime = first[0].runtime as Record<string, unknown>;
    const secondRuntime = second[0].runtime as Record<string, unknown>;
    expect(secondRuntime.instance_id).not.toBe(firstRuntime.instance_id);
  });

  it("restores the same version once per reload without a host, player or workspace disk", async () => {
    await deployWorkspaceDeployment({
      deployment_id: "project",
      code: 'world.setDynamicProperty("starts",(Number(world.getDynamicProperty("starts")) || 0)+1);' + LOOP_CODE,
    });
    // Keep only the world dynamic property: drop runtime instances and host client.
    resetSubscriptionsForTests();
    resetHostClientForTests();
    expect(vi.getTimerCount()).toBe(0);
    expect(handleEvalRegistry().size).toBe(0);

    expect(values.get("starts")).toBe(1);
    await Promise.all([restoreWorldDeployments(), restoreWorldDeployments()]);
    await restoreWorldDeployments();
    expect(values.get("starts")).toBe(2);
    expect(vi.getTimerCount()).toBe(1);
    const listed = await listWorldDeployments();
    expect(listed).toMatchObject({
      deployments: [{ deployment_id: "project", version: 1, runtime_status: "ready", active_tasks: 1 }],
    });
    vi.advanceTimersByTime(40);
    expect(values.get("ticks")).toBe("1");
    vi.advanceTimersByTime(40);
    expect(values.get("ticks")).toBe("2");
  });

  it.each(["disabled", "failed", "removed", "replaced"] as const)(
    "skips stale %s records before entering top-level code", async (state) => {
      let resume!: () => void;
      values.set("barrier", new Promise<void>((resolve) => { resume = resolve; }));
      const record = (id: string, code: string) => ({
        deployment_id: id, kind: "workspace", schema: 1, version: 1,
        enabled: true, status: "ready", updated_at: 1, code, execution_id: id,
      });
      const first = record("first", 'world.setDynamicProperty("entered", true); await world.getDynamicProperty("barrier");');
      const second = record("second", 'world.setDynamicProperty("stale", true);' + LOOP_CODE);
      values.set(WORLD_DEPLOYMENTS_PROPERTY, JSON.stringify({schema: 2, deployments: [first, second]}));
      const restore = restoreWorldDeployments();
      await until(() => values.get("entered") === true);
      const rows = state === "removed" ? [first] : [first, {...second,
        enabled: state !== "disabled", status: state === "replaced" ? "ready" : state,
        execution_id: state === "replaced" ? "new-publish" : second.execution_id,
      }];
      values.set(WORLD_DEPLOYMENTS_PROPERTY, JSON.stringify({schema: 2, deployments: rows}));
      resume();
      await restore;
      expect(values.get("stale")).toBeUndefined();
      expect(__listenerCount("world.afterEvents.itemUse")).toBe(0);
      expect(vi.getTimerCount()).toBe(0);
    }
  );

  it("does not revive disabled or deleted deployments after reload", async () => {
    const code = 'world.setDynamicProperty("init", true);' + LOOP_CODE;
    await deployWorkspaceDeployment({ deployment_id: "project", code });
    expect(values.get("init")).toBe(true);
    values.delete("init");
    await setWorldDeploymentEnabled("project", false);
    expect(vi.getTimerCount()).toBe(0);
    resetSubscriptionsForTests();
    await restoreWorldDeployments();
    expect(vi.getTimerCount()).toBe(0);
    expect(await listWorldDeployments()).toMatchObject({
      deployments: [{ deployment_id: "project", enabled: false, status: "disabled", runtime_status: "disabled" }],
    });
    expect(values.get("init")).toBeUndefined();

    await deployWorkspaceDeployment({ deployment_id: "removed", code: LOOP_CODE });
    expect(vi.getTimerCount()).toBe(1);
    await removeWorldDeployment("removed");
    expect(vi.getTimerCount()).toBe(0);
    resetSubscriptionsForTests();
    await restoreWorldDeployments();
    expect(vi.getTimerCount()).toBe(0);
    expect((await listWorldDeployments()).deployments).toHaveLength(1);
  });

  it("does not activate a restored candidate disabled while its entry is pending", async () => {
    values.set("__barrier", new Promise<void>(() => {}));
    await deployWorkspaceDeployment({ deployment_id: "project", code: LOOP_CODE });
    // Replace stored code with a candidate that waits on the test barrier.
    const stored = JSON.parse(activeBody(values)) as {
      schema: number;
      deployments: Array<Record<string, unknown>>;
    };
    stored.deployments[0].code = `
      world.setDynamicProperty("__started", "yes");
      await world.getDynamicProperty("__barrier");
      ctx.every("loop", 40, () => { world.setDynamicProperty("revived", "yes"); });
    `;
    values.set(WORLD_DEPLOYMENTS_PROPERTY, JSON.stringify(stored));
    resetSubscriptionsForTests();

    const restore = restoreWorldDeployments();
    await until(() => values.get("__started") === "yes");
    const disabled = await setWorldDeploymentEnabled("project", false);
    expect(disabled).toMatchObject({ ok: true, enabled: false });
    const listed = await listWorldDeployments();
    expect(listed).toMatchObject({
      deployments: [{ deployment_id: "project", enabled: false, status: "disabled" }],
    });
    await settle();
    expect(vi.getTimerCount()).toBe(0);
    // Restore is still waiting on the barrier; resolving it must not activate the stale candidate.
    values.delete("__barrier");
    await restore;
    expect(vi.getTimerCount()).toBe(0);
    expect(values.get("revived")).toBeUndefined();
  });

  it.each(["finish", "disable", "delete"] as const)("coalesces explicit enables without blocking %s", async (action) => {
    let release!: () => void;
    values.set("gate", new Promise<void>((resolve) => { release = resolve; }));
    const code = 'world.setDynamicProperty("starts", (Number(world.getDynamicProperty("starts")) || 0)+1);'
      + 'await world.getDynamicProperty("gate");' + LOOP_CODE;
    values.set(WORLD_DEPLOYMENTS_PROPERTY, JSON.stringify({schema:2, deployments:[{
      kind:"workspace", schema:1, deployment_id:"court", execution_id:"e1", version:1,
      enabled:false, status:"disabled", updated_at:1, code,
    }]}));
    const first = setWorldDeploymentEnabled("court", true);
    const duplicate = setWorldDeploymentEnabled("court", true);
    await until(() => values.has("starts"));
    await settle();
    if (action === "disable") expect(await setWorldDeploymentEnabled("court", false)).toMatchObject({ok:true});
    if (action === "delete") expect(await removeWorldDeployment("court")).toMatchObject({ok:true});
    release();
    const replies = await Promise.all([first, duplicate]);
    expect(values.get("starts")).toBe(1);
    expect(replies.map(r => r.ok)).toEqual([action === "finish", action === "finish"]);
    expect(vi.getTimerCount()).toBe(action === "finish" ? 1 : 0);
  });

  it.each(["publish", "enable"])("invalidates %s while the engine module loads", async action => {
    const module = await workspace.loadWorkspaceModule();
    const code = 'world.setDynamicProperty("entered",true);' + LOOP_CODE;
    expect(await deployWorkspaceDeployment({deployment_id:"court", execution_id:"e1", code})).toMatchObject({ok:true});
    await setWorldDeploymentEnabled("court", false);
    values.delete("entered");
    let release!: () => void;
    const gate = new Promise<void>(resolve => { release = resolve; });
    const load = vi.spyOn(workspace, "loadWorkspaceModule").mockImplementationOnce(async () => {
      await gate;
      return module;
    });
    const pending = action === "publish"
      ? deployWorkspaceDeployment({deployment_id:"court", execution_id:"e2", code})
      : setWorldDeploymentEnabled("court", true);
    await until(() => load.mock.calls.length > 0);
    expect(await setWorldDeploymentEnabled("court", false)).toMatchObject({ok:true, enabled:false});
    release();
    expect(await pending).toMatchObject({ok:false, reason:"REQUEST_CLOSED"});
    expect(values.has("entered")).toBe(false);
    expect(vi.getTimerCount()).toBe(0);
    expect(await listWorldDeployments()).toMatchObject({deployments:[{version:1, enabled:false}]});
  });

  it.each(["entered", "returned", "recreate", "replace", "rollback"])("guards republication: %s", async action => {
    await workspace.loadWorkspaceModule();
    await deployWorkspaceDeployment({deployment_id:"court", execution_id:"e1", code:LOOP_CODE});
    await setWorldDeploymentEnabled("court", false);
    let release!: () => void;
    const gate = new Promise<void>(resolve => { release = resolve; });
    values.set("gate", gate);
    let finished = false;
    const run = workspace.startWorkspaceCandidate;
    vi.spyOn(workspace, "startWorkspaceCandidate").mockImplementationOnce(async (...args) => {
      const result = await run(...args);
      finished = true;
      await gate;
      return result;
    });
    const code = 'world.setDynamicProperty("entered", true);'
      + (action === "entered" ? 'await world.getDynamicProperty("gate");' : "") + LOOP_CODE;
    const pending = deployWorkspaceDeployment({deployment_id:"court", execution_id:"e2", code});
    await until(() => action === "entered" ? values.has("entered") : finished);
    const newer = action === "replace" || action === "recreate";
    if (action === "recreate") await removeWorldDeployment("court");
    if (newer) {
      expect(await deployWorkspaceDeployment({deployment_id:"court", execution_id:"e3",
        code:'ctx.every("new",40,()=>world.setDynamicProperty("new",true));'})).toMatchObject({ok:true});
    } else {
      const write = worldRecord.setDynamicProperty;
      if (action === "rollback") worldRecord.setDynamicProperty = () => { throw Error("write"); };
      expect(await setWorldDeploymentEnabled("court", false)).toMatchObject({ok:action !== "rollback"});
      worldRecord.setDynamicProperty = write;
    }
    release();
    const reply = await pending;
    if (action === "rollback") {
      expect(reply).toMatchObject({ok:true, version:2});
      return;
    }
    expect(reply).toMatchObject({ok:false, reason:"REQUEST_CLOSED", persisted:false, side_effects:"possible"});
    expect(JSON.parse(activeBody(values)).deployments[0]).toMatchObject(
      newer ? {execution_id:"e3"} : {execution_id:"e1", version:1, enabled:false, status:"disabled"});
    vi.advanceTimersByTime(100);
    expect(values.get("ticks")).toBeUndefined();
    expect(values.has("new")).toBe(newer);
    expect(vi.getTimerCount()).toBe(Number(newer));
  });

  it.each(["run", "timeout"])("attests failed restore: %s", async phase => {
    const code = 'if(world.getDynamicProperty("once")){world.setDynamicProperty("again",true);'
      + (phase === "run" ? 'throw Error("restore-marker");' : 'await new Promise(()=>{});')
      + '}world.setDynamicProperty("once",true);' + LOOP_CODE;
    const query = {player:"Alex", execution_id:"e1"};
    expect(await deployWorkspaceDeployment({...query, deployment_id:"project", code})).toMatchObject({ok:true});
    resetSubscriptionsForTests();
    const restore = restoreWorldDeployments();
    await until(() => values.has("again"));
    if (phase === "timeout") await vi.advanceTimersByTimeAsync(3100);
    await restore;
    expect(vi.getTimerCount()).toBe(0);
    expect(await listWorldDeployments()).toMatchObject({deployments:[{status:"failed"}]});
    const result = registryResult(query);
    expect(result.errors).toMatchObject([{phase}]);
    expect(result.instances).toContainEqual(expect.objectContaining({
      state:"stopped", restore_failure:phase === "run" ? "ENTRY_FAILED" : "ENTRY_TIMEOUT",
      instance_id:result.errors[0].instance_id,
    }));
    if (phase === "run") {
      expect(await removeWorldDeployment("project")).toMatchObject({ok:true});
    } else {
      expect(await setWorldDeploymentEnabled("project",false)).toMatchObject({ok:true});
    }
    expect(JSON.stringify(registryResult(query))).not.toContain("restore_failure");
    expect(await deployWorkspaceDeployment({...query, execution_id:"e2", deployment_id:"project",
      code:LOOP_CODE})).toMatchObject({ok:true});
    expect(JSON.stringify(registryResult(query))).not.toContain("restore_failure");
  });

  it("invalidates an enable that finished entry before disable committed", async () => {
    let release!: () => void;
    let finished = false;
    const gate = new Promise<void>((resolve) => { release = resolve; });
    const run = workspace.startWorkspaceCandidate;
    vi.spyOn(workspace, "startWorkspaceCandidate").mockImplementationOnce(async (...args) => {
      const candidate = await run(...args);
      finished = true; // no longer in pending candidates, not inside the storage commit
      await gate;
      return candidate;
    });
    values.set(WORLD_DEPLOYMENTS_PROPERTY, JSON.stringify({schema:2, deployments:[{
      kind:"workspace", schema:1, deployment_id:"court", execution_id:"e1", version:1,
      enabled:false, status:"disabled", updated_at:1, code:LOOP_CODE,
    }]}));
    const enable = setWorldDeploymentEnabled("court", true);
    await until(() => finished);
    expect(await setWorldDeploymentEnabled("court", false)).toMatchObject({ok:true, enabled:false});
    release();
    expect(await enable).toMatchObject({ok:false, reason:"REQUEST_CLOSED"});
    expect(await listWorldDeployments()).toMatchObject({deployments:[{enabled:false,status:"disabled"}]});
    expect(vi.getTimerCount()).toBe(0);
  });

  it("releases only the replaced candidate while its entry is suspended", async () => {
    let release!: () => void;
    values.set("gate", new Promise<void>((resolve) => { release = resolve; }));
    await deployWorkspaceDeployment({ deployment_id: "court", code: LOOP_CODE, execution_id: "old" });
    const stored = JSON.parse(activeBody(values));
    stored.deployments[0].code = 'world.setDynamicProperty("waiting", true); await world.getDynamicProperty("gate");' + LOOP_CODE;
    values.set(WORLD_DEPLOYMENTS_PROPERTY, JSON.stringify(stored));
    resetSubscriptionsForTests();
    const restore = restoreWorldDeployments();
    await until(() => values.get("waiting") === true);
    const replacement = await deployWorkspaceDeployment({deployment_id: "court", execution_id: "new",
      code: 'ctx.every("new",40,()=>{world.setDynamicProperty("onlynew", true)});'});
    expect(replacement).toMatchObject({ok:true,version:2});
    release();
    await restore;
    vi.advanceTimersByTime(40);
    expect(values.get("onlynew")).toBe(true);
    expect(values.get("ticks")).toBeUndefined();
    expect(vi.getTimerCount()).toBe(1);
  });

  it("does not activate a restored candidate deleted while its entry is pending", async () => {
    values.set("__barrier", new Promise<void>(() => {}));
    values.set(WORLD_DEPLOYMENTS_PROPERTY, JSON.stringify({
      schema: 2,
      deployments: [{
        deployment_id: "project",
        schema: 1,
        kind: "workspace",
        version: 1,
        code: `
          world.setDynamicProperty("__started", "yes");
          await world.getDynamicProperty("__barrier");
          ctx.every("loop", 40, () => { world.setDynamicProperty("revived", "yes"); });
        `,
        enabled: true,
        status: "ready",
        updated_at: 1,
      }],
    }));

    const restore = restoreWorldDeployments();
    await until(() => values.get("__started") === "yes");
    const removed = await removeWorldDeployment("project");
    expect(removed).toMatchObject({ ok: true, kind: "workspace", removed: true });
    await settle();
    expect(vi.getTimerCount()).toBe(0);
    values.delete("__barrier");
    await restore;
    expect(vi.getTimerCount()).toBe(0);
    expect(values.get("revived")).toBeUndefined();
    expect((await listWorldDeployments()).deployments).toEqual([]);
  });

  it("isolates one failing restore item from the others", async () => {
    values.set(WORLD_DEPLOYMENTS_PROPERTY, JSON.stringify({
      schema: 2,
      deployments: [
        {
          deployment_id: "bad",
          schema: 1,
          kind: "workspace",
          version: 1,
          code: 'throw new Error("broken");',
          enabled: true,
          status: "ready",
          updated_at: 1,
        },
        {
          deployment_id: "good",
          schema: 1,
          kind: "workspace",
          version: 1,
          code: LOOP_CODE,
          enabled: true,
          status: "ready",
          updated_at: 1,
        },
      ],
    }));
    await restoreWorldDeployments();
    expect(vi.getTimerCount()).toBe(1);
    const listed = await listWorldDeployments();
    const rows = listed.deployments as Array<Record<string, unknown>>;
    expect(rows.find((row) => row.deployment_id === "bad")).toMatchObject({
      status: "failed",
      error: "ENTRY_FAILED",
      runtime_status: "failed:ENTRY_FAILED",
    });
    expect(rows.find((row) => row.deployment_id === "good")).toMatchObject({
      status: "ready",
      runtime_status: "ready",
      active_tasks: 1,
    });
    vi.advanceTimersByTime(40);
    expect(values.get("ticks")).toBe("1");
  });

  it("restores event-started loops after reload and restarts them without stacking", async () => {
    const code = `
      const start = () => {
        ctx.stop("loop");
        ctx.every("loop", 40, () => {
          world.setDynamicProperty("ticks", String(Number(world.getDynamicProperty("ticks") ?? "0") + 1));
        });
      };
      world.afterEvents.itemUse.subscribe(() => start());
      world.afterEvents.playerSpawn.subscribe(() => start());
    `;
    await deployWorkspaceDeployment({ deployment_id: "project", code });
    expect(__listenerCount("world.afterEvents.itemUse")).toBe(1);
    expect(__listenerCount("world.afterEvents.playerSpawn")).toBe(1);
    expect(vi.getTimerCount()).toBe(0);

    __emitAfterEvent("itemUse", {});
    expect(vi.getTimerCount()).toBe(1);
    vi.advanceTimersByTime(40);
    expect(values.get("ticks")).toBe("1");

    __emitAfterEvent("playerSpawn", {});
    expect(vi.getTimerCount()).toBe(1);
    vi.advanceTimersByTime(40);
    expect(values.get("ticks")).toBe("2");

    resetSubscriptionsForTests();
    expect(__listenerCount("world.afterEvents.itemUse")).toBe(0);
    await restoreWorldDeployments();
    expect(__listenerCount("world.afterEvents.itemUse")).toBe(1);
    expect(__listenerCount("world.afterEvents.playerSpawn")).toBe(1);
    expect(vi.getTimerCount()).toBe(0);
    expect(await listWorldDeployments()).toMatchObject({
      deployments: [{ deployment_id: "project", version: 1, listeners: 2, active_tasks: 0, runtime_status: "ready" }],
    });
    __emitAfterEvent("playerSpawn", {});
    expect(vi.getTimerCount()).toBe(1);
    vi.advanceTimersByTime(40);
    expect(values.get("ticks")).toBe("3");
  });

  it("keeps workspace command execution unavailable without contacting the host", async () => {
    const client = { request: vi.fn(), notify: vi.fn(), stream: vi.fn() };
    bind(client as never);
    const result = await deployWorkspaceDeployment({
      deployment_id: "project",
      code: `
        const response = await ctx.cmd("say hello");
        world.setDynamicProperty("cmd_result", JSON.stringify(response));
        ctx.every("loop", 40, () => {});
      `,
    });
    expect(result).toMatchObject({ ok: true });
    expect(JSON.parse(String(values.get("cmd_result")))).toMatchObject({ ok: false, reason: "COMMAND_UNAVAILABLE" });
    expect(client.request).not.toHaveBeenCalled();
    expect(client.notify).not.toHaveBeenCalled();
  });

  it("publishes faults with version, execution and the restored instance identity", async () => {
    const notifications: Array<Record<string, unknown>> = [];
    bind({
      request: vi.fn(),
      notify: vi.fn(async (_method: string, payload: unknown) => {
        notifications.push(payload as Record<string, unknown>);
      }),
      stream: vi.fn(),
    } as never);
    await deployWorkspaceDeployment({
      deployment_id: "project",
      code: 'world.afterEvents.itemUse.subscribe(() => { throw new Error("boom"); });',
      player: "Alice",
      execution_id: "exec-1",
    });
    const [firstInstance] = decodeResult(encodeResult(await listWorldDeployments())).deployments as Array<Record<string, unknown>>;
    __emitAfterEvent("itemUse", {});
    await settle();
    expect(notifications).toHaveLength(1);
    expect(notifications[0]).toMatchObject({
      target: "world",
      deployment_id: "project",
      version: 1,
      execution_id: "exec-1",
      instance_id: firstInstance.runtime && (firstInstance.runtime as Record<string, unknown>).instance_id,
      phase: "event",
    });
    expect(notifications[0].instance_id).toBeTruthy();
    const active = runtimeRegistry({ player: "Alice", execution_id: "exec-1" });
    expect(active.errors).toMatchObject([{ deployment_id: "project", version: 1, execution_id: "exec-1" }]);

    // Simulate a world reload and restore: same version/execution, new instance id.
    resetSubscriptionsForTests();
    resetLifecycleForTests();
    markWorldReady();
    notifications.length = 0;
    await restoreWorldDeployments();
    const [restored] = decodeResult(encodeResult(await listWorldDeployments())).deployments as Array<Record<string, unknown>>;
    expect((restored.runtime as Record<string, unknown>).instance_id).not.toBe(
      (firstInstance.runtime as Record<string, unknown>).instance_id,
    );
    __emitAfterEvent("itemUse", {});
    await settle();
    expect(notifications).toHaveLength(1);
    expect(notifications[0]).toMatchObject({
      target: "world",
      deployment_id: "project",
      version: 1,
      execution_id: "exec-1",
    });
    expect(notifications[0].instance_id).toBe((restored.runtime as Record<string, unknown>).instance_id);
  });

  it.each(["replace", "enable"])("rechecks %s after another player uses the remaining capacity", async action => {
    let release!: () => void;
    values.set("gate", new Promise<void>(resolve => { release = resolve; }));
    const code = 'world.setDynamicProperty("entered", true); await world.getDynamicProperty("gate");'
      + 'world.afterEvents.itemUse.subscribe(() => {});' + LOOP_CODE;
    const input = { deployment_id: "old", player: "Alice", execution_id: "new", code };
    const old = { ...input, schema: 1, version: 1, kind: "workspace", enabled: false, status: "disabled",
      code: action === "enable" ? code : "return;", updated_at: 1 };
    const other = { deployment_id: "other", player: "Bob", execution_id: "private-id",
      signal: "world.afterEvents.itemUse", code: "/* private-source */" + " ".repeat(1024) };
    const otherDisabled = { ...other, schema: 1, version: 1, kind: "event", enabled: false,
      status: "disabled", updated_at: Date.now() };
    const growth = Buffer.byteLength(JSON.stringify({ ...old, code, updated_at: Date.now() }))
      - Buffer.byteLength(JSON.stringify(old));
    seedSnapshot(values, paddedRows([old], 262_144 - Buffer.byteLength(JSON.stringify(otherDisabled)) - growth));
    const pending = action === "enable" ? setWorldDeploymentEnabled("old", true) : deployWorkspaceDeployment(input);
    await until(() => values.get("entered") === true);
    expect(await deployWorldScript(other)).toMatchObject({ ok: true });
    const before = activeBody(values);
    release();
    const wire = encodeResult(await pending);
    expect(wire).not.toMatch(/private-source|Bob|private-id|instance_id/);
    expect(decodeResult(wire)).toMatchObject({ ok: false, reason: "STORAGE_BUDGET_EXCEEDED", phase: "completed",
      side_effects: "possible", persisted: false, storage_required_bytes: 262_145, storage_shortfall_bytes: 1,
      storage_limit_bytes: 262_144, deployment_storage_bytes: Buffer.byteLength(before),
      storage_remaining_bytes: 262_144 - Buffer.byteLength(before) });
    expect(activeBody(values)).toBe(before);
    expect(__listenerCount(other.signal)).toBe(1);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("keeps the single script limit distinct from shared capacity", async () => {
    const result = await deployWorkspaceDeployment({ deployment_id: "huge", code: "a".repeat(16_385) });
    expect(result).toMatchObject({ reason: "CODE_TOO_LARGE", phase: "not_started", persisted: false });
    expect(result).not.toHaveProperty("storage_shortfall_bytes");
    expect(values.size).toBe(0);
  });

  it("reports persistence when activation fails after the switch", async () => {
    vi.spyOn(workspace, "activateWorkspaceInstance").mockReturnValueOnce(false);
    const reply = await deployWorkspaceDeployment({ deployment_id: "saved", code: LOOP_CODE });
    expect(decodeResult(encodeResult(reply))).toMatchObject({ ok: false, phase: "completed", persisted: true,
      side_effects: "possible", deployment_id: "saved", version: 1 });
    expect(vi.getTimerCount()).toBe(0);
    markWorldReady();
    await restoreWorldDeployments();
    expect(vi.getTimerCount()).toBe(1);
  });

  it("migrates mixed schema 2 only on write and preserves metadata and missing fields across reload", async () => {
    const old = { schema: 1, version: 7, enabled: true, status: "ready", updated_at: 1 };
    const metadata = { entry: "src/世界.ts", compile_hash: "a".repeat(64) };
    const rows = [
      { ...old, deployment_id: "event", signal: "world.afterEvents.itemUse", code: "return;" },
      { ...old, deployment_id: "game", kind: "workspace", code: LOOP_CODE, ...metadata },
      { ...old, deployment_id: "older", kind: "workspace", code: "return;" },
    ];
    const original = JSON.stringify({ schema: 2, deployments: rows }, null, 2);
    values.set(WORLD_DEPLOYMENTS_PROPERTY, original);
    await restoreWorldDeployments();
    expect(await listWorldDeployments()).toMatchObject({ schema: 2, deployment_storage_bytes: Buffer.byteLength(original) });
    expect(values.get(WORLD_DEPLOYMENTS_PROPERTY)).toBe(original);
    expect(await deployWorldScript({ ...rows[0], kind: "event" })).toMatchObject({ ok: true, version: 8 });
    const stored = JSON.parse(activeBody(values));
    expect(stored.deployments.slice(0, 2)).toEqual(rows.slice(1));
    markWorldReady();
    await restoreWorldDeployments();
    expect(await listWorldDeployments()).toMatchObject({ schema: 2, deployments: [
      { deployment_id: "game", version: 7, runtime_status: "ready", ...metadata },
      { deployment_id: "older", version: 7, runtime_status: "ready" },
      { deployment_id: "event", version: 8, runtime_status: "ready" },
    ] });
    expect(__listenerCount("world.afterEvents.itemUse")).toBe(1);
    expect(vi.getTimerCount()).toBe(1);
  });

  it.each(["workspace", "event"])("does not expose private %s failure details on enable", async kind => {
    const record = { schema: 1, version: 1, kind, deployment_id: "saved", player: "OtherPlayer", execution_id: "private-id",
      enabled: false, status: "disabled", updated_at: 1, signal: "world.afterEvents.itemUse",
      code: kind === "workspace" ? 'throw new Error("private-message");' : "const privateSource = ;" };
    values.set(WORLD_DEPLOYMENTS_PROPERTY, JSON.stringify({ schema: 2, deployments: [record] }));
    const wire = encodeResult(await setWorldDeploymentEnabled("saved", true));
    expect(decodeResult(wire)).toMatchObject({ ok: false, reason: kind === "workspace" ? "ENTRY_FAILED" : "SYNTAX_ERROR" });
    expect(wire).not.toMatch(/private|OtherPlayer|instance_id|Unexpected token/);
  });

  it.each(["workspace", "event"])("rejects %s enable before running when timestamp growth needs one more byte", async kind => {
    const record = { schema: 1, version: 1, kind, deployment_id: "saved", enabled: false, status: "disabled",
      updated_at: 1, signal: "world.afterEvents.itemUse", code: 'world.setDynamicProperty("started",true);' };
    seedSnapshot(values, paddedRows([record], 262_133));
    const before = activeBody(values);
    const result = decodeResult(encodeResult(await setWorldDeploymentEnabled("saved", true)));
    expect(result).toMatchObject({ reason: "STORAGE_BUDGET_EXCEEDED", phase: "not_started", persisted: false,
      deployment_storage_bytes: 262_133, storage_limit_bytes: 262_144, storage_remaining_bytes: 11,
      storage_required_bytes: 262_145, storage_shortfall_bytes: 1 });
    expect(activeBody(values)).toBe(before);
    expect(values.has("started")).toBe(false);
    expect(__listenerCount(record.signal)).toBe(0);
  });
});
