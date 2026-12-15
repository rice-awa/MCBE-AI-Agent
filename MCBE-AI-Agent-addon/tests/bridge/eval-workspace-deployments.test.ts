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
import {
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
    delete worldRecord.getDynamicPropertyTotalByteCount;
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
    const stored = JSON.parse(String(values.get(WORLD_DEPLOYMENTS_PROPERTY))) as {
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

  it("enforces the shared 24 KiB UTF-8 budget at the exact boundary", async () => {
    const baseCode = "a".repeat(8000);
    const base = {
      deployment_id: "base",
      schema: 1,
      kind: "event",
      version: 1,
      signal: "world.afterEvents.itemUse",
      code: baseCode,
      enabled: true,
      status: "ready",
      updated_at: 1,
    };
    values.set(WORLD_DEPLOYMENTS_PROPERTY, JSON.stringify({ schema: 2, deployments: [base] }));

    const prefix = "/*";
    const suffix = "*/return;";
    const probe = {
      deployment_id: "fit",
      schema: 1,
      kind: "workspace",
      version: 1,
      code: "",
      enabled: true,
      status: "ready",
      updated_at: Date.now(),
    };
    const overhead = Buffer.byteLength(JSON.stringify({ schema: 2, deployments: [base, probe] }), "utf8");
    const remaining = WORLD_DEPLOYMENTS_MAX_BYTES - overhead;
    const fixedBytes = Buffer.byteLength(prefix + suffix, "utf8");
    const multibyte = Math.floor((remaining - fixedBytes) / 3);
    const remainder = remaining - fixedBytes - multibyte * 3;
    const exactCode = prefix + "界".repeat(multibyte) + "a".repeat(remainder) + suffix;
    expect(Buffer.byteLength(exactCode, "utf8")).toBeLessThanOrEqual(16384);
    const exactBytes = Buffer.byteLength(
      JSON.stringify({ schema: 2, deployments: [base, { ...probe, code: exactCode }] }),
      "utf8",
    );
    expect(exactBytes).toBe(WORLD_DEPLOYMENTS_MAX_BYTES);

    await expect(deployWorkspaceDeployment({ deployment_id: "fit", code: exactCode }))
      .resolves.toMatchObject({ ok: true, kind: "workspace", version: 1 });
    const stored = String(values.get(WORLD_DEPLOYMENTS_PROPERTY));
    expect(Buffer.byteLength(stored, "utf8")).toBe(WORLD_DEPLOYMENTS_MAX_BYTES);

    const oversizedCode = prefix + "界".repeat(multibyte) + "a".repeat(remainder + 1) + suffix;
    const over = await deployWorkspaceDeployment({ deployment_id: "fit", code: oversizedCode });
    expect(over).toMatchObject({ ok: false, reason: "STORAGE_BUDGET_EXCEEDED" });
    expect(String(values.get(WORLD_DEPLOYMENTS_PROPERTY))).toBe(stored);
  });

  it("reports unknown schema, corrupt data and oversized raw records without overwriting", async () => {
    for (const raw of [
      "not-json",
      JSON.stringify({ schema: 3, deployments: [] }),
      JSON.stringify({ schema: 1, deployments: [{ deployment_id: "x" }] }),
      JSON.stringify({ schema: 1, deployments: [] }).padEnd(WORLD_DEPLOYMENTS_MAX_BYTES + 1, " "),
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
      code: 'throw new Error("candidate failed");',
    });
    expect(failed).toMatchObject({ ok: false, reason: "ENTRY_FAILED" });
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

  it("restores a persisted read-back mismatch and reports unknown when rollback cannot be confirmed", async () => {
    await deployWorkspaceDeployment({ deployment_id: "project", code: 'ctx.every("loop", 40, () => {});' });
    const stored = String(values.get(WORLD_DEPLOYMENTS_PROPERTY));

    const originalSet = worldRecord.setDynamicProperty as (key: string, value: unknown) => void;
    // First write is corrupted by the engine; the rollback write restores the old record.
    let writes = 0;
    worldRecord.setDynamicProperty = (key: string, value: unknown) => {
      writes += 1;
      if (writes === 1) originalSet(key, "corrupted-read-back");
      else originalSet(key, value);
    };
    const mismatch = await deployWorkspaceDeployment({ deployment_id: "project", code: 'ctx.every("new", 40, () => {});' });
    worldRecord.setDynamicProperty = originalSet;
    expect(mismatch).toMatchObject({ ok: false, reason: "STORAGE_WRITE_FAILED" });
    expect(values.get(WORLD_DEPLOYMENTS_PROPERTY)).toBe(stored);
    expect(vi.getTimerCount()).toBe(1);

    let rollbackBroken = 0;
    worldRecord.setDynamicProperty = (key: string, value: unknown) => {
      rollbackBroken += 1;
      originalSet(key, rollbackBroken === 1 ? "corrupted-read-back" : "rollback-also-broken");
    };
    const unknown = await deployWorkspaceDeployment({ deployment_id: "project", code: 'ctx.every("again", 40, () => {});' });
    worldRecord.setDynamicProperty = originalSet;
    expect(unknown).toMatchObject({ ok: false, reason: "STORAGE_STATE_UNKNOWN" });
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
      code: LOOP_CODE,
    });
    // Keep only the world dynamic property: drop runtime instances and host client.
    resetSubscriptionsForTests();
    resetHostClientForTests();
    expect(vi.getTimerCount()).toBe(0);
    expect(handleEvalRegistry().size).toBe(0);

    await restoreWorldDeployments();
    await restoreWorldDeployments();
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

  it("does not revive disabled or deleted deployments after reload", async () => {
    await deployWorkspaceDeployment({ deployment_id: "project", code: LOOP_CODE });
    await setWorldDeploymentEnabled("project", false);
    expect(vi.getTimerCount()).toBe(0);
    resetSubscriptionsForTests();
    await restoreWorldDeployments();
    expect(vi.getTimerCount()).toBe(0);
    expect(await listWorldDeployments()).toMatchObject({
      deployments: [{ deployment_id: "project", enabled: false, status: "disabled", runtime_status: "disabled" }],
    });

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
    const stored = JSON.parse(String(values.get(WORLD_DEPLOYMENTS_PROPERTY))) as {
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
});
