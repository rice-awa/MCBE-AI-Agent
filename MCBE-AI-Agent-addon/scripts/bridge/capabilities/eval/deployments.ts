import type { CapabilityContext } from "../../sdk";
import { utf8ByteLength } from "../../sdk";

import { deploymentStats, registerSubscription, handleEvalUnsubscribe } from "./subscriptions";
import { currentGeneration, currentHostEpoch, onWorldReload } from "./lifecycle";

export const WORLD_DEPLOYMENTS_PROPERTY = "mcbeai:eval_deployments_v1";
export const WORLD_DEPLOYMENTS_SCHEMA = 1;
// The API reference documents out-of-bounds errors but no portable string byte
// ceiling. Keep a conservative pack-level budget and reject before writing.
export const WORLD_DEPLOYMENTS_MAX_BYTES = 24 * 1024;

export type WorldDeployment = {
  deployment_id: string;
  schema: 1;
  version: number;
  signal: string;
  code: string;
  enabled: boolean;
  status: "ready" | "failed" | "disabled";
  updated_at: number;
  error?: string;
  player?: string;
  execution_id?: string;
};

type DeploymentStore = { schema: 1; deployments: WorldDeployment[] };
type WorldStorage = {
  getDynamicProperty?: (key: string) => unknown;
  setDynamicProperty?: (key: string, value: string | undefined) => void;
  getDynamicPropertyTotalByteCount?: () => number;
  afterEvents?: { worldLoad?: { subscribe?: (callback: () => void) => unknown } };
};

const runtimeStatus = new Map<string, string>();
let recoveryHookRegistered = false;
onWorldReload(() => runtimeStatus.clear());
let lastRecoveryGeneration = -1;

function isDeployment(value: unknown): value is WorldDeployment {
  if (typeof value !== "object" || value === null) return false;
  const row = value as Record<string, unknown>;
  return (
    row.schema === WORLD_DEPLOYMENTS_SCHEMA &&
    typeof row.deployment_id === "string" &&
    /^[A-Za-z0-9_-]{1,128}$/.test(row.deployment_id) &&
    Number.isSafeInteger(row.version) &&
    (row.version as number) > 0 &&
    (row.player === undefined || typeof row.player === "string") &&
    (row.execution_id === undefined || typeof row.execution_id === "string") &&
    typeof row.signal === "string" &&
    typeof row.code === "string" &&
    typeof row.enabled === "boolean" &&
    (row.status === "ready" || row.status === "failed" || row.status === "disabled") &&
    typeof row.updated_at === "number"
  );
}

function storageOf(world: WorldStorage): DeploymentStore {
  if (typeof world.getDynamicProperty !== "function") throw new Error("world dynamic properties are unavailable");
  const raw = world.getDynamicProperty(WORLD_DEPLOYMENTS_PROPERTY);
  if (raw === undefined) return { schema: 1, deployments: [] };
  if (typeof raw !== "string" || utf8ByteLength(raw) > WORLD_DEPLOYMENTS_MAX_BYTES) {
    throw new Error("deployment record is corrupt or exceeds the storage budget");
  }
  const parsed: unknown = JSON.parse(raw);
  if (
    typeof parsed !== "object" ||
    parsed === null ||
    (parsed as Record<string, unknown>).schema !== 1 ||
    !Array.isArray((parsed as Record<string, unknown>).deployments) ||
    !(parsed as { deployments: unknown[] }).deployments.every(isDeployment)
  ) {
    throw new Error("unsupported or corrupt deployment schema");
  }
  return parsed as DeploymentStore;
}

function persist(world: WorldStorage, store: DeploymentStore): void {
  if (typeof world.setDynamicProperty !== "function" || typeof world.getDynamicProperty !== "function") {
    throw new Error("world dynamic properties are unavailable");
  }
  const serialized = JSON.stringify(store);
  if (utf8ByteLength(serialized) > WORLD_DEPLOYMENTS_MAX_BYTES) throw new Error("deployment storage budget exceeded");
  world.setDynamicProperty(WORLD_DEPLOYMENTS_PROPERTY, serialized);
  if (world.getDynamicProperty(WORLD_DEPLOYMENTS_PROPERTY) !== serialized) {
    throw new Error("deployment record read-back verification failed");
  }
}

function install(mc: Record<string, unknown>, item: WorldDeployment, commit?: () => void,
  context: CapabilityContext = { caller: { kind: "server" }, requestVersion: 2 }) {
  return registerSubscription(mc, {
    ...item, key: item.deployment_id, owner: ownerOf(item.deployment_id), owner_only: false,
  }, context, commit);
}

function ownerOf(id: string): string {
  return `world-deployment:${id}`;
}

export async function deployWorldScript(input: {
  deployment_id: string;
  signal: string;
  code: string;
  player?: string;
  execution_id?: string;
}, context?: CapabilityContext): Promise<Record<string, unknown>> {
  const generation = currentGeneration();
  const epoch = currentHostEpoch();
  const mc = await import("@minecraft/server" /* webpackIgnore: true */);
  if (generation !== currentGeneration() || epoch !== currentHostEpoch()) return { ok: false, reason: "REQUEST_CLOSED" };
  const world = mc.world as unknown as WorldStorage;
  let previousStore: DeploymentStore;
  try {
    previousStore = storageOf(world);
  } catch (error) {
    return { ok: false, reason: "STORAGE_INVALID", error: error instanceof Error ? error.message : String(error) };
  }
  if (!/^[A-Za-z0-9_-]{1,128}$/.test(input.deployment_id) || !input.signal || typeof input.code !== "string") {
    return { ok: false, reason: "INVALID_PARAMS" };
  }
  const old = previousStore.deployments.find((item) => item.deployment_id === input.deployment_id);
  const next: WorldDeployment = {
    deployment_id: input.deployment_id,
    schema: 1,
    version: (old?.version ?? 0) + 1,
    signal: input.signal,
    code: input.code,
    ...(input.player && input.execution_id ? { player: input.player, execution_id: input.execution_id } : {}),
    enabled: true,
    status: "ready",
    updated_at: Date.now(),
  };
  const nextStore = {
    schema: 1 as const,
    deployments: [...previousStore.deployments.filter((item) => item.deployment_id !== next.deployment_id), next],
  };
  if (utf8ByteLength(JSON.stringify(nextStore)) > WORLD_DEPLOYMENTS_MAX_BYTES) {
    return { ok: false, reason: "STORAGE_BUDGET_EXCEEDED" };
  }
  const result = install(mc, next, () => persist(world, nextStore), context);
  if (!result.ok) {
    if (result.reason === "STORAGE_WRITE_FAILED" || result.reason === "CANCELLED") return result;
    return { ok: false, reason: "REGISTRATION_FAILED", deployment_id: next.deployment_id, details: result };
  }
  runtimeStatus.set(next.deployment_id, "ready");
  return { ok: true, deployment_id: next.deployment_id, version: next.version, status: "ready", runtime: result.runtime };
}

export async function setWorldDeploymentEnabled(
  deploymentId: string,
  enabled: boolean
): Promise<Record<string, unknown>> {
  const generation = currentGeneration();
  const epoch = currentHostEpoch();
  const mc = await import("@minecraft/server" /* webpackIgnore: true */);
  if (generation !== currentGeneration() || epoch !== currentHostEpoch()) return { ok: false, reason: "REQUEST_CLOSED" };
  const world = mc.world as unknown as WorldStorage;
  let store: DeploymentStore;
  try {
    store = storageOf(world);
  } catch (error) {
    return { ok: false, reason: "STORAGE_INVALID", error: error instanceof Error ? error.message : String(error) };
  }
  const found = store.deployments.find((item) => item.deployment_id === deploymentId);
  if (!found) return { ok: false, reason: "NOT_FOUND" };
  const updated = {
    ...found,
    enabled,
    status: enabled ? ("ready" as const) : ("disabled" as const),
    updated_at: Date.now(),
  };
  const commit = () => persist(world, {
    schema: 1, deployments: store.deployments.map(item => item === found ? updated : item),
  });
  if (enabled) {
    const result = install(mc, updated, commit);
    if (!result.ok) return result;
    runtimeStatus.set(deploymentId, "ready");
  } else {
    try {
      commit();
    } catch (error) {
      return { ok: false, reason: "STORAGE_WRITE_FAILED", error: error instanceof Error ? error.message : String(error) };
    }
    handleEvalUnsubscribe({ key: deploymentId, owner: ownerOf(deploymentId) });
    runtimeStatus.set(deploymentId, "disabled");
  }
  return { ok: true, deployment_id: deploymentId, enabled };
}

export async function removeWorldDeployment(deploymentId: string): Promise<Record<string, unknown>> {
  const generation = currentGeneration();
  const epoch = currentHostEpoch();
  const mc = await import("@minecraft/server" /* webpackIgnore: true */);
  if (generation !== currentGeneration() || epoch !== currentHostEpoch()) return { ok: false, reason: "REQUEST_CLOSED" };
  const world = mc.world as unknown as WorldStorage;
  let store: DeploymentStore;
  try {
    store = storageOf(world);
  } catch (error) {
    return { ok: false, reason: "STORAGE_INVALID", error: error instanceof Error ? error.message : String(error) };
  }
  const next = {
    schema: 1 as const,
    deployments: store.deployments.filter((item) => item.deployment_id !== deploymentId),
  };
  if (next.deployments.length === store.deployments.length) return { ok: false, reason: "NOT_FOUND" };
  try {
    persist(world, next);
  } catch (error) {
    return { ok: false, reason: "STORAGE_WRITE_FAILED", error: error instanceof Error ? error.message : String(error) };
  }
  handleEvalUnsubscribe({ key: deploymentId, owner: ownerOf(deploymentId) });
  runtimeStatus.delete(deploymentId);
  return { ok: true, deployment_id: deploymentId, removed: true };
}

export async function listWorldDeployments(): Promise<Record<string, unknown>> {
  const mc = await import("@minecraft/server" /* webpackIgnore: true */);
  try {
    const store = storageOf(mc.world as unknown as WorldStorage);
    const storageBytes = (mc.world as unknown as WorldStorage).getDynamicPropertyTotalByteCount?.();
    const result: Record<string, unknown> = {
      ok: true,
      schema: store.schema,
      deployments: store.deployments.map((item) => listRow(item)),
    };
    if (typeof storageBytes === "number") result.storage_bytes = storageBytes;
    return result;
  } catch (error) {
    return { ok: false, reason: "STORAGE_INVALID", error: error instanceof Error ? error.message : String(error) };
  }
}

/**
 * Project only the public fields. The stored record keeps `code`, but the wire
 * value must never carry it, and MCBEWS/2 rejects `undefined` properties before
 * serialization, so optional fields are omitted instead of spread through.
 */
function listRow(item: WorldDeployment): Record<string, unknown> {
  const stats = item.enabled && item.status === "ready"
    ? deploymentStats(ownerOf(item.deployment_id), item.deployment_id, item.version, item.signal)
    : undefined;
  const failure = runtimeStatus.get(item.deployment_id);
  const row: Record<string, unknown> = {
    deployment_id: item.deployment_id,
    schema: item.schema,
    version: item.version,
    signal: item.signal,
    enabled: item.enabled,
    status: item.status,
    updated_at: item.updated_at,
    runtime_status: !item.enabled ? "disabled" : failure?.startsWith("failed:") ? failure
      : stats ? "ready" : item.status === "failed" ? "failed" : "not-restored",
    ...stats,
  };
  if (item.status === "failed") row.error = "REGISTRATION_FAILED";
  return row;
}

export async function restoreWorldDeployments(): Promise<void> {
  const generation = currentGeneration();
  if (lastRecoveryGeneration === generation) return;
  lastRecoveryGeneration = generation;
  try {
    const mc = await import("@minecraft/server" /* webpackIgnore: true */);
    if (generation !== currentGeneration()) return;
    const world = mc.world as unknown as WorldStorage;
    // Storage and activation run in one synchronous section after all imports.
    const store = storageOf(world);
    for (const item of store.deployments) {
      if (!item.enabled || item.status !== "ready") continue;
      const id = item.deployment_id;
      if (deploymentStats(ownerOf(id), id, item.version, item.signal)) continue;
      const result = install(mc, item);
      if (result.ok) {
        runtimeStatus.set(id, "ready");
        continue;
      }
      item.status = "failed";
      item.error = String(result.reason ?? "registration failed").slice(0, 240);
      runtimeStatus.set(id, `failed:${item.error}`);
      try {
        persist(world, store);
      } catch {
        runtimeStatus.set(id, "failed:status persistence failed");
      }
    }
  } catch {
    // listWorldDeployments reports invalid storage without a synthetic deployment ID.
  }
}

/** @internal Reset recovery bookkeeping between isolated tests. */
export function resetDeploymentStateForTests(): void {
  runtimeStatus.clear();
  recoveryHookRegistered = false;
  lastRecoveryGeneration = -1;
}

export function registerWorldDeploymentRecovery(): void {
  if (recoveryHookRegistered) return;
  recoveryHookRegistered = true;
  void import("@minecraft/server" /* webpackIgnore: true */)
    .then((mc) => {
      const signal = (mc.world as unknown as WorldStorage).afterEvents?.worldLoad;
      if (typeof signal?.subscribe === "function")
        signal.subscribe(() => {
          void restoreWorldDeployments();
        });
      mc.system.runTimeout(() => void restoreWorldDeployments(), 1);
    })
    .catch(() => {
      recoveryHookRegistered = false;
    });
}
