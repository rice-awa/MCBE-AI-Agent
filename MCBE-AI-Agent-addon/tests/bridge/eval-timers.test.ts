import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { currentGeneration, markWorldReady, resetLifecycleForTests } from "../../scripts/bridge/capabilities/eval/lifecycle";
import {
  MAX_TIMERS_GLOBAL,
  MAX_TIMERS_PER_OWNER,
  clearTimers,
  createTimerOwner,
  resetTimersForTests,
  scheduleAfter,
} from "../../scripts/bridge/capabilities/eval/timers";

function fakeSystem() {
  let nextId = 1;
  const pending = new Map<number, ReturnType<typeof setTimeout>>();
  return {
    pending,
    system: {
      runTimeout: (callback: () => void, ticks: number) => {
        const id = nextId++;
        pending.set(
          id,
          setTimeout(() => {
            pending.delete(id);
            callback();
          }, ticks)
        );
        return id;
      },
      clearRun: (id: number) => {
        const timer = pending.get(id);
        if (timer !== undefined) {
          clearTimeout(timer);
          pending.delete(id);
        }
      },
    },
  };
}

describe("eval timers", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    resetLifecycleForTests();
    resetTimersForTests();
    markWorldReady();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("maps ticks onto system.runTimeout", () => {
    const { system } = fakeSystem();
    const owner = createTimerOwner(currentGeneration());
    const callback = vi.fn();

    scheduleAfter(owner, system, 3, callback);
    vi.advanceTimersByTime(2);
    expect(callback).not.toHaveBeenCalled();

    vi.advanceTimersByTime(1);
    expect(callback).toHaveBeenCalledTimes(1);
  });

  it("enforces the per-owner limit", () => {
    const { system } = fakeSystem();
    const owner = createTimerOwner(currentGeneration());

    for (let index = 0; index < MAX_TIMERS_PER_OWNER; index += 1) {
      scheduleAfter(owner, system, 100, () => {});
    }
    expect(() => scheduleAfter(owner, system, 100, () => {})).toThrow(/per-execution timer limit/);
  });

  it("enforces the global limit across owners", () => {
    const { system } = fakeSystem();
    const owners = Array.from({ length: 4 }, () => createTimerOwner(currentGeneration()));

    for (const owner of owners) {
      for (let index = 0; index < MAX_TIMERS_PER_OWNER; index += 1) {
        scheduleAfter(owner, system, 100, () => {});
      }
    }

    expect(MAX_TIMERS_PER_OWNER * owners.length).toBe(MAX_TIMERS_GLOBAL);
    const extra = createTimerOwner(currentGeneration());
    expect(() => scheduleAfter(extra, system, 100, () => {})).toThrow(/global timer limit/);
  });

  it("drops callbacks from a superseded generation", () => {
    const { system } = fakeSystem();
    const owner = createTimerOwner(currentGeneration());
    const callback = vi.fn();

    scheduleAfter(owner, system, 1, callback);
    markWorldReady();
    vi.advanceTimersByTime(1);

    expect(callback).not.toHaveBeenCalled();
  });

  it("clears pending timers on cancellation", () => {
    const { system, pending } = fakeSystem();
    const owner = createTimerOwner(currentGeneration());
    const callback = vi.fn();

    scheduleAfter(owner, system, 5, callback);
    owner.cancelled = true;
    clearTimers(owner, system);
    vi.advanceTimersByTime(10);

    expect(callback).not.toHaveBeenCalled();
    expect(pending.size).toBe(0);
  });

  it("swallows callback exceptions", () => {
    const { system } = fakeSystem();
    const owner = createTimerOwner(currentGeneration());

    scheduleAfter(owner, system, 1, () => {
      throw new Error("boom");
    });

    expect(() => vi.advanceTimersByTime(1)).not.toThrow();
  });
});
