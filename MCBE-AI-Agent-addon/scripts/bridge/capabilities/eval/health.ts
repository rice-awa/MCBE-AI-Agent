import { getClient } from "../../hostClient";
import { isRestricted, scheduleWritable } from "./release";
import type { SystemLike } from "./scheduler";
import { stackFrames } from "./stack";

export type Identity = {
  execution_id: string;
  target: "temporary" | "schedule" | "subscription" | "world";
  deployment_id?: string;
  version?: number;
  key?: string;
  turn_id?: string;
};
export type Phase = "event" | "interval" | "after" | "batch" | "job" | "run" | "timeout";
type Source = {
  phase: Phase;
  schedule_key?: string;
  signal?: string;
  stage?: "cleanup";
  attempts?: number;
};
let sequence = 0;
const MAX_ERRORS = 8;

// MCBEWS/2 accepts Unicode scalars only. Bound by code point, not UTF-16 units.
export function wireText(text: string, limit: number): string {
  return Array.from(text.slice(0, limit * 2)).slice(0, limit).join("").replace(/[\p{C}\p{Z}]/gu, " ");
}

function detail(error: unknown, header: number) {
  let name = "Error";
  let message = "callback failed";
  let stack: string | undefined;
  try {
    message = String(error instanceof Error ? error.message : error);
    if (error instanceof Error) {
      name = wireText(String(error.name), 64).trim() || name;
      stack = error.stack;
    }
  } catch { /* A throwing getter must not escape the engine callback. */ }
  const frames = stackFrames(typeof stack === "string" ? stack.slice(0, 4096) : undefined, header, 8);
  const text = wireText(message, 240);
  return { name, message: text, frames,
    ...(message.length > text.length || (stack && stack.length > 4096) ? { truncated: true } : {}) };
}

type Fault = Identity & Source & {
  instance_id: string; seq: number; occurrences: number; tick: number;
  error: ReturnType<typeof detail>; faulted_task_stopped: boolean;
};

/** Only immutable identifiers and bounded diagnostic data survive disposal. */
export class Health {
  readonly instance_id = `i${Date.now().toString(36)}-${++sequence}`;
  readonly faults = new Map<string, Fault>();
  /** Raw scheduler used only to defer reporting out of restricted execution. */
  system?: SystemLike;
  private unresolved = new Set<string>();
  private overflow = false;
  private lastSuccess: number | null = null;
  private completed = 0;
  private taskFailures = 0;
  private eventFailures = 0;
  terminal?: "stopped" | "replaced";

  constructor(readonly player: string, readonly identity: Identity, readonly header = 3) {}

  success(tick: number | null, key?: string) {
    this.lastSuccess = tick;
    this.completed++;
    if (key) this.unresolved.delete(key);
  }

  failure(source: Source, error: unknown, tick = 0) {
    if (this.terminal) return;
    if (source.phase === "event") this.eventFailures++;
    else this.taskFailures++;
    this.addFault(source, error, tick);
  }

  /**
   * Record an engine unbind that still failed after bounded retries. Cleanup
   * happens after cancellation, so this stays visible even when terminal.
   */
  cleanupFailure(
    error: unknown,
    tick = 0,
    source: { signal?: string; schedule_key?: string; attempts?: number } = {},
  ) {
    this.addFault({ phase: "event", stage: "cleanup", ...source }, error, tick);
  }

  private addFault(source: Source, error: unknown, tick: number) {
    const data = detail(error, this.header);
    const fingerprint = JSON.stringify([source, data.name, data.frames[0]]);
    const prior = this.faults.get(fingerprint);
    if (prior || this.faults.size < MAX_ERRORS) this.unresolved.add(source.schedule_key ?? fingerprint);
    if (prior) {
      prior.occurrences++;
      return;
    }
    if (this.faults.size >= MAX_ERRORS) {
      this.overflow = true;
      return;
    }
    const fault: Fault = {
      ...this.identity, instance_id: this.instance_id, phase: source.phase, seq: this.faults.size + 1,
      ...(source.signal ? { signal: wireText(source.signal, 128) } : {}),
      ...(source.schedule_key ? { schedule_key: wireText(source.schedule_key, 80) } : {}),
      ...(source.stage ? { stage: source.stage } : {}),
      ...(source.attempts !== undefined ? { attempts: source.attempts } : {}),
      tick, error: data, occurrences: 1, faulted_task_stopped: source.phase !== "event",
    };
    this.faults.set(fingerprint, fault);
    this.publish(fault);
  }

  private publish(fault: Fault) {
    if (!this.player || !this.identity.execution_id) return;
    // Resolve the admitted endpoint at send time, never retain a publishing client.
    const client = getClient();
    if (!client) return;
    const payload = { ...fault };
    const deliver = () => {
      if (getClient() === client) return client.notify?.("host.script.runtime_error", payload);
    };
    const later = () => {
      void Promise.resolve().then(deliver).catch(() => {});
    };
    // Notifications send a carrier command through the bridge player, which is
    // a restricted write when reported from a before-event callback.
    if (isRestricted() && scheduleWritable(this.system, later)) return;
    later();
  }

  summary(listeners: number, active: number, running: boolean, shared = false) {
    const state = this.terminal ?? (this.unresolved.size || this.overflow ? "failed" : active ?
      (running ? "running" : "registered") : listeners ? "waiting_event" : "stopped");
    return {
      ...(shared ? { target: this.identity.target } : this.identity), instance_id: this.instance_id,
      state, listeners, active_tasks: active, completed: this.completed, last_success_tick: this.lastSuccess,
      task_failures: this.taskFailures, event_failures: this.eventFailures, errors_truncated: this.overflow,
    };
  }
}
