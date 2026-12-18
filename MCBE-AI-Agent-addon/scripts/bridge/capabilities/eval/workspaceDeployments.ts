import { utf8ByteLength } from "../../sdk";

import { checkCode } from "./guards";
import { Health, wireText } from "./health";
import { isCurrentGeneration, onWorldReload } from "./lifecycle";
import { ownedModule } from "./native";
import {
  MAX_CODE_BYTES,
  buildContext,
  compileRunner,
  createLogCollector,
  type EvalContext,
} from "./runtime";
import {
  UNAVAILABLE_SYSTEM,
  cancelTimerOwner,
  createTimerOwner,
  waitForCancellation,
  type SystemLike,
  type TimerOwner,
} from "./timers";

/** One enabled workspace project started from the world deployment store. */
export type WorkspaceDeploymentRecord = {
  deployment_id: string;
  version: number;
  code: string;
  player?: string;
  execution_id?: string;
};

export type WorkspaceInstance = {
  deploymentId: string;
  version: number;
  generation: number;
  timerOwner: TimerOwner;
  health: Health;
  finishPending: () => void;
  system: SystemLike;
};

export type WorkspaceStartResult =
  | { ok: true; instance: WorkspaceInstance }
  | { ok: false; entered: boolean; reason: string; message: string };

/** Upper bound for top-level workspace setup before it is treated as failed. */
export const WORKSPACE_ENTRY_TIMEOUT_MS = 3000;

const registry = new Map<string, WorkspaceInstance>();
type PendingCandidate = { timerOwner: TimerOwner; clear: () => void };
const pending = new Map<string, Set<PendingCandidate>>();

function moduleOf(value: unknown): Record<string, unknown> {
  return value as Record<string, unknown>;
}

function systemOf(mc: Record<string, unknown>): SystemLike {
  const system = mc.system as Partial<SystemLike> | undefined;
  if (!system || typeof system.runTimeout !== "function" || typeof system.clearRun !== "function") {
    return UNAVAILABLE_SYSTEM;
  }
  return system as SystemLike;
}

function errorText(error: unknown): string {
  const message = error instanceof Error ? error.message : String(error);
  return wireText(message, 240);
}

/** Load the engine module with the optional server-ui exports, matching eval_execute. */
export async function loadWorkspaceModule(): Promise<Record<string, unknown>> {
  let mc = moduleOf(await import("@minecraft/server" /* webpackIgnore: true */));
  try {
    const ui = moduleOf(await import("@minecraft/server-ui" /* webpackIgnore: true */));
    const merged: Record<string, unknown> = {};
    for (const [name, value] of Object.entries(ui)) {
      if (!/^[A-Za-z$][A-Za-z0-9_$]*$/.test(name)) continue;
      merged[name] = value;
    }
    mc = { ...merged, ...mc };
  } catch {
    // The engine may not ship server-ui; keep the server exports only.
  }
  return mc;
}

/**
 * Run a workspace entry's top-level code with a dormant resource owner.
 * Listeners and timers are registered but cannot dispatch until activation.
 */
export async function startWorkspaceCandidate(
  mc: Record<string, unknown>,
  record: WorkspaceDeploymentRecord,
  generation: number,
  timeoutMs = WORKSPACE_ENTRY_TIMEOUT_MS,
  recovery?: { valid: boolean; finish?: () => void; instanceId?: string },
): Promise<WorkspaceStartResult> {
  const code = record.code;
  if (utf8ByteLength(code) > MAX_CODE_BYTES) {
    return { ok: false, entered: false, reason: "CODE_TOO_LARGE", message: `code exceeds ${MAX_CODE_BYTES} bytes` };
  }
  const guard = checkCode(code);
  if (!guard.ok) {
    return { ok: false, entered: false, reason: "GUARD_REJECTED", message: guard.message };
  }

  const system = systemOf(mc);
  const health = new Health(record.player ?? "", {
    target: "world",
    deployment_id: record.deployment_id,
    version: record.version,
    execution_id: record.execution_id ?? "",
  });
  health.system = system;
  const timerOwner = createTimerOwner(generation, health);
  timerOwner.keepAlive = true;
  timerOwner.scheduler.ready = false;
  timerOwner.system = system;
  const handlerModule = ownedModule(mc, system, timerOwner);
  const ctx = buildContext({
    requestId: `workspace:${record.deployment_id}`,
    ownerName: record.player,
    grants: [],
    client: undefined,
    timerOwner,
    system,
    logs: createLogCollector(),
    generation,
  });
  // Persistent world projects never get a Host command channel, online or offline.
  ctx.cmd = async (): Promise<Record<string, unknown>> => ({
    ok: false,
    reason: "COMMAND_UNAVAILABLE",
  });

  let runner: ReturnType<typeof compileRunner>;
  try {
    runner = compileRunner(handlerModule, code, "function");
  } catch (error) {
    cancelTimerOwner(timerOwner, system);
    return { ok: false, entered: false, reason: "SYNTAX_ERROR", message: errorText(error) };
  }

  const startedAt = Date.now();
  let expired = false;
  let watchdog: number | undefined;
  const monitor = () => {
    const remaining = timeoutMs - (Date.now() - startedAt);
    if (remaining > 0) {
      watchdog = system.runTimeout(monitor, Math.max(1, Math.ceil(remaining / 50)));
      return;
    }
    if (expired) return;
    expired = true;
    health.failure({ phase: "timeout" }, new Error("workspace entry timeout"), system.currentTick);
    cancelTimerOwner(timerOwner, system);
  };
  if (system !== UNAVAILABLE_SYSTEM) {
    try {
      monitor();
    } catch {
      // Timers unavailable; run without a watchdog.
    }
  }
  const clearWatchdog = () => {
    if (watchdog === undefined) return;
    try {
      system.clearRun(watchdog);
    } catch {
      // Best effort; the callback becomes a no-op after expiry.
    }
    watchdog = undefined;
  };
  const pendingEntry: PendingCandidate = {
    timerOwner,
    clear: () => {
      if (recovery) recovery.valid = false;
      cancelTimerOwner(timerOwner, system);
      clearWatchdog();
    },
  };
  let bucket = pending.get(record.deployment_id);
  if (!bucket) {
    bucket = new Set();
    pending.set(record.deployment_id, bucket);
  }
  bucket.add(pendingEntry);
  const done = () => {
    clearWatchdog();
    const current = pending.get(record.deployment_id);
    if (!current) return;
    current.delete(pendingEntry);
    if (current.size === 0) pending.delete(record.deployment_id);
  };

  if (recovery) {
    recovery.finish = done;
    recovery.instanceId = health.instance_id;
  }
  let accepted = false;
  try {
    const runPromise = runner(ctx, handlerModule, { player: undefined, dimension: undefined });
    const value = await Promise.race([
      runPromise,
      waitForCancellation(timerOwner).then(() => {
        throw new Error("workspace entry cancelled");
      }),
    ]);
    clearWatchdog();
    if (expired || Date.now() - startedAt >= timeoutMs) {
      if (!expired) health.failure({ phase: "timeout" }, new Error("workspace entry timeout"), system.currentTick);
      cancelTimerOwner(timerOwner, system);
      return { ok: false, entered: true, reason: "ENTRY_TIMEOUT", message: "workspace entry timeout" };
    }
    if (timerOwner.cancelled || !isCurrentGeneration(generation)) {
      cancelTimerOwner(timerOwner, system);
      return { ok: false, entered: true, reason: "REQUEST_CLOSED", message: "workspace entry closed" };
    }
    if (typeof value === "object" && value !== null && (value as { ok?: unknown }).ok === false) {
      const detail = (value as { reason?: unknown }).reason;
      const failure = new Error(typeof detail === "string" ? detail : "workspace entry returned ok:false");
      health.failure({ phase: "run" }, failure, system.currentTick);
      cancelTimerOwner(timerOwner, system);
      return { ok: false, entered: true, reason: "ENTRY_FAILED", message: errorText(failure) };
    }
    accepted = true;
    return {
      ok: true,
      instance: {
        finishPending: done,
        deploymentId: record.deployment_id,
        version: record.version,
        generation,
        timerOwner,
        health,
        system,
      },
    };
  } catch (error) {
    clearWatchdog();
    const timedOut = expired || Date.now() - startedAt >= timeoutMs;
    if (timedOut) {
      if (!expired) health.failure({ phase: "timeout" }, new Error("workspace entry timeout"), system.currentTick);
      cancelTimerOwner(timerOwner, system);
      return { ok: false, entered: true, reason: "ENTRY_TIMEOUT", message: "workspace entry timeout" };
    }
    if (timerOwner.cancelled || !isCurrentGeneration(generation)) {
      cancelTimerOwner(timerOwner, system);
      return { ok: false, entered: true, reason: "REQUEST_CLOSED", message: "workspace entry closed" };
    }
    health.failure({ phase: "run" }, error, system.currentTick);
    cancelTimerOwner(timerOwner, system);
    return { ok: false, entered: true, reason: "ENTRY_FAILED", message: errorText(error) };
  } finally {
    // Successful entries and recovery failures remain revocable until commit.
    if (!accepted && !recovery) done();
  }
}

export function activateWorkspaceInstance(instance: WorkspaceInstance): boolean {
  if (!isCurrentGeneration(instance.generation) || instance.timerOwner.cancelled) return false;
  instance.finishPending();
  const previous = registry.get(instance.deploymentId);
  if (previous && previous !== instance) releaseWorkspaceInstance(previous, "replaced");
  instance.timerOwner.scheduler.ready = true;
  instance.timerOwner.activate();
  registry.set(instance.deploymentId, instance);
  return true;
}

export function releaseWorkspaceInstance(
  instance: WorkspaceInstance,
  reason: "replaced" | "stopped" = "stopped",
): void {
  instance.finishPending();
  if (registry.get(instance.deploymentId) === instance) registry.delete(instance.deploymentId);
  cancelTimerOwner(instance.timerOwner, instance.system, reason);
}

export function workspaceInstanceFor(deploymentId: string): WorkspaceInstance | undefined {
  return registry.get(deploymentId);
}

export function workspaceStats(deploymentId: string, version: number): Record<string, unknown> | undefined {
  const instance = registry.get(deploymentId);
  if (!instance || instance.version !== version || !instance.timerOwner.live()) return undefined;
  const summary = instance.timerOwner.summary(true);
  return {
    runtime: summary,
    listeners: summary.listeners,
    active_tasks: summary.active_tasks,
    completed: summary.completed,
    last_success_tick: summary.last_success_tick,
    task_failures: summary.task_failures,
    event_failures: summary.event_failures,
  };
}

export function cancelPendingWorkspaceCandidates(
  deploymentId?: string,
  reason: "replaced" | "stopped" = "stopped",
): void {
  void reason;
  const ids = deploymentId ? [deploymentId] : [...pending.keys()];
  for (const id of ids) {
    const bucket = pending.get(id);
    if (!bucket) continue;
    for (const entry of [...bucket]) entry.clear();
    pending.delete(id);
  }
}

export function clearWorkspaceInstances(reason: "replaced" | "stopped" = "stopped"): void {
  cancelPendingWorkspaceCandidates(undefined, reason);
  for (const instance of [...registry.values()]) releaseWorkspaceInstance(instance, reason);
  registry.clear();
}

onWorldReload(() => clearWorkspaceInstances("stopped"));

/** @internal Reset active workspace instances between isolated tests. */
export function resetWorkspaceDeploymentsForTests(): void {
  clearWorkspaceInstances("stopped");
}
