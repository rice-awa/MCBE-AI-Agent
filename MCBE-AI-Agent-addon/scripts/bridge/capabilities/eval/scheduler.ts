// Shared verbatim with standalone packs. No bridge or host globals.
export type SystemLike = {
  runTimeout(callback: () => void, ticks: number): number;
  runInterval?(callback: () => void, ticks: number): number;
  runJob?(job: Generator<void, void, void>): number;
  clearJob?(id: number): void;
  clearRun(id: number): void;
  currentTick?: number;
};

export type Progress = {
  key: string;
  kind: "every" | "after" | "batch";
  status: "scheduled" | "running" | "completed" | "failed" | "stopped";
  last_success_tick: number | null;
  completed: number;
  total: number | null;
  error: string | null;
};

export const MAX_TIMERS_PER_OWNER = 16;
export const MAX_TIMERS_GLOBAL = 64;
const MAX_RELEASE_ATTEMPTS = 8;
const active = new Set<Schedule>();
type Schedule = { progress: Progress; clear: () => void };

/**
 * Clear an engine timer handle, retrying on a writable schedule when the
 * engine rejects the call (for example inside restricted execution).
 */
function clearEngineHandle(
  system: SystemLike,
  clear: () => void,
  onFailure: (error: unknown, attempts: number) => void,
): void {
  const schedule = (callback: () => void): boolean => {
    const run = (system as { run?: (callback: () => void) => number }).run;
    try {
      if (typeof run === "function") {
        run.call(system, callback);
        return true;
      }
      if (typeof system.runTimeout === "function") {
        system.runTimeout(callback, 1);
        return true;
      }
    } catch {
      // Fall through to the explicit failure below.
    }
    return false;
  };
  let attempts = 0;
  const attempt = (): void => {
    try {
      clear();
    } catch (error) {
      attempts += 1;
      if (attempts >= MAX_RELEASE_ATTEMPTS) {
        onFailure(error, attempts);
        return;
      }
      if (!schedule(attempt)) onFailure(error, attempts);
    }
  };
  attempt();
}

export function clearAll(): void {
  for (const task of active) task.clear();
}

type Observer = {
  checkCapacity(): void;
  success(progress: Progress): void;
  failure(progress: Progress, error: unknown): void;
  releaseFailure?(progress: Progress, error: unknown, attempts: number): void;
};

export function activeSchedules(): number {
  return active.size;
}

export class Scheduler {
  private tasks = new Map<string, Schedule>();
  private history = new Map<string, Progress>();
  private sequence = 0;

  constructor(private readonly live: () => boolean, public ready = true, private readonly observer?: Observer) {}

  snapshot(): Progress[] {
    return [...this.history.values()].map((item) => ({ ...item }));
  }

  get size(): number {
    return this.tasks.size;
  }

  clear(): void {
    for (const task of this.tasks.values()) task.clear();
  }

  context(system: SystemLike) {
    return {
      every: (key: string, ticks: number, step: () => unknown) =>
        this.start(system, key, "every", ticks, step),
      after: (ticks: number, step: () => unknown) =>
        this.start(system, "#after:" + ++this.sequence, "after", ticks, step),
      batch: <T>(key: string, items: readonly T[], step: (item: T, index: number) => unknown) => {
        if (!Array.isArray(items) || typeof step !== "function") throw new Error("invalid batch");
        return this.start(system, key, "batch", 1, (index) => step(items[index], index), items.length);
      },
      stop: (key: string) => {
        const task = this.tasks.get(key);
        task?.clear();
        return !!task;
      },
      status: (key: string) => {
        const item = this.history.get(key);
        return item ? { ...item } : null;
      },
    };
  }

  private start(system: SystemLike, key: string, kind: Progress["kind"], ticks: number,
    step: (index: number) => unknown, total: number | null = kind === "after" ? 1 : null): number {
    if (!this.live()) throw new Error("cancelled");
    if (typeof key !== "string" || !key.trim() || key.length > 80 || typeof step !== "function" ||
      (kind !== "after" && key.startsWith("#after:"))) throw new Error("invalid schedule key or step");
    const previous = this.tasks.get(key);
    if (!previous && this.size >= MAX_TIMERS_PER_OWNER) throw new Error("per-execution timer limit reached");
    if (!previous && active.size >= MAX_TIMERS_GLOBAL) throw new Error("global timer limit reached");

    if (!previous) this.observer?.checkCapacity();
    const progress: Progress = {
      key, kind, status: "scheduled", last_success_tick: null, completed: 0, total, error: null,
    };
    let handle: number;
    let busy = false;
    let fired = false;
    const current = () => this.tasks.get(key) === task && this.live();
    const finish = (status: Progress["status"]) => {
      if (!active.delete(task)) return;
      this.tasks.delete(key);
      progress.status = status;
      if (kind === "batch") {
        clearEngineHandle(system, () => system.clearJob?.(handle), (error, attempts) => {
          this.observer?.releaseFailure?.(progress, error, attempts);
        });
      } else if (!fired) {
        clearEngineHandle(system, () => system.clearRun(handle), (error, attempts) => {
          this.observer?.releaseFailure?.(progress, error, attempts);
        });
      }
    };
    const task: Schedule = { progress, clear: () => finish("stopped") };
    const fail = (error: unknown) => {
      if (!current()) return;
      try {
        progress.error = Array.from(String(error).slice(0, 480)).slice(0, 240).join("").replace(/[\p{Cs}]/gu, " ");
      } catch {
        progress.error = "step failed";
      }
      finish("failed");
      this.observer?.failure(progress, error);
    };
    const success = (value: unknown) => {
      if (!current()) return;
      if (typeof value === "object" && value && (value as { ok?: unknown }).ok === false) {
        fail((value as { reason?: unknown }).reason ?? "step returned ok:false");
        return;
      }
      progress.last_success_tick = system.currentTick ?? null;
      progress.completed++;
      this.observer?.success(progress);
      busy = false;
      if (progress.completed === total) finish("completed");
    };
    const run = () => {
      if (!current() || busy || !this.ready) return;
      busy = true;
      progress.status = "running";
      try {
        const value = step(progress.completed);
        if (value && typeof (value as PromiseLike<unknown>).then === "function") {
          void Promise.resolve(value).then(success).catch(fail);
        } else success(value);
      } catch (error) {
        fail(error);
      }
    };
    const delay = Math.max(1, Math.floor(Number.isFinite(ticks) ? ticks : 1));
    if (kind === "batch") {
      if (!system.runJob || !system.clearJob) throw new Error("system.runJob is unavailable");
      const job = function* () {
        while (current()) {
          if (total === 0) {
            finish("completed");
            return;
          }
          run();
          yield;
        }
      };
      handle = system.runJob(job());
    } else if (kind === "every") {
      if (!system.runInterval) throw new Error("system.runInterval is unavailable");
      handle = system.runInterval(run, delay);
    } else {
      const timeout = () => {
        if (!current()) return;
        if (!this.ready) {
          try { handle = system.runTimeout(timeout, 1); } catch (error) { fail(error); }
        }
        else {
          fired = true;
          run();
        }
      };
      handle = system.runTimeout(timeout, delay);
    }
    previous?.clear();
    this.tasks.set(key, task);
    active.add(task);
    this.history.delete(key);
    this.history.set(key, progress);
    if (this.history.size > MAX_TIMERS_PER_OWNER) {
      for (const old of this.history.keys()) {
        if (!this.tasks.has(old)) {
          this.history.delete(old);
          break;
        }
      }
    }
    return handle;
  }
}
