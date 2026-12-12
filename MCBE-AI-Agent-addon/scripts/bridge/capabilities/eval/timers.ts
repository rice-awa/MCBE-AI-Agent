import { isCurrentGeneration } from "./lifecycle";

export const MAX_TIMERS_PER_OWNER = 16;
export const MAX_TIMERS_GLOBAL = 64;

export type SystemLike = {
  runTimeout: (callback: () => void, ticks: number) => number;
  clearRun: (id: number) => void;
  currentTick?: number;
};

export type TimerOwner = {
  cancelled: boolean;
  generation: number;
  timers: Set<number>;
  cancelWaiters: Set<() => void>;
};

/** Fallback used when a runtime import omits `system`; timers then fail loudly. */
export const UNAVAILABLE_SYSTEM: SystemLike = {
  runTimeout: () => {
    throw new Error("system.runTimeout is unavailable");
  },
  clearRun: () => {},
};

let globalTimers = 0;

export function createTimerOwner(generation: number): TimerOwner {
  return { cancelled: false, generation, timers: new Set(), cancelWaiters: new Set() };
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

/**
 * Map ticks onto `system.runTimeout`. Timers outlive their execution on
 * purpose (`ctx.after`), so ownership and the global count are tracked here.
 */
export function scheduleAfter(owner: TimerOwner, system: SystemLike, ticks: number, callback: () => void): number {
  if (owner.cancelled) throw new Error("cancelled");
  if (owner.timers.size >= MAX_TIMERS_PER_OWNER) throw new Error("per-execution timer limit reached");
  if (globalTimers >= MAX_TIMERS_GLOBAL) throw new Error("global timer limit reached");

  const delay = Math.max(1, Math.floor(Number.isFinite(ticks) ? ticks : 1));
  let handle = 0;
  handle = system.runTimeout(() => {
    owner.timers.delete(handle);
    globalTimers = Math.max(0, globalTimers - 1);
    if (owner.cancelled || !isCurrentGeneration(owner.generation)) return;
    try {
      callback();
    } catch {
      // Deferred user callbacks must never break the tick loop.
    }
  }, delay);
  owner.timers.add(handle);
  globalTimers += 1;
  return handle;
}

export function clearTimers(owner: TimerOwner, system?: SystemLike): void {
  for (const handle of owner.timers) {
    try {
      system?.clearRun(handle);
    } catch {
      // A timer that already fired is not an error.
    }
    globalTimers = Math.max(0, globalTimers - 1);
  }
  owner.timers.clear();
}

/** @internal Reset the global counter between tests. */
export function resetTimersForTests(): void {
  globalTimers = 0;
}
