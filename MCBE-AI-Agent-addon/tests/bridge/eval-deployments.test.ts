import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { world } from "@minecraft/server";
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

const values = new Map<string, unknown>();
const worldRecord = world as unknown as Record<string, unknown>;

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
  });

  afterEach(() => {
    delete worldRecord.getDynamicProperty;
    delete worldRecord.setDynamicProperty;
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
