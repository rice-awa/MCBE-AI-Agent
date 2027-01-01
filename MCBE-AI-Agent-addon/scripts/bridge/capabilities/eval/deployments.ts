import type { CapabilityContext } from "../../sdk";
import { utf8ByteLength } from "../../sdk";

import { deploymentStats, registerSubscription, handleEvalUnsubscribe } from "./subscriptions";
import { currentGeneration, currentHostEpoch, onWorldReload } from "./lifecycle";
import {
  activateWorkspaceInstance,
  cancelPendingWorkspaceCandidates,
  loadWorkspaceModule,
  releaseWorkspaceInstance,
  resetWorkspaceDeploymentsForTests,
  startWorkspaceCandidate,
  trackWorkspaceCandidate,
  workspaceInstanceFor,
  workspaceStats,
} from "./workspaceDeployments";
import {
  failureFrom, readSnapshot, StorageFailure, usage, WORLD_DEPLOYMENTS_MAX_BYTES, writeSnapshot,
  type Snapshot, type WorldStorage,
} from "./deploymentStorage";

export { WORLD_DEPLOYMENTS_MAX_BYTES, WORLD_DEPLOYMENTS_PROPERTY } from "./deploymentStorage";
export const WORLD_DEPLOYMENTS_SCHEMA = 2;
export const WORLD_DEPLOYMENTS_LEGACY_SCHEMA = 1;

export type EventDeployment = {
  deployment_id: string;
  schema: 1;
  kind?: "event";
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

export type WorkspaceDeployment = {
  deployment_id: string;
  schema: 1;
  kind: "workspace";
  entry?: string;
  compile_hash?: string;
  version: number;
  code: string;
  enabled: boolean;
  status: "ready" | "failed" | "disabled";
  updated_at: number;
  error?: string;
  player?: string;
  execution_id?: string;
};

type WorkspaceInput = Pick<WorkspaceDeployment,
  "deployment_id" | "code" | "player" | "execution_id" | "entry" | "compile_hash">;

export type WorldDeployment = EventDeployment | WorkspaceDeployment;

type DeploymentStore = { schema: 2; deployments: WorldDeployment[] };
type LoadedStore = Snapshot & { schema: 1 | 2; deployments: WorldDeployment[] };

const DEPLOYMENT_ID = /^[A-Za-z0-9_-]{1,128}$/;
const SAFE_ERROR_CODE = /^[A-Z][A-Z0-9_]{0,63}$/;

type RestoreFailure = { instanceId: string; reason: string };
const runtimeStatus = new Map<string, string | RestoreFailure>();

function statusText(id: string) {
  const status = runtimeStatus.get(id);
  return typeof status === "object" ? `failed:${status.reason}` : status;
}

export function restoreFailureFor(id: unknown, instance: unknown) {
  const status = typeof id === "string" && runtimeStatus.get(id);
  return typeof status === "object" && status.instanceId === instance ? status.reason : undefined;
}
const enabling = new Map<string, { identity: string; token: symbol; result: Promise<Record<string, unknown>> }>();
let recoveryHookRegistered = false;
let lastRecoveryGeneration = -1;
let storageUncertain = false;
let storageQueue: Promise<void> = Promise.resolve();

onWorldReload(() => {
  runtimeStatus.clear();
  enabling.clear();
  storageUncertain = false;
});

/** Serialize every mutation of the shared world deployment record. */
function withStorageLock<T>(task: () => Promise<T> | T): Promise<T> {
  const result = storageQueue.then(task, task);
  storageQueue = result.then(
    () => undefined,
    () => undefined,
  );
  return result;
}

function isCommonRecord(row: Record<string, unknown>): boolean {
  return (
    row.schema === 1 &&
    typeof row.deployment_id === "string" &&
    DEPLOYMENT_ID.test(row.deployment_id) &&
    Number.isSafeInteger(row.version) &&
    (row.version as number) > 0 &&
    typeof row.code === "string" &&
    (row.player === undefined || typeof row.player === "string") &&
    (row.execution_id === undefined || typeof row.execution_id === "string") &&
    (row.error === undefined || typeof row.error === "string") &&
    typeof row.enabled === "boolean" &&
    (row.status === "ready" || row.status === "failed" || row.status === "disabled") &&
    Number.isFinite(row.updated_at)
  );
}

function workspaceMetadata(value: { entry?: unknown; compile_hash?: unknown }) {
  const { entry, compile_hash } = value;
  if (compile_hash !== undefined && (typeof compile_hash !== "string" || !/^[0-9a-f]{64}$/.test(compile_hash))) {
    return null;
  }
  if (entry === undefined) return { entry, compile_hash };
  // Match workspace_entry() in services/agent/export/compiler.py, including Path normalization.
  if (typeof entry !== "string" || /[\\:"*?\x00-\x1f]/.test(entry)) return null;
  const path = entry.trim();
  if (path.startsWith("/")) return null;
  const parts = path.split("/").filter(part => part && part !== ".");
  const name = parts[parts.length - 1];
  if (!name || parts.includes("..") || name.endsWith(".d.ts") || name.endsWith(".d.mts")) return null;
  if (!/\.(ts|tsx|mts|js|mjs|jsx)$/.test(name.replace(/^\.+/, ""))) return null;
  return { entry: parts.join("/"), compile_hash };
}

function isDeployment(value: unknown, legacy = false): value is WorldDeployment {
  if (typeof value !== "object" || value === null) return false;
  const row = value as Record<string, unknown>;
  if (!isCommonRecord(row)) return false;
  if (row.kind !== undefined && row.kind !== "event" && row.kind !== "workspace") return false;
  if (legacy && row.kind === "workspace") return false;
  if (row.kind === "workspace") return workspaceMetadata(row) !== null;
  return typeof row.signal === "string";
}

function validDeployments(rows: unknown, legacy = false): rows is WorldDeployment[] {
  if (!Array.isArray(rows)) return false;
  // Replacing an ambiguous ID would silently discard one of the saved records.
  const ids = new Set<string>();
  for (const row of rows) {
    if (!isDeployment(row, legacy) || ids.has(row.deployment_id)) return false;
    ids.add(row.deployment_id);
  }
  return true;
}

function invalidStorage() {
  // Parsing and engine exceptions can include snippets of another player's code.
  return { ok: false as const, reason: "STORAGE_INVALID", error: "deployment storage is invalid or unreadable" };
}

function storageOf(world: WorldStorage): LoadedStore {
  const snapshot = readSnapshot(world);
  if (snapshot.root === undefined) return { ...snapshot, schema: WORLD_DEPLOYMENTS_SCHEMA, deployments: [] };
  const row = JSON.parse(snapshot.body);
  const legacy = !snapshot.group && row?.schema === WORLD_DEPLOYMENTS_LEGACY_SCHEMA;
  if ((!legacy && row?.schema !== WORLD_DEPLOYMENTS_SCHEMA) || !validDeployments(row.deployments, legacy)) {
    throw new Error("unsupported or corrupt deployment schema");
  }
  return { ...snapshot, schema: row.schema, deployments: row.deployments };
}

function serialize(deployments: WorldDeployment[]): string {
  return JSON.stringify({ schema: WORLD_DEPLOYMENTS_SCHEMA, deployments } satisfies DeploymentStore);
}

// Reserve each row independently: even a legacy timestamp can grow on disable.
export function deploymentCapacity(body: string, deployments: WorldDeployment[], limit: number) {
  const updated_at = Date.now();
  const largest = deployments.map((item): WorldDeployment => {
    if (!item.enabled) return item;
    const disabled = { ...item, enabled: false, status: "disabled" as const, updated_at };
    return utf8ByteLength(JSON.stringify(disabled)) > utf8ByteLength(JSON.stringify(item)) ? disabled : item;
  });
  const required = utf8ByteLength(serialize(largest));
  return { ...usage(body, limit), storage_required_bytes: required, storage_shortfall_bytes: Math.max(0, required - limit) };
}

function admissionFailure(store: LoadedStore, deployments: WorldDeployment[]) {
  const capacity = deploymentCapacity(store.body, deployments, WORLD_DEPLOYMENTS_MAX_BYTES);
  if (capacity.storage_shortfall_bytes > 0) {
    return { ok: false as const, reason: "STORAGE_BUDGET_EXCEEDED", ...capacity,
      phase: "not_started", persisted: false, side_effects: "none",
      error: "deployment storage budget exceeded including space reserved for disabling deployments" };
  }
}

function disableFailure(error: unknown) {
  if (error instanceof StorageFailure && error.reason === "STORAGE_BUDGET_EXCEEDED") {
    return { ...failureFrom(error),
      error: "Cannot save disabled state. Running tasks remain active; delete an unused deployment to free space and retry." };
  }
  return failureFrom(error);
}

function writeStore(world: WorldStorage, deployments: WorldDeployment[], previous: LoadedStore): void {
  if (!validDeployments(deployments)) {
    throw new StorageFailure("STORAGE_WRITE_FAILED", "invalid deployment candidate");
  }
  const body = serialize(deployments);
  const required = utf8ByteLength(body);
  if (required > WORLD_DEPLOYMENTS_MAX_BYTES) {
    throw new StorageFailure("STORAGE_BUDGET_EXCEEDED", "deployment storage budget exceeded", {
      ...usage(previous.body), storage_required_bytes: required, storage_shortfall_bytes: required - WORLD_DEPLOYMENTS_MAX_BYTES,
    });
  }
  try {
    writeSnapshot(world, previous, body, serialize([]));
  } catch (error) {
    if (error instanceof StorageFailure && error.reason === "STORAGE_STATE_UNKNOWN") storageUncertain = true;
    throw error;
  }
}

function workspaceCommitFailure(result: Record<string, unknown>, id: string, version: number) {
  const saved = result.persisted === true;
  const payload: Record<string, unknown> = {
    ok: false, reason: result.reason, phase: "completed", side_effects: "possible",
    persisted: result.reason === "STORAGE_STATE_UNKNOWN" ? "unknown" : saved,
    error: { code: result.reason, message: result.error },
    ...(result.previous_verified === true ? { previous_verified: true } : {}),
    ...(saved ? { deployment_id: id, version } : {}),
  };
  for (const key of ["deployment_storage_bytes", "storage_limit_bytes", "storage_remaining_bytes",
    "storage_required_bytes", "storage_shortfall_bytes"]) {
    if (typeof result[key] === "number") payload[key] = result[key];
  }
  return payload;
}

function storageUnavailable(): Record<string, unknown> | undefined {
  if (!storageUncertain) return undefined;
  return {
    ok: false,
    reason: "STORAGE_STATE_UNKNOWN",
    persisted: "unknown",
    error: "deployment storage state is unknown; reload the world before retrying",
  };
}

function install(
  mc: Record<string, unknown>,
  item: EventDeployment,
  commit?: () => void,
  context: CapabilityContext = { caller: { kind: "server" }, requestVersion: 2 },
) {
  return registerSubscription(
    mc,
    { ...item, kind: "event", key: item.deployment_id, owner: ownerOf(item.deployment_id), owner_only: false },
    context,
    commit,
  );
}

function ownerOf(id: string): string {
  return `world-deployment:${id}`;
}

function eventRecord(
  input: { deployment_id: string; signal: string; code: string; player?: string; execution_id?: string },
  version: number,
): EventDeployment {
  return {
    deployment_id: input.deployment_id,
    schema: 1,
    kind: "event",
    version,
    signal: input.signal,
    code: input.code,
    ...(input.player && input.execution_id ? { player: input.player, execution_id: input.execution_id } : {}),
    enabled: true,
    status: "ready",
    updated_at: Date.now(),
  };
}

function workspaceRecord(input: WorkspaceInput, version: number): WorkspaceDeployment {
  return {
    deployment_id: input.deployment_id,
    schema: 1,
    kind: "workspace",
    version,
    code: input.code,
    ...(input.entry !== undefined ? { entry: input.entry } : {}),
    ...(input.compile_hash !== undefined ? { compile_hash: input.compile_hash } : {}),
    ...(input.player ? { player: input.player } : {}),
    ...(input.execution_id ? { execution_id: input.execution_id } : {}),
    enabled: true,
    status: "ready",
    updated_at: Date.now(),
  };
}

export async function deployWorldScript(input: {
  deployment_id: string;
  signal?: string;
  code: string;
  kind?: "event" | "workspace";
  entry?: unknown;
  compile_hash?: unknown;
  player?: string;
  execution_id?: string;
}, context?: CapabilityContext): Promise<Record<string, unknown>> {
  const kind = input.kind ?? "event";
  if (kind === "workspace") {
    const metadata = workspaceMetadata(input);
    if (!metadata) return { ok: false, reason: "INVALID_PARAMS" };
    return withAdmission(input.deployment_id, valid => deployWorkspaceScript({ ...input, ...metadata }, valid));
  }
  return deployEventScript({ ...input, signal: input.signal ?? "" }, context);
}

async function deployEventScript(input: {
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
  if (!DEPLOYMENT_ID.test(input.deployment_id) || !input.signal || typeof input.code !== "string") {
    return { ok: false, reason: "INVALID_PARAMS" };
  }
  const world = mc.world as unknown as WorldStorage;
  return withStorageLock(() => {
    if (generation !== currentGeneration() || epoch !== currentHostEpoch()) return { ok: false, reason: "REQUEST_CLOSED" };
    const unavailable = storageUnavailable();
    if (unavailable) return unavailable;
    let previousStore: LoadedStore;
    try {
      previousStore = storageOf(world);
    } catch {
      return invalidStorage();
    }
    const old = previousStore.deployments.find((item) => item.deployment_id === input.deployment_id);
    if (old && old.kind === "workspace") {
      return {
        ok: false,
        reason: "KIND_CONFLICT",
        error: "deployment_id is already used by a workspace deployment",
      };
    }
    const next = eventRecord(input, (old?.version ?? 0) + 1);
    const deployments = [
      ...previousStore.deployments.filter((item) => item.deployment_id !== next.deployment_id),
      next,
    ];
    const rejected = admissionFailure(previousStore, deployments);
    if (rejected) return rejected;
    const result = install(mc, next, () => writeStore(world, deployments, previousStore), context);
    if (!result.ok) {
      const reason = typeof result.reason === "string" ? result.reason : "";
      if (
        reason === "STORAGE_WRITE_FAILED" ||
        reason === "STORAGE_STATE_UNKNOWN" ||
        reason === "STORAGE_BUDGET_EXCEEDED" ||
        reason === "CANCELLED"
      ) {
        return result;
      }
      return { ok: false, reason: "REGISTRATION_FAILED", deployment_id: next.deployment_id, details: result };
    }
    runtimeStatus.set(next.deployment_id, "ready");
    return { ok: true, deployment_id: next.deployment_id, version: next.version, status: "ready", runtime: result.runtime };
  });
}

export async function deployWorkspaceDeployment(
  input: WorkspaceInput, context?: CapabilityContext,
): Promise<Record<string, unknown>> {
  return deployWorldScript({ ...input, kind: "workspace" }, context);
}

// Module imports can yield before the runner takes ownership of cancellation.
async function withAdmission<T>(id: string, start: (valid: () => boolean) => Promise<T>): Promise<T> {
  let valid = true;
  const finish = trackWorkspaceCandidate(id, () => { valid = false; });
  try {
    return await start(() => valid);
  } finally {
    finish();
  }
}

async function deployWorkspaceScript(
  input: WorkspaceInput, valid: () => boolean,
): Promise<Record<string, unknown>> {
  const generation = currentGeneration();
  const epoch = currentHostEpoch();
  if (!DEPLOYMENT_ID.test(input.deployment_id) || typeof input.code !== "string" || !input.code.trim()) {
    return { ok: false, reason: "INVALID_PARAMS" };
  }
  let mc: Record<string, unknown>;
  try {
    mc = await loadWorkspaceModule();
  } catch {
    return {
      ok: false,
      reason: "EVAL_UNAVAILABLE",
      error: { code: "EVAL_UNAVAILABLE", message: "@minecraft/server is unavailable" },
    };
  }
  if (generation !== currentGeneration() || epoch !== currentHostEpoch()) return { ok: false, reason: "REQUEST_CLOSED" };
  const world = mc.world as unknown as WorldStorage;

  // Reject conflicts and storage problems before running any candidate code.
  const precheck = await withStorageLock(() => {
    const unavailable = storageUnavailable();
    if (unavailable) return { ok: false as const, result: unavailable };
    let loaded: LoadedStore;
    try {
      loaded = storageOf(world);
    } catch {
      return { ok: false as const, result: invalidStorage() };
    }
    const existing = loaded.deployments.find((item) => item.deployment_id === input.deployment_id);
    if (existing && existing.kind !== "workspace") {
      return {
        ok: false as const,
        result: {
          ok: false,
          reason: "KIND_CONFLICT",
          error: "deployment_id is already used by an event deployment",
        },
      };
    }
    const record = workspaceRecord(input, (existing?.version ?? 0) + 1);
    const deployments = [
      ...loaded.deployments.filter((item) => item.deployment_id !== input.deployment_id),
      record,
    ];
    const rejected = admissionFailure(loaded, deployments);
    if (rejected) return { ok: false as const, result: rejected };
    if (!valid() || generation !== currentGeneration() || epoch !== currentHostEpoch()) {
      return { ok: false as const, result: {ok: false, reason: "REQUEST_CLOSED",
        phase: "not_started", persisted: false, side_effects: "none"} };
    }
    return {
      ok: true as const,
      started: startWorkspaceCandidate(mc, record, generation),
      base: existing
        ? { version: existing.version, execution: existing.execution_id, enabled: existing.enabled, status: existing.status }
        : null,
    };
  });
  if (!precheck.ok) return precheck.result;

  const started = await precheck.started;
  if (!started.ok) {
    return { ok: false, reason: started.reason, error: { code: started.reason, message: started.message },
      phase: started.entered ? "running" : "not_started", side_effects: started.entered ? "possible" : "none", persisted: false };
  }
  const candidate = started.instance;

  const committed = await withStorageLock(() => {
    if (!valid() || !candidate.timerOwner.live() || generation !== currentGeneration() || epoch !== currentHostEpoch()) {
      return { ok: false as const, reason: "REQUEST_CLOSED", error: "request closed" };
    }
    const unavailable = storageUnavailable();
    if (unavailable) return { ok: false as const, ...unavailable };
    let loaded: LoadedStore;
    try {
      loaded = storageOf(world);
    } catch {
      return invalidStorage();
    }
    const existing = loaded.deployments.find((item) => item.deployment_id === input.deployment_id);
    if (existing && existing.kind !== "workspace") {
      return {
        ok: false as const,
        reason: "KIND_CONFLICT",
        error: "deployment_id is already used by an event deployment",
      };
    }
    const base = precheck.base;
    if (
      (base === null) !== (existing === undefined) ||
      (existing &&
        base &&
        (existing.version !== base.version || existing.execution_id !== base.execution ||
          existing.enabled !== base.enabled ||
          existing.status !== base.status))
    ) {
      return {
        ok: false as const,
        reason: "REQUEST_CLOSED",
        error: "deployment changed concurrently; candidate was not activated",
      };
    }
    const version = (existing?.version ?? 0) + 1;
    const record = workspaceRecord(input, version);
    const deployments = [
      ...loaded.deployments.filter((item) => item.deployment_id !== input.deployment_id),
      record,
    ];
    const rejected = admissionFailure(loaded, deployments);
    if (rejected) return rejected;
    try {
      writeStore(world, deployments, loaded);
    } catch (error) {
      return failureFrom(error);
    }
    // Keep the candidate identity aligned with the version that was saved.
    candidate.version = version;
    candidate.health.identity.version = version;
    const previous = workspaceInstanceFor(input.deployment_id);
    if (previous) releaseWorkspaceInstance(previous, "replaced");
    if (!activateWorkspaceInstance(candidate)) {
      releaseWorkspaceInstance(candidate, "stopped");
      return { ok: false as const, reason: "REQUEST_CLOSED", error: "request closed", persisted: true };
    }
    runtimeStatus.set(input.deployment_id, "ready");
    return { ok: true as const, version };
  });
  if (!committed.ok) {
    releaseWorkspaceInstance(candidate, "stopped");
    return workspaceCommitFailure(committed, input.deployment_id, candidate.version);
  }
  return {
    ok: true,
    kind: "workspace",
    deployment_id: input.deployment_id,
    version: committed.version,
    status: "ready",
    persistent: true,
    restore_on_reload: true,
    runtime: candidate.timerOwner.summary(),
  };
}

export async function setWorldDeploymentEnabled(
  deploymentId: string,
  enabled: boolean,
): Promise<Record<string, unknown>> {
  if (enabled) return withAdmission(deploymentId, valid => changeEnabled(deploymentId, true, valid));
  return changeEnabled(deploymentId, false, () => true);
}

async function changeEnabled(
  deploymentId: string, enabled: boolean, valid: () => boolean,
): Promise<Record<string, unknown>> {
  const generation = currentGeneration();
  const epoch = currentHostEpoch();
  const mc = await import("@minecraft/server" /* webpackIgnore: true */);
  if (generation !== currentGeneration() || epoch !== currentHostEpoch()) return { ok: false, reason: "REQUEST_CLOSED" };
  const world = mc.world as unknown as WorldStorage;
  const found = await withStorageLock(() => {
    const unavailable = storageUnavailable();
    if (unavailable) return { ok: false as const, result: unavailable };
    let store: LoadedStore;
    try {
      store = storageOf(world);
    } catch {
      return { ok: false as const, result: invalidStorage() };
    }
    const item = store.deployments.find((row) => row.deployment_id === deploymentId);
    if (!item) return { ok: false as const, result: { ok: false, reason: "NOT_FOUND" } };
    return { ok: true as const, kind: item.kind === "workspace" ? ("workspace" as const) : ("event" as const) };
  });
  if (!found.ok) return found.result;

  if (found.kind === "workspace") {
    return setWorkspaceDeploymentEnabled(mc, world, deploymentId, enabled, generation, epoch, valid);
  }

  return withStorageLock(() => {
    if (generation !== currentGeneration() || epoch !== currentHostEpoch()) return { ok: false, reason: "REQUEST_CLOSED" };
    const unavailable = storageUnavailable();
    if (unavailable) return unavailable;
    let store: LoadedStore;
    try {
      store = storageOf(world);
    } catch {
      return invalidStorage();
    }
    const item = store.deployments.find((row) => row.deployment_id === deploymentId);
    if (!item) return { ok: false, reason: "NOT_FOUND" };
    if (item.kind === "workspace") return { ok: false, reason: "KIND_CONFLICT" };
    const updated: EventDeployment = {
      ...item,
      enabled,
      status: enabled ? "ready" : "disabled",
      updated_at: Date.now(),
    };
    const deployments = store.deployments.map((row) => (row === item ? updated : row));
    if (enabled) {
      if (!valid()) return { ok: false, reason: "REQUEST_CLOSED" };
      const rejected = admissionFailure(store, deployments);
      if (rejected) return rejected;
      const result = install(mc, updated, () => writeStore(world, deployments, store));
      if (!result.ok) {
        if (typeof result.reason === "string" && result.reason.startsWith("STORAGE_")) return result;
        // A different player may be enabling this saved script. Keep compiler details private.
        return { ok: false, reason: result.reason };
      }
      runtimeStatus.set(deploymentId, "ready");
    } else {
      try {
        writeStore(world, deployments, store);
      } catch (error) {
        return disableFailure(error);
      }
      handleEvalUnsubscribe({ key: deploymentId, owner: ownerOf(deploymentId) });
      runtimeStatus.set(deploymentId, "disabled");
    }
    return { ok: true, kind: "event", deployment_id: deploymentId, enabled,
      ...(!enabled && item.execution_id ? { stopped_execution_id: item.execution_id } : {}) };
  });
}

async function setWorkspaceDeploymentEnabled(
  mc: Record<string, unknown>,
  world: WorldStorage,
  deploymentId: string,
  enabled: boolean,
  generation: number,
  epoch: number,
  valid: () => boolean,
): Promise<Record<string, unknown>> {
  if (!enabled) {
    return withStorageLock(() => {
      if (generation !== currentGeneration() || epoch !== currentHostEpoch()) return { ok: false, reason: "REQUEST_CLOSED" };
      const unavailable = storageUnavailable();
      if (unavailable) return unavailable;
      let store: LoadedStore;
      try {
        store = storageOf(world);
      } catch {
        return invalidStorage();
      }
      const item = store.deployments.find((row) => row.deployment_id === deploymentId);
      if (!item) return { ok: false, reason: "NOT_FOUND" };
      if (item.kind !== "workspace") return { ok: false, reason: "KIND_CONFLICT" };
      const updated: WorkspaceDeployment = {
        ...item,
        enabled: false,
        status: "disabled",
        updated_at: Date.now(),
      };
      const deployments = store.deployments.map((row) => (row === item ? updated : row));
      try {
        writeStore(world, deployments, store);
      } catch (error) {
        return disableFailure(error);
      }
      enabling.delete(deploymentId);
      cancelPendingWorkspaceCandidates(deploymentId, "stopped");
      const instance = workspaceInstanceFor(deploymentId);
      if (instance) releaseWorkspaceInstance(instance, "stopped");
      runtimeStatus.set(deploymentId, "disabled");
      return { ok: true, kind: "workspace", deployment_id: deploymentId, enabled: false,
        ...(item.execution_id ? { stopped_execution_id: item.execution_id } : {}) };
    });
  }

  let workspaceMc: Record<string, unknown>;
  try {
    workspaceMc = await loadWorkspaceModule();
  } catch {
    workspaceMc = mc;
  }
  const pre = await withStorageLock(() => {
    if (!valid() || generation !== currentGeneration() || epoch !== currentHostEpoch()) {
      return { ok: false as const, result: { ok: false, reason: "REQUEST_CLOSED" } };
    }
    const unavailable = storageUnavailable();
    if (unavailable) return { ok: false as const, result: unavailable };
    let store: LoadedStore;
    try {
      store = storageOf(world);
    } catch {
      return { ok: false as const, result: invalidStorage() };
    }
    const item = store.deployments.find((row) => row.deployment_id === deploymentId);
    if (!item) return { ok: false as const, result: { ok: false, reason: "NOT_FOUND" } };
    if (item.kind !== "workspace") return { ok: false as const, result: { ok: false, reason: "KIND_CONFLICT" } };
    if (item.enabled && item.status === "ready") {
      // Already enabled, including while recovery owns the entry. Never run it twice.
      return { ok: false as const, result: {ok: true, kind: "workspace", enabled: true,
        deployment_id: deploymentId, version: item.version, status: item.status} };
    }
    const identity = JSON.stringify([generation, epoch, item.version, item.execution_id, item.enabled, item.status]);
    const previous = enabling.get(deploymentId);
    if (previous?.identity === identity) return { result: previous.result };
    const rejected = admissionFailure(store, store.deployments.map(row => row === item
      ? { ...item, enabled: true, status: "ready", updated_at: Date.now() } : row));
    if (rejected) return { result: rejected };
    const token = Symbol();
    const result = finishWorkspaceEnable(world, deploymentId, generation, epoch, item, token,
      startWorkspaceCandidate(workspaceMc, item, generation));
    const entry = { identity, token, result };
    enabling.set(deploymentId, entry);
    const release = () => { if (enabling.get(deploymentId) === entry) enabling.delete(deploymentId); };
    void result.then(release, release);
    // Do not return the promise itself from the lock: disable/delete must be able to run now.
    return { result };
  });
  return pre.result;
}

async function finishWorkspaceEnable(
  world: WorldStorage, deploymentId: string, generation: number, epoch: number,
  record: WorkspaceDeployment, token: symbol, start: ReturnType<typeof startWorkspaceCandidate>,
): Promise<Record<string, unknown>> {
  const started = await start;
  if (!started.ok) {
    return { ok: false, reason: started.reason, error: { code: started.reason, message: "saved workspace entry failed" },
      phase: started.entered ? "running" : "not_started", side_effects: started.entered ? "possible" : "none", persisted: false };
  }
  const candidate = started.instance;
  const committed = await withStorageLock(() => {
    if (!candidate.timerOwner.live() || generation !== currentGeneration() || epoch !== currentHostEpoch()
        || enabling.get(deploymentId)?.token !== token) {
      return { ok: false as const, reason: "REQUEST_CLOSED", error: "request closed" };
    }
    const unavailable = storageUnavailable();
    if (unavailable) return { ok: false as const, ...unavailable };
    let store: LoadedStore;
    try {
      store = storageOf(world);
    } catch {
      return invalidStorage();
    }
    const item = store.deployments.find((row) => row.deployment_id === deploymentId);
    if (!item) return { ok: false as const, reason: "NOT_FOUND", error: "deployment was removed" };
    if (item.kind !== "workspace") {
      return { ok: false as const, reason: "KIND_CONFLICT", error: "deployment kind changed" };
    }
    if (item.version !== record.version || item.execution_id !== record.execution_id
        || item.enabled !== record.enabled || item.status !== record.status) {
      return { ok: false as const, reason: "REQUEST_CLOSED", error: "deployment version changed" };
    }
    const updated: WorkspaceDeployment = {
      ...item,
      enabled: true,
      status: "ready",
      updated_at: Date.now(),
    };
    const deployments = store.deployments.map((row) => (row === item ? updated : row));
    const rejected = admissionFailure(store, deployments);
    if (rejected) return rejected;
    try {
      writeStore(world, deployments, store);
    } catch (error) {
      return failureFrom(error);
    }
    const previous = workspaceInstanceFor(deploymentId);
    if (previous) releaseWorkspaceInstance(previous, "replaced");
    if (!activateWorkspaceInstance(candidate)) {
      releaseWorkspaceInstance(candidate, "stopped");
      return { ok: false as const, reason: "REQUEST_CLOSED", error: "request closed", persisted: true };
    }
    runtimeStatus.set(deploymentId, "ready");
    return { ok: true as const, version: record.version };
  });
  if (!committed.ok) {
    releaseWorkspaceInstance(candidate, "stopped");
    return workspaceCommitFailure(committed, deploymentId, candidate.version);
  }
  return {
    ok: true,
    kind: "workspace",
    deployment_id: deploymentId,
    enabled: true,
    version: record.version,
    status: "ready",
    runtime: candidate.timerOwner.summary(),
  };
}

export async function removeWorldDeployment(deploymentId: string): Promise<Record<string, unknown>> {
  const generation = currentGeneration();
  const epoch = currentHostEpoch();
  const mc = await import("@minecraft/server" /* webpackIgnore: true */);
  if (generation !== currentGeneration() || epoch !== currentHostEpoch()) return { ok: false, reason: "REQUEST_CLOSED" };
  const world = mc.world as unknown as WorldStorage;
  return withStorageLock(() => {
    if (generation !== currentGeneration() || epoch !== currentHostEpoch()) return { ok: false, reason: "REQUEST_CLOSED" };
    const unavailable = storageUnavailable();
    if (unavailable) return unavailable;
    let store: LoadedStore;
    try {
      store = storageOf(world);
    } catch {
      return invalidStorage();
    }
    const found = store.deployments.find((item) => item.deployment_id === deploymentId);
    if (!found) return { ok: false, reason: "NOT_FOUND" };
    const deployments = store.deployments.filter((item) => item.deployment_id !== deploymentId);
    try {
      writeStore(world, deployments, store);
    } catch (error) {
      return failureFrom(error);
    }
    if (found.kind === "workspace") {
      enabling.delete(deploymentId);
      cancelPendingWorkspaceCandidates(deploymentId, "stopped");
      const instance = workspaceInstanceFor(deploymentId);
      if (instance) releaseWorkspaceInstance(instance, "stopped");
    } else {
      handleEvalUnsubscribe({ key: deploymentId, owner: ownerOf(deploymentId) });
    }
    runtimeStatus.delete(deploymentId);
    return { ok: true, kind: found.kind === "workspace" ? "workspace" : "event", deployment_id: deploymentId,
      removed: true, ...(found.execution_id ? { stopped_execution_id: found.execution_id } : {}) };
  });
}

export async function listWorldDeployments(): Promise<Record<string, unknown>> {
  const mc = await import("@minecraft/server" /* webpackIgnore: true */);
  const world = mc.world as unknown as WorldStorage;
  try {
    const unavailable = storageUnavailable();
    if (unavailable) return unavailable;
    const store = storageOf(world);
    const storageBytes = world.getDynamicPropertyTotalByteCount?.();
    return {
      ok: true,
      schema: store.schema,
      ...(typeof storageBytes === "number" ? { storage_bytes: storageBytes } : {}),
      ...usage(store.body),
      deployments: store.deployments.map(listRow),
    };
  } catch {
    return invalidStorage();
  }
}

/**
 * Project only the public fields. The stored record keeps `code`, but the wire
 * value must never carry it, and MCBEWS/2 rejects `undefined` properties before
 * serialization, so optional fields are omitted instead of spread through.
 */
function listRow(item: WorldDeployment): Record<string, unknown> {
  const storage_bytes = utf8ByteLength(JSON.stringify(item));
  if (item.kind === "workspace") {
    const stats = item.enabled && item.status === "ready"
      ? workspaceStats(item.deployment_id, item.version)
      : undefined;
    const failure = statusText(item.deployment_id);
    const row: Record<string, unknown> = {
      deployment_id: item.deployment_id,
      schema: item.schema,
      kind: "workspace",
      storage_bytes,
      ...(item.entry !== undefined ? { entry: item.entry } : {}),
      ...(item.compile_hash !== undefined ? { compile_hash: item.compile_hash } : {}),
      version: item.version,
      enabled: item.enabled,
      status: item.status,
      updated_at: item.updated_at,
      runtime_status: !item.enabled ? "disabled" : failure?.startsWith("failed:") ? failure
        : stats ? "ready" : item.status === "failed" ? "failed" : "not-restored",
      ...stats,
    };
    if (item.status === "failed") {
      row.error = typeof item.error === "string" && SAFE_ERROR_CODE.test(item.error)
        ? item.error
        : "ENTRY_FAILED";
    }
    return row;
  }
  const stats = item.enabled && item.status === "ready"
    ? deploymentStats(ownerOf(item.deployment_id), item.deployment_id, item.version, item.signal)
    : undefined;
  const failure = statusText(item.deployment_id);
  const row: Record<string, unknown> = {
    deployment_id: item.deployment_id,
    schema: item.schema,
    kind: "event",
    storage_bytes,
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

async function restoreEventRecord(
  mc: Record<string, unknown>,
  world: WorldStorage,
  snapshot: WorldDeployment,
  generation: number,
): Promise<void> {
  await withStorageLock(() => {
    if (generation !== currentGeneration()) return;
    if (storageUncertain) return;
    let store: LoadedStore;
    try {
      store = storageOf(world);
    } catch {
      return;
    }
    const item = store.deployments.find((row) => row.deployment_id === snapshot.deployment_id);
    if (
      !item ||
      item.kind === "workspace" ||
      !item.enabled ||
      item.status !== "ready" ||
      item.version !== snapshot.version
    ) {
      return;
    }
    const id = item.deployment_id;
    if (deploymentStats(ownerOf(id), id, item.version, item.signal)) return;
    const result = install(mc, item);
    if (result.ok) {
      runtimeStatus.set(id, "ready");
      return;
    }
    const error = String(result.reason ?? "registration failed").slice(0, 240);
    const failed: EventDeployment = { ...item, status: "failed", error };
    const deployments = store.deployments.map((row) => (row === item ? failed : row));
    runtimeStatus.set(id, `failed:${error}`);
    try {
      writeStore(world, deployments, store);
    } catch {
      runtimeStatus.set(id, "failed:status persistence failed");
    }
  });
}

async function restoreWorkspaceRecord(
  mc: Record<string, unknown>,
  world: WorldStorage,
  snapshot: WorkspaceDeployment,
  generation: number,
): Promise<void> {
  const id = snapshot.deployment_id;
  if (!snapshot.enabled || snapshot.status !== "ready") return;
  let workspaceMc: Record<string, unknown>;
  try {
    workspaceMc = await loadWorkspaceModule();
  } catch {
    workspaceMc = mc;
  }
  // Call only under the storage lock. A snapshot is never permission to execute.
  const eligible = () => {
    if (generation !== currentGeneration() || storageUncertain) return;
    const store = storageOf(world);
    const item = store.deployments.find((row) => row.deployment_id === id);
    if (!item || item.kind !== "workspace" || !item.enabled || item.status !== "ready"
        || item.version !== snapshot.version || item.execution_id !== snapshot.execution_id) return;
    const live = workspaceInstanceFor(id);
    if (live?.generation === generation && live.version === item.version && live.timerOwner.live()) return;
    return {store, item};
  };
  const recovery: { valid: boolean; finish?: () => void; instanceId?: string } = { valid: true };
  const launch = await withStorageLock(() => {
    const current = eligible();
    // Enter the runner in this synchronous segment, but never hold the lock while
    // waiting for the entry: disable/delete must be able to cancel the candidate.
    return current && { result: startWorkspaceCandidate(workspaceMc, current.item, generation, undefined, recovery) };
  });
  if (!launch) return;
  const started = await launch.result;
  let activated = false;
  try {
    await withStorageLock(() => {
      const current = eligible();
      if (!current || !recovery.valid) return;
      const {store, item} = current;
      if (started.ok) {
        activated = activateWorkspaceInstance(started.instance);
        if (activated) runtimeStatus.set(id, "ready");
      } else if (started.reason !== "REQUEST_CLOSED") {
        const failed: WorkspaceDeployment = {
          ...item, status: "failed", error: started.reason, updated_at: Date.now(),
        };
        try {
          writeStore(world, store.deployments.map((row) => row === item ? failed : row), store);
          runtimeStatus.set(id, recovery.instanceId
            ? { instanceId: recovery.instanceId, reason: started.reason } : `failed:${started.reason}`);
        } catch {
          runtimeStatus.set(id, "failed:status persistence failed");
        }
      }
    });
  } finally {
    recovery.finish?.();
    if (started.ok && !activated) releaseWorkspaceInstance(started.instance);
  }
}

export async function restoreWorldDeployments(): Promise<void> {
  const generation = currentGeneration();
  if (lastRecoveryGeneration === generation) return;
  lastRecoveryGeneration = generation;
  let mc: Record<string, unknown>;
  try {
    mc = await import("@minecraft/server" /* webpackIgnore: true */);
    if (generation !== currentGeneration()) return;
  } catch {
    return;
  }
  const world = mc.world as unknown as WorldStorage;
  let snapshot: WorldDeployment[];
  try {
    snapshot = await withStorageLock(() => {
      if (storageUncertain) return [];
      const store = storageOf(world);
      return store.deployments.map((item) => ({ ...item }));
    });
  } catch {
    // listWorldDeployments reports invalid storage without a synthetic deployment ID.
    return;
  }
  for (const item of snapshot) {
    if (generation !== currentGeneration()) return;
    try {
      if (item.kind === "workspace") {
        await restoreWorkspaceRecord(mc, world, item, generation);
      } else {
        await restoreEventRecord(mc, world, item, generation);
      }
    } catch {
      // One failing record must not block the remaining records.
    }
  }
}

/** @internal Reset recovery bookkeeping between isolated tests. */
export function resetDeploymentStateForTests(): void {
  runtimeStatus.clear();
  enabling.clear();
  recoveryHookRegistered = false;
  lastRecoveryGeneration = -1;
  storageUncertain = false;
  storageQueue = Promise.resolve();
  resetWorkspaceDeploymentsForTests();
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
