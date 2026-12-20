import { isCurrentGeneration, onWorldReload } from "./lifecycle";
import { Scheduler, clearAll, activeSchedules, MAX_TIMERS_GLOBAL, MAX_TIMERS_PER_OWNER, type SystemLike } from "./scheduler";
export { MAX_TIMERS_GLOBAL, MAX_TIMERS_PER_OWNER, type SystemLike } from "./scheduler";

import { Health } from "./health";
import { releaseEngine } from "./release";

type Resource = { listener: boolean; running: boolean; signal?: string; clear: () => void };
const native = new Set<Resource>();
const published = new Set<TimerOwner>();
const history = new Map<Health, number>();

export class TimerOwner {
  cancelled = false;
  cancelWaiters = new Set<() => void>();
  resources = new Set<Resource>();
  rootListener = false;
  /** Long-lived owners such as workspace projects stay active without resources. */
  keepAlive = false;
  tick: () => number | undefined = () => undefined;
  /** Raw scheduler used for deferred cleanup outside the user quota. */
  system?: SystemLike;
  scheduler = new Scheduler(() => this.live(), true, {
    checkCapacity: () => this.checkCapacity(),
    success: (step) => this.health.success(step.last_success_tick, step.key),
    failure: (step, error) => this.health.failure({
      phase: step.kind === "every" ? "interval" : step.kind, schedule_key: step.key,
    }, error, this.tick()),
    releaseFailure: (step, error, attempts) => this.health.cleanupFailure(
      error, this.tick() ?? 0, { schedule_key: step.key, attempts },
    ),
  });

  constructor(readonly generation: number, readonly health: Health) {}

  live() { return !this.cancelled && isCurrentGeneration(this.generation); }
  get size() { return this.scheduler.size + this.resources.size + Number(this.rootListener); }

  checkCapacity() {
    if (!this.live()) throw new Error("cancelled");
    if (this.size >= MAX_TIMERS_PER_OWNER) throw new Error("per-execution timer limit reached");
    if (native.size + activeSchedules() >= MAX_TIMERS_GLOBAL) throw new Error("global timer limit reached");
  }

  add(resource: Resource) {
    this.resources.add(resource);
    native.add(resource);
  }

  release(resource: Resource) {
    if (!this.resources.delete(resource)) return;
    native.delete(resource);
    releaseEngine(resource, () => resource.clear(), {
      system: this.system,
      onFailure: (error, attempts) => this.health.cleanupFailure(
        error, this.tick() ?? 0, { signal: resource.signal, attempts },
      ),
    });
  }

  summary(shared = false) {
    const listeners = Number(this.rootListener) + [...this.resources].filter(r => r.listener).length;
    const running = [...this.resources].some(r => r.running) || this.scheduler.snapshot().some(
      p => p.status === "running" && p.completed > 0);
    const summary = this.health.summary(listeners, this.size - listeners, running, shared);
    if (this.keepAlive && !this.cancelled && summary.state === "stopped") {
      return { ...summary, state: "registered" };
    }
    return summary;
  }

  activate() {
    this.scheduler.ready = true;
    published.add(this);
  }
}

export function runtimeRegistry(payload: Record<string, unknown>) {
  const { player, execution_id, instance_id } = payload;
  const exact = typeof execution_id === "string" && !!execution_id;
  const matches = (h: Health) => player && h.player === player && (exact ? h.identity.execution_id === execution_id : h.identity.target !== "world")
    && (instance_id === undefined || h.instance_id === instance_id);
  const owners = [...published].filter(o => matches(o.health));
  const instances = owners.map(o => o.summary());
  const health = owners.map(o => o.health);
  if (exact) {
    for (const [h, expiry] of history) {
      if (Date.now() >= expiry) history.delete(h);
      else if (matches(h)) {
        instances.push(h.summary(0, 0, false));
        health.push(h);
      }
    }
  }
  return { instances, errors: exact ? health.flatMap(h => [...h.faults.values()]) : [] };
}

/** Fallback used when a runtime import omits `system`; timers then fail loudly. */
export const UNAVAILABLE_SYSTEM: SystemLike = {
  runTimeout: () => {
    throw new Error("system.runTimeout is unavailable");
  },
  clearRun: () => {},
};

export function createTimerOwner(generation: number, health = new Health("", { target: "temporary", execution_id: "" })): TimerOwner {
  return new TimerOwner(generation, health);
}

export function waitForCancellation(owner: TimerOwner): Promise<void> {
  if (owner.cancelled) return Promise.resolve();
  let waiter = (): void => {};
  const waiting = new Promise<void>((resolve) => {
    waiter = () => resolve();
    owner.cancelWaiters.add(waiter);
  });
  return waiting.finally(() => owner.cancelWaiters.delete(waiter));
}

export function cancelTimerOwner(owner: TimerOwner, system?: SystemLike, reason: "replaced" | "stopped" = "stopped"): void {
  if (!owner.system && system) owner.system = system;
  if (!owner.cancelled) {
    owner.cancelled = true;
    owner.rootListener = false;
    owner.health.terminal = reason;
    published.delete(owner);
    if (owner.health.player && owner.health.identity.execution_id) {
      history.set(owner.health, Date.now() + 30 * 60_000);
      if (history.size > 64) history.delete(history.keys().next().value as Health);
    }
    for (const resource of [...owner.resources]) owner.release(resource);
    for (const resolve of owner.cancelWaiters) resolve();
    owner.cancelWaiters.clear();
  }
  clearTimers(owner, system);
}

export function scheduleAfter(owner: TimerOwner, system: SystemLike, ticks: number, callback: () => void): number {
  return owner.scheduler.context(system).after(ticks, callback);
}

export function clearTimers(owner: TimerOwner, _system?: SystemLike): void {
  owner.scheduler.clear();
}

type Registration = {
  owner: string;
  deployment_id: string;
  request_id: string;
  turn_id: string;
  timerOwner: TimerOwner;
};
const registry = new Set<Registration>();
const closedTurns = new Set<string>();

export function turnClosed(owner: string, turnId: string): boolean {
  return closedTurns.has(JSON.stringify([owner, turnId]));
}

export function schedules(player: unknown) {
  if (typeof player !== "string" || !player) return [];
  return [...registry].filter((entry) => entry.owner === "player:" + player)
    .flatMap(({ timerOwner, ...ids }) => timerOwner.scheduler.snapshot().map((progress) => ({
      ...ids, instance_id: timerOwner.health.instance_id, generation: timerOwner.generation, ...progress,
    })));
}

export function stopDeployment(player: unknown, id: string, reason: "replaced" | "stopped" = "stopped"): boolean {
  return stopSchedule(player, id, reason).removed;
}

export function stopSchedule(player: unknown, id: string, reason: "replaced" | "stopped" = "stopped") {
  if (!id || typeof player !== "string") return { removed: false };
  for (const entry of registry) {
    if (entry.owner === "player:" + player && entry.deployment_id === id) {
      cancelTimerOwner(entry.timerOwner, undefined, reason);
      registry.delete(entry);
      const execution = entry.timerOwner.health.identity.execution_id;
      return { removed: true, ...(execution ? { stopped_execution_id: execution } : {}) };
    }
  }
  return { removed: false };
}

export function clearTemporaryTimers(requestId: string, owner?: string): number {
  let removed = 0;
  if (owner) {
    closedTurns.add(JSON.stringify([owner, requestId]));
    if (closedTurns.size > 256) closedTurns.delete(closedTurns.values().next().value as string);
  }
  for (const entry of registry) {
    const matches = owner
      ? entry.turn_id === requestId && entry.owner === owner
      : entry.request_id === requestId;
    if (!entry.deployment_id && matches) {
      cancelTimerOwner(entry.timerOwner);
      registry.delete(entry);
      removed++;
    }
  }
  return removed;
}

export function clearHostTimers(): void {
  for (const entry of registry) {
    if (entry.deployment_id) continue;
    cancelTimerOwner(entry.timerOwner);
    registry.delete(entry);
  }
}

export function publishTimers(
  player: string, deploymentId: string, requestId: string, turnId: string, timerOwner: TimerOwner
) {
  const progress = timerOwner.scheduler.snapshot();
  if (!timerOwner.live() || (!deploymentId && turnClosed("player:" + player, turnId))) throw new Error("cancelled");
  if (!timerOwner.size) return progress;
  stopDeployment(player, deploymentId, "replaced");
  timerOwner.activate();
  registry.add({
    owner: "player:" + player, deployment_id: deploymentId, request_id: requestId, turn_id: turnId, timerOwner,
  });
  // Retain bounded completion evidence without evicting live deployments.
  for (const item of registry) {
    if (registry.size <= 128) break;
    if (!item.timerOwner.size) {
      cancelTimerOwner(item.timerOwner);
      registry.delete(item);
    }
  }
  return progress;
}

function resetTimers(): void {
  for (const item of registry) cancelTimerOwner(item.timerOwner);
  for (const owner of published) cancelTimerOwner(owner);
  history.clear();
  registry.clear();
  closedTurns.clear();
  clearAll();
}

onWorldReload(resetTimers);
export const resetTimersForTests = resetTimers;
