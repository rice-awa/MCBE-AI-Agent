import type { CapabilityContext } from "../../sdk";
import { utf8ByteLength } from "../../../../../mcbe-ws-sdk/addon/scripts/bridge/chunking";

import { checkCode } from "./guards";
import { assertWorldReady, currentGeneration, isCurrentGeneration } from "./lifecycle";
import { isEvalAvailable } from "./probe";
import {
  MAX_CODE_BYTES,
  buildContext,
  createLogCollector,
  type EvalContext,
} from "./runtime";
import {
  UNAVAILABLE_SYSTEM,
  clearTimers,
  createTimerOwner,
  type SystemLike,
  type TimerOwner,
} from "./timers";

export const MAX_SUBSCRIPTIONS = 32;
export const MAX_SUBSCRIPTIONS_CAP = 256;

type EventLike = {
  subscribe: (callback: (event: unknown) => void) => { unsubscribe?: () => void } | void;
  unsubscribe?: (callback: (event: unknown) => void) => void;
};

type Subscription = {
  registryKey: string;
  key: string;
  signal: string;
  owner: string;
  hits: number;
  generation: number;
  lastNotifyTick: number;
  client?: CapabilityContext["client"];
  system: SystemLike;
  timerOwner: TimerOwner;
  unsub: () => void;
};

const registry = new Map<string, Subscription>();
let playerLeaveRegistered = false;

function registryKey(owner: string, key: string): string {
  return `${owner}\u0000${key}`;
}

function subscriptionLimit(value: unknown): number {
  if (typeof value !== "number" || !Number.isFinite(value)) return MAX_SUBSCRIPTIONS;
  return Math.min(MAX_SUBSCRIPTIONS_CAP, Math.max(1, Math.floor(value)));
}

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

function resolveSignal(mc: Record<string, unknown>, signal: string): { event: EventLike } | { reason: string } {
  if (signal.startsWith("world.beforeEvents") || signal.startsWith("system.beforeEvents")) {
    return { reason: "BEFORE_EVENTS_UNSUPPORTED" };
  }
  const parts = signal.split(".");
  if (parts.length !== 3 || parts[1] !== "afterEvents" || (parts[0] !== "world" && parts[0] !== "system")) {
    return { reason: "UNKNOWN_SIGNAL" };
  }
  const root = (parts[0] === "world" ? mc.world : mc.system) as
    | { afterEvents?: Record<string, unknown> }
    | undefined;
  const event = root?.afterEvents?.[parts[2]] as EventLike | undefined;
  if (!event || typeof event.subscribe !== "function") return { reason: "UNKNOWN_SIGNAL" };
  return { event };
}

function compileHandler(
  mc: Record<string, unknown>,
  code: string
): (module: Record<string, unknown>, event: unknown, ctx: EvalContext) => unknown {
  const keys = Object.keys(mc)
    .filter((key) => /^[A-Za-z_$][A-Za-z0-9_$]*$/.test(key) && key !== "default")
    .join(",");
  return new Function(
    "__mc",
    "__ev",
    "__ctx",
    `"use strict";\nconst {${keys}} = __mc;\nconst ctx = __ctx;\n${code}`
  ) as (module: Record<string, unknown>, event: unknown, ctx: EvalContext) => unknown;
}

function notifyHit(entry: Subscription): void {
  const tick = typeof entry.system.currentTick === "number" ? entry.system.currentTick : undefined;
  if (tick !== undefined && tick === entry.lastNotifyTick) return;
  if (tick !== undefined) entry.lastNotifyTick = tick;

  const client = entry.client;
  if (!client || typeof client.notify !== "function") return;
  try {
    void Promise.resolve(client.notify("eval_event", { key: entry.key, signal: entry.signal, hits: entry.hits })).catch(
      () => {}
    );
  } catch {
    // Best-effort notification; a closed endpoint must not break dispatch.
  }
}

function removeEntry(composite: string): Subscription | undefined {
  const entry = registry.get(composite);
  if (!entry) return undefined;
  registry.delete(composite);
  entry.unsub();
  return entry;
}

export async function handleEvalSubscribe(
  payload: Record<string, unknown>,
  context: CapabilityContext
): Promise<Record<string, unknown>> {
  if (!isEvalAvailable()) {
    return {
      ok: false,
      reason: "EVAL_UNAVAILABLE",
      error: { code: "EVAL_UNAVAILABLE", message: "script_eval is not enabled" },
    };
  }
  if (!(await assertWorldReady())) {
    return { ok: false, reason: "WORLD_NOT_READY", error: { code: "WORLD_NOT_READY", message: "world is not ready" } };
  }

  const key = typeof payload.key === "string" ? payload.key.trim() : "";
  const signal = typeof payload.signal === "string" ? payload.signal.trim() : "";
  const code = typeof payload.code === "string" ? payload.code : "";
  const owner = typeof payload.owner === "string" ? payload.owner : "";
  const limit = subscriptionLimit(payload.max_subscriptions);

  if (!key || !signal) {
    return { ok: false, reason: "INVALID_PARAMS", error: { code: "INVALID_PARAMS", message: "key and signal are required" } };
  }
  if (utf8ByteLength(code) > MAX_CODE_BYTES) {
    return {
      ok: false,
      reason: "CODE_TOO_LARGE",
      error: { code: "CODE_TOO_LARGE", message: `code exceeds ${MAX_CODE_BYTES} bytes` },
    };
  }

  const guard = checkCode(code);
  if (!guard.ok) {
    return { ok: false, reason: "GUARD_REJECTED", error: { code: "GUARD_REJECTED", message: guard.message } };
  }

  let mc: Record<string, unknown>;
  try {
    mc = moduleOf(await import("@minecraft/server" /* webpackIgnore: true */));
  } catch {
    return {
      ok: false,
      reason: "EVAL_UNAVAILABLE",
      error: { code: "EVAL_UNAVAILABLE", message: "@minecraft/server is unavailable" },
    };
  }

  const resolved = resolveSignal(mc, signal);
  if ("reason" in resolved) {
    return {
      ok: false,
      reason: resolved.reason,
      error: { code: resolved.reason, message: `cannot resolve signal: ${signal}` },
    };
  }

  let handler: ReturnType<typeof compileHandler>;
  try {
    handler = compileHandler(mc, code);
  } catch (error) {
    return {
      ok: false,
      reason: "SYNTAX_ERROR",
      error: { code: "SYNTAX_ERROR", message: error instanceof Error ? error.message : String(error) },
    };
  }

  const composite = registryKey(owner, key);
  removeEntry(composite);

  const generation = currentGeneration();
  const timerOwner = createTimerOwner(generation);
  const system = systemOf(mc);
  const ctx = buildContext({
    requestId: `subscribe:${key}`,
    grants: [],
    client: context.client,
    timerOwner,
    system,
    logs: createLogCollector(),
    generation,
  });

  const entry: Subscription = {
    registryKey: composite,
    key,
    signal,
    owner,
    hits: 0,
    generation,
    lastNotifyTick: -1,
    client: context.client,
    system,
    timerOwner,
    unsub: () => {},
  };

  const callback = (event: unknown): void => {
    if (!isCurrentGeneration(entry.generation) || entry.timerOwner.cancelled) return;
    entry.hits += 1;
    try {
      handler(mc, event, ctx);
    } catch {
      // A broken handler must not interrupt the engine's event dispatch.
    }
    notifyHit(entry);
  };

  let subscription: { unsubscribe?: () => void } | void;
  try {
    subscription = resolved.event.subscribe(callback);
  } catch (error) {
    return {
      ok: false,
      reason: "UNKNOWN_SIGNAL",
      error: { code: "UNKNOWN_SIGNAL", message: error instanceof Error ? error.message : String(error) },
    };
  }

  entry.unsub = () => {
    try {
      if (subscription && typeof subscription.unsubscribe === "function") subscription.unsubscribe();
      else if (typeof resolved.event.unsubscribe === "function") resolved.event.unsubscribe(callback);
    } catch {
      // Already removed by the engine, for example after /reload.
    }
    clearTimers(entry.timerOwner, entry.system);
  };

  registry.set(composite, entry);

  let evicted: string | undefined;
  while (registry.size > limit) {
    const oldest = registry.keys().next().value as string | undefined;
    if (oldest === undefined || oldest === composite) break;
    evicted = removeEntry(oldest)?.key;
  }

  return { ok: true, key, owner, signal, active: true, ...(evicted === undefined ? {} : { evicted }) };
}

export function handleEvalUnsubscribe(payload: Record<string, unknown>): Record<string, unknown> {
  const key = typeof payload.key === "string" ? payload.key.trim() : "";
  const owner = typeof payload.owner === "string" ? payload.owner : "";
  const removed = removeEntry(registryKey(owner, key)) !== undefined;
  return { ok: true, key, owner, removed };
}

export function handleEvalRegistry(): Record<string, unknown> {
  return {
    ok: true,
    size: registry.size,
    entries: [...registry.values()].map((entry) => ({
      key: entry.key,
      signal: entry.signal,
      owner: entry.owner,
      hits: entry.hits,
    })),
  };
}

export function clearSubscriptionsForOwner(owner: string): number {
  let removed = 0;
  for (const entry of [...registry.values()]) {
    if (entry.owner !== owner) continue;
    if (removeEntry(entry.registryKey) !== undefined) removed += 1;
  }
  return removed;
}

/** Register the per-generation `playerLeave` cleanup once the world is loaded. */
export function registerPlayerLeaveCleanup(): void {
  if (playerLeaveRegistered) return;
  playerLeaveRegistered = true;

  void (async () => {
    try {
      const mc = moduleOf(await import("@minecraft/server" /* webpackIgnore: true */));
      const generation = currentGeneration();
      const playerLeave = (
        mc.world as
          | { afterEvents?: { playerLeave?: { subscribe?: (cb: (event: { playerName?: string }) => void) => unknown } } }
          | undefined
      )?.afterEvents?.playerLeave;
      if (typeof playerLeave?.subscribe !== "function") {
        playerLeaveRegistered = false;
        return;
      }
      playerLeave.subscribe((event) => {
        if (!isCurrentGeneration(generation)) return;
        if (typeof event?.playerName === "string") clearSubscriptionsForOwner(`player:${event.playerName}`);
      });
    } catch {
      playerLeaveRegistered = false;
    }
  })();
}

/** @internal Reset registry bookkeeping between tests. */
export function resetSubscriptionsForTests(): void {
  for (const composite of [...registry.keys()]) removeEntry(composite);
  playerLeaveRegistered = false;
}
