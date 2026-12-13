import { isCurrentGeneration, onWorldReload } from "./lifecycle";
import { Scheduler, clearAll, type SystemLike } from "./scheduler";
export { MAX_TIMERS_GLOBAL, MAX_TIMERS_PER_OWNER, type SystemLike } from "./scheduler";

export type TimerOwner = {
  cancelled: boolean;
  generation: number;
  scheduler: Scheduler;
  cancelWaiters: Set<() => void>;
};

/** Fallback used when a runtime import omits `system`; timers then fail loudly. */
export const UNAVAILABLE_SYSTEM: SystemLike = {
  runTimeout: () => {
    throw new Error("system.runTimeout is unavailable");
  },
  clearRun: () => {},
};

export function createTimerOwner(generation: number): TimerOwner {
  const owner: TimerOwner = {
    generation,
    cancelled: false,
    scheduler: new Scheduler(() => !owner.cancelled && isCurrentGeneration(generation)),
    cancelWaiters: new Set(),
  };
  return owner;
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

export function cancelTimerOwner(owner: TimerOwner, system?: SystemLike): void {
  if (!owner.cancelled) {
    owner.cancelled = true;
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
      ...ids, generation: timerOwner.generation, ...progress,
    })));
}

export function stopDeployment(player: unknown, id: string): boolean {
  if (!id || typeof player !== "string") return false;
  for (const entry of registry) {
    if (entry.owner === "player:" + player && entry.deployment_id === id) {
      cancelTimerOwner(entry.timerOwner);
      registry.delete(entry);
      return true;
    }
  }
  return false;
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
  if (!progress.length) return [];
  stopDeployment(player, deploymentId);
  timerOwner.scheduler.ready = true;
  registry.add({
    owner: "player:" + player, deployment_id: deploymentId, request_id: requestId, turn_id: turnId, timerOwner,
  });
  // Retain bounded completion evidence without evicting live deployments.
  for (const item of registry) {
    if (registry.size <= 64) break;
    if (!item.timerOwner.scheduler.size) {
      cancelTimerOwner(item.timerOwner);
      registry.delete(item);
    }
  }
  return progress;
}

function resetTimers(): void {
  for (const item of registry) cancelTimerOwner(item.timerOwner);
  registry.clear();
  closedTurns.clear();
  clearAll();
}

onWorldReload(resetTimers);
export const resetTimersForTests = resetTimers;
