import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { currentGeneration, markWorldReady, resetLifecycleForTests } from "../../scripts/bridge/capabilities/eval/lifecycle";
import {
  MAX_TIMERS_GLOBAL,
  MAX_TIMERS_PER_OWNER,
  clearTemporaryTimers,
  clearTimers,
  createTimerOwner,
  publishTimers,
  resetTimersForTests,
  scheduleAfter,
  schedules,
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

  // R5: diagnostics may schedule work, but only bounded work that stops itself.
  it("stops a finite schedule after its last completed step", () => {
    const { system } = fakeSystem();
    const owner = createTimerOwner(currentGeneration());
    const step = vi.fn();

    owner.scheduler.context(system).after(1, step);
    vi.advanceTimersByTime(1);
    expect(step).toHaveBeenCalledTimes(1);
    expect(owner.scheduler.snapshot()).toMatchObject([
      { kind: "after", status: "completed", completed: 1, total: 1 },
    ]);

    vi.advanceTimersByTime(10);
    expect(step).toHaveBeenCalledTimes(1);
  });

  // R5: turn cleanup removes test schedules and leaves cross-turn deployments alone.
  it("clears turn-scoped schedules while published deployments keep running", () => {
    const { system } = fakeSystem();
    const temporary = createTimerOwner(currentGeneration());
    temporary.scheduler.ready = false;
    const temporaryStep = vi.fn();
    temporary.scheduler.context(system).after(10, temporaryStep);

    const deployed = createTimerOwner(currentGeneration());
    const deployedStep = vi.fn();
    deployed.scheduler.context(system).after(10, deployedStep);

    expect(publishTimers("rice", "", "req-1", "turn-1", temporary)).toHaveLength(1);
    expect(publishTimers("rice", "game", "req-2", "turn-2", deployed)).toHaveLength(1);

    expect(clearTemporaryTimers("turn-1", "player:rice")).toBe(1);
    expect(schedules("rice")).toMatchObject([{ deployment_id: "game", request_id: "req-2", turn_id: "turn-2" }]);

    vi.advanceTimersByTime(10);
    expect(temporaryStep).not.toHaveBeenCalled();
    expect(deployedStep).toHaveBeenCalledTimes(1);
  });
});
