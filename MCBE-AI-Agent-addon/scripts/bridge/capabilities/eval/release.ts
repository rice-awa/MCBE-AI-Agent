import type { SystemLike } from "./scheduler";

/** Entry timeout ends at publication, independently of the owner's lifetime. */
export function watchEntry(system: SystemLike, deadline: number, expire: () => void): () => void {
  let active = true;
  let handle: number;
  const monitor = () => {
    if (!active) return;
    const remaining = deadline - Date.now();
    if (remaining > 0) {
      handle = system.runTimeout(monitor, Math.max(1, Math.ceil(remaining / 50)));
      return;
    }
    active = false;
    expire();
  };
  monitor();
  return () => {
    if (!active) return;
    active = false;
    releaseEngine(monitor, () => system.clearRun(handle), { system });
  };
}

/** Bounded retries for an engine unbind that failed (usually restricted execution). */
export const MAX_RELEASE_ATTEMPTS = 8;

export type ReleaseFailure = (error: unknown, attempts: number) => void;

let restrictedDepth = 0;

/** Mark the current call stack as restricted-execution (before-event callbacks). */
export function enterRestricted(): void {
  restrictedDepth += 1;
}

export function leaveRestricted(): void {
  if (restrictedDepth > 0) restrictedDepth -= 1;
}

export function isRestricted(): boolean {
  return restrictedDepth > 0;
}

/** Run `callback` while counting it as restricted execution when `restricted` is true. */
export function inRestricted<T>(restricted: boolean, callback: () => T): T {
  if (!restricted) return callback();
  enterRestricted();
  try {
    return callback();
  } finally {
    leaveRestricted();
  }
}

export function isBeforeSignal(signal: string): boolean {
  const parts = signal.split(".");
  return parts.length === 3 && parts[1] === "beforeEvents";
}

type Runner = (callback: () => void) => void;

function writableRunner(system: SystemLike | undefined): Runner | undefined {
  if (!system) return undefined;
  const run = (system as { run?: (callback: () => void) => number }).run;
  if (typeof run === "function") return (callback) => { run.call(system, callback); };
  if (typeof system.runTimeout === "function") return (callback) => { system.runTimeout(callback, 1); };
  return undefined;
}

/**
 * Schedule best-effort work for a writable phase (usually the next tick).
 * Returns false when no scheduler is available or scheduling itself failed.
 */
export function scheduleWritable(system: SystemLike | undefined, callback: () => void): boolean {
  const runner = writableRunner(system);
  if (!runner) return false;
  try {
    runner(() => {
      try {
        callback();
      } catch {
        // Deferred work must not escape into the engine callback.
      }
    });
    return true;
  } catch {
    return false;
  }
}

type Pending = {
  token: object;
  attempt: () => void;
  runner: Runner;
  onFailure?: ReleaseFailure;
  attempts: number;
  error: unknown;
};

const claimed = new WeakSet<object>();
const pending = new Set<Pending>();

function finishPending(entry: Pending, error?: unknown): void {
  pending.delete(entry);
  if (error !== undefined) {
    try {
      entry.onFailure?.(error, entry.attempts);
    } catch {
      // A failing diagnostic hook must not break cleanup.
    }
  }
}

function retry(entry: Pending): void {
  if (!pending.has(entry)) return;
  try {
    entry.attempt();
    finishPending(entry);
    return;
  } catch (error) {
    entry.error = error;
    entry.attempts += 1;
    if (entry.attempts >= MAX_RELEASE_ATTEMPTS) {
      finishPending(entry, error);
      return;
    }
    try {
      entry.runner(() => retry(entry));
    } catch (scheduleError) {
      finishPending(entry, scheduleError ?? error);
    }
  }
}

/**
 * Idempotent engine unbind shared by native proxies and root subscriptions.
 *
 * The caller must stop dispatch first (remove the resource from its owner).
 * The exact callback/token captured by `attempt` is retried on a writable
 * schedule when the first attempt throws, so cleanup never depends on the
 * cancelled owner, user quotas or the event type being removed.
 */
export function releaseEngine(
  token: object,
  attempt: () => void,
  options: { system?: SystemLike; onFailure?: ReleaseFailure } = {},
): void {
  if (claimed.has(token)) return;
  claimed.add(token);
  try {
    attempt();
    return;
  } catch (error) {
    const runner = writableRunner(options.system);
    if (!runner) {
      try {
        options.onFailure?.(error, 1);
      } catch {
        // Diagnostic failures are non-fatal.
      }
      return;
    }
    const entry: Pending = {
      token, attempt, runner, onFailure: options.onFailure, attempts: 1, error,
    };
    pending.add(entry);
    try {
      runner(() => retry(entry));
    } catch (scheduleError) {
      finishPending(entry, scheduleError ?? error);
    }
  }
}

/** @internal Number of unbind retries still waiting for a writable phase. */
export function pendingReleasesForTests(): number {
  return pending.size;
}
