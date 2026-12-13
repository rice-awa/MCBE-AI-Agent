import type { CapabilityContext } from "../../sdk";
import { utf8ByteLength } from "../../../../../mcbe-ws-sdk/addon/scripts/bridge/chunking";

import { checkCode } from "./guards";
import { assertWorldReady, currentGeneration, currentHostEpoch, isCurrentGeneration } from "./lifecycle";
import { isEvalAvailable } from "./probe";
import { MAX_CODE_BYTES, buildContext, createLogCollector, type EvalContext } from "./runtime";
import { UNAVAILABLE_SYSTEM, cancelTimerOwner, createTimerOwner, type SystemLike, type TimerOwner } from "./timers";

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
  ownerOnly: boolean;
  hits: number;
  successes: number;
  failures: number;
  lastError?: string;
  failureKind?: "HANDLER_RETURNED_FALSE" | "HANDLER_THROW" | "HANDLER_REJECTED";
  lastTriggerTick?: number;
  lastTriggerPlayer?: string;
  asyncTasks: number;
  temporaryRequestId?: string;
  version: number;
  generation: number;
  lastNotifyTick: number;
  client?: CapabilityContext["client"];
  system: SystemLike;
  timerOwner: TimerOwner;
  unsub: () => void;
};

const registry = new Map<string, Subscription>();
const closedTemporaryRequests = new Set<string>();
const MAX_CLOSED_TEMPORARY_REQUESTS = 1024;
let playerLeaveRegistered = false;

function registryKey(owner: string, key: string): string {
  return `${owner}\u0000${key}`;
}

function temporaryLifecycleKey(owner: string, requestId: string, version?: number): string {
  return `${owner}\u0000${requestId}\u0000${version === undefined ? "*" : version}`;
}

function rememberClosedTemporaryRequest(key: string): void {
  closedTemporaryRequests.delete(key);
  closedTemporaryRequests.add(key);
  while (closedTemporaryRequests.size > MAX_CLOSED_TEMPORARY_REQUESTS) {
    const oldest = closedTemporaryRequests.values().next().value as string | undefined;
    if (oldest === undefined) break;
    closedTemporaryRequests.delete(oldest);
  }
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

type OwnedSystem = { system: SystemLike; clear: () => void };

/**
 * Per-subscription view of `system`. Native `run` / `runInterval` /
 * `runTimeout` / `runJob` handles created by the handler are otherwise owned by
 * the engine and survive unsubscribe, replacement or deletion, so the view
 * tracks them and reclaims them with the timer owner.
 *
 * After the subscription is cancelled every scheduling call returns 0 and its
 * already-scheduled callbacks stop running inline: a late engine callback that
 * runs one more time cannot write the world or start a new loop.
 *
 * Members this view does not replace are read from and called on the engine
 * object itself. Native accessors and methods may reject a foreign receiver, so
 * inheriting them through `Object.create` is not enough.
 */
function ownedSystem(base: SystemLike, live: () => boolean): OwnedSystem {
  const runs = new Set<number>();
  const jobs = new Set<number>();
  const members = base as unknown as Record<string, unknown>;
  const wrapper = Object.create(base) as Record<string, unknown>;

  const trackRun = (schedule: (callback: () => void) => number, callback: () => void): number => {
    if (!live()) return 0;
    const id = schedule(() => {
      runs.delete(id);
      if (live()) callback();
    });
    runs.add(id);
    return id;
  };

  wrapper.runTimeout = (callback: () => void, ticks: number): number =>
    trackRun((next) => base.runTimeout(next, ticks), callback);
  if (typeof members.run === "function") {
    wrapper.run = (callback: () => void): number =>
      trackRun((next) => (members.run as (next: () => void) => number).call(base, next), callback);
  }
  wrapper.clearRun = (id: number): void => {
    runs.delete(id);
    base.clearRun(id);
  };
  if (typeof base.runInterval === "function") {
    wrapper.runInterval = (callback: () => void, ticks: number): number => {
      if (!live()) return 0;
      const id = base.runInterval!(() => {
        if (live()) callback();
      }, ticks);
      runs.add(id);
      return id;
    };
  }
  if (typeof base.runJob === "function") {
    wrapper.runJob = (job: Generator<void, void, void>): number => {
      if (!live()) return 0;
      const id = base.runJob!(job);
      jobs.add(id);
      return id;
    };
  }
  if (typeof base.clearJob === "function") {
    wrapper.clearJob = (id: number): void => {
      jobs.delete(id);
      base.clearJob!(id);
    };
  }

  for (const name of ["afterEvents", "beforeEvents", "currentTick", "isEditorWorld", "serverSystemInfo"]) {
    if (!(name in members)) continue;
    Object.defineProperty(wrapper, name, {
      get: () => members[name],
      configurable: true,
    });
  }
  for (const name of ["waitTicks", "wait"]) {
    if (typeof members[name] !== "function") continue;
    wrapper[name] = (...args: unknown[]) =>
      (members[name] as (...args: unknown[]) => unknown).apply(base, args);
  }

  const clear = (): void => {
    for (const id of runs) {
      try {
        base.clearRun(id);
      } catch {
        // The engine may already have released the handle.
      }
    }
    runs.clear();
    for (const id of jobs) {
      try {
        base.clearJob?.(id);
      } catch {
        // Same for jobs.
      }
    }
    jobs.clear();
  };

  return { system: wrapper as unknown as SystemLike, clear };
}

function resolveSignal(mc: Record<string, unknown>, signal: string): { event: EventLike } | { reason: string } {
  if (signal.startsWith("world.beforeEvents") || signal.startsWith("system.beforeEvents")) {
    return { reason: "BEFORE_EVENTS_UNSUPPORTED" };
  }
  const parts = signal.split(".");
  if (parts.length !== 3 || parts[1] !== "afterEvents" || (parts[0] !== "world" && parts[0] !== "system")) {
    return { reason: "UNKNOWN_SIGNAL" };
  }
  const root = (parts[0] === "world" ? mc.world : mc.system) as { afterEvents?: Record<string, unknown> } | undefined;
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

function errorSummary(error: unknown): string {
  const message = error instanceof Error ? error.message : String(error);
  return message.replace(/[\r\n\t]+/g, " ").slice(0, 240);
}

function isBusinessFailure(value: unknown): boolean {
  return typeof value === "object" && value !== null && (value as { ok?: unknown }).ok === false;
}

export async function handleEvalSubscribe(
  payload: Record<string, unknown>,
  context: CapabilityContext
): Promise<Record<string, unknown>> {
  const epoch = currentHostEpoch();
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
  const temporaryRequestId =
    payload.temporary === true && typeof payload.request_id === "string" ? payload.request_id.trim() : undefined;
  const version =
    typeof payload.version === "number" && Number.isSafeInteger(payload.version) && payload.version >= 0
      ? payload.version
      : 1;
  const ownerOnly =
    typeof payload.owner_only === "boolean" ? payload.owner_only : owner.startsWith("player:");
  const limit = subscriptionLimit(payload.max_subscriptions);

  if (!key || !signal) {
    return {
      ok: false,
      reason: "INVALID_PARAMS",
      error: { code: "INVALID_PARAMS", message: "key and signal are required" },
    };
  }
  if (payload.temporary === true && !temporaryRequestId) {
    return {
      ok: false,
      reason: "INVALID_PARAMS",
      error: { code: "INVALID_PARAMS", message: "temporary subscriptions require request_id" },
    };
  }
  const lifecycleKey = temporaryRequestId ? temporaryLifecycleKey(owner, temporaryRequestId, version) : undefined;
  if (
    lifecycleKey &&
    (epoch !== currentHostEpoch() || closedTemporaryRequests.has(lifecycleKey) ||
      closedTemporaryRequests.has(temporaryLifecycleKey(owner, temporaryRequestId as string)))
  ) {
    return {
      ok: false,
      reason: "REQUEST_CLOSED",
      error: { code: "REQUEST_CLOSED", message: "temporary request has already ended" },
    };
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
  const composite = registryKey(owner, key);
  const generation = currentGeneration();
  const timerOwner = createTimerOwner(generation);
  const system = systemOf(mc);
  const owned = ownedSystem(system, () => !timerOwner.cancelled && isCurrentGeneration(generation));
  // The handler sees the tracked system view; the rest of the module is unchanged.
  const handlerModule: Record<string, unknown> = { ...mc, system: owned.system };
  try {
    handler = compileHandler(handlerModule, code);
  } catch (error) {
    return {
      ok: false,
      reason: "SYNTAX_ERROR",
      error: { code: "SYNTAX_ERROR", message: error instanceof Error ? error.message : String(error) },
    };
  }

  const ctx = buildContext({
    requestId: `subscribe:${key}`,
    ownerName: owner.startsWith("player:") ? owner.slice("player:".length) : undefined,
    grants: [],
    client: context.client,
    playerName: owner.startsWith("player:") ? owner.slice("player:".length) : undefined,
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
    ownerOnly,
    hits: 0,
    successes: 0,
    failures: 0,
    asyncTasks: 0,
    temporaryRequestId,
    version,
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
    entry.lastTriggerTick = typeof system.currentTick === "number" ? system.currentTick : undefined;
    const eventPlayer = event as {
      player?: { name?: unknown };
      source?: { name?: unknown };
      playerName?: unknown;
      sourceName?: unknown;
    } | null;
    const triggerPlayer =
      eventPlayer?.player?.name ??
      eventPlayer?.source?.name ??
      eventPlayer?.playerName ??
      eventPlayer?.sourceName;
    entry.lastTriggerPlayer = typeof triggerPlayer === "string" ? triggerPlayer : undefined;
    if (entry.ownerOnly && entry.lastTriggerPlayer !== entry.owner.slice("player:".length)) return;
    try {
      const result = handler(handlerModule, event, ctx);
      if (result && typeof (result as PromiseLike<unknown>).then === "function") {
        entry.asyncTasks += 1;
        void Promise.resolve(result)
          .then(
            (value: unknown) => {
              if (isBusinessFailure(value)) {
                entry.failures += 1;
                entry.failureKind = "HANDLER_RETURNED_FALSE";
                entry.lastError = "handler returned ok:false";
              } else entry.successes += 1;
            },
            (error: unknown) => {
              entry.failures += 1;
              entry.failureKind = "HANDLER_REJECTED";
              entry.lastError = errorSummary(error);
            }
          )
          .finally(() => {
            entry.asyncTasks = Math.max(0, entry.asyncTasks - 1);
            notifyHit(entry);
          });
      } else {
        if (isBusinessFailure(result)) {
          entry.failures += 1;
          entry.failureKind = "HANDLER_RETURNED_FALSE";
          entry.lastError = "handler returned ok:false";
        } else entry.successes += 1;
      }
    } catch (error) {
      entry.failures += 1;
      entry.failureKind = "HANDLER_THROW";
      entry.lastError = errorSummary(error);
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

  if (
    lifecycleKey &&
    (epoch !== currentHostEpoch() || closedTemporaryRequests.has(lifecycleKey) ||
      closedTemporaryRequests.has(temporaryLifecycleKey(owner, temporaryRequestId as string)))
  ) {
    try {
      if (subscription && typeof subscription.unsubscribe === "function") subscription.unsubscribe();
      else resolved.event.unsubscribe?.(callback);
    } catch {
      // A closed request must not leave its late registration active.
    }
    cancelTimerOwner(timerOwner, system);
    owned.clear();
    return {
      ok: false,
      reason: "REQUEST_CLOSED",
      error: { code: "REQUEST_CLOSED", message: "temporary request ended during registration" },
    };
  }

  entry.unsub = () => {
    try {
      if (subscription && typeof subscription.unsubscribe === "function") subscription.unsubscribe();
      else if (typeof resolved.event.unsubscribe === "function") resolved.event.unsubscribe(callback);
    } catch {
      // Already removed by the engine, for example after /reload.
    }
    owned.clear();
    cancelTimerOwner(entry.timerOwner, entry.system);
  };

  removeEntry(composite);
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

// The world list is shared: never forward event identity or script-controlled error text.
export function deploymentStats(owner: string, key: string, version: number, signal: string) {
  const entry = registry.get(registryKey(owner, key));
  if (!entry || entry.version !== version || entry.signal !== signal || !isCurrentGeneration(entry.generation)) {
    return undefined;
  }
  return {
    hits: entry.hits,
    successes: entry.successes,
    failures: entry.failures,
    async_tasks: entry.asyncTasks,
    ...(entry.lastTriggerTick === undefined ? {} : { last_trigger_tick: entry.lastTriggerTick }),
    ...(entry.failureKind === undefined ? {} : { last_error: entry.failureKind }),
  };
}

export function handleEvalRegistry(): Record<string, unknown> {
  return {
    ok: true,
    size: registry.size,
    entries: [...registry.values()].map((entry) => registryRow(entry)),
  };
}

/**
 * Build the public entry explicitly. MCBEWS/2 rejects `undefined` values during
 * encoding, so optional fields are added only when the subscription actually
 * recorded them; measured zeros, `false` and contract-level `null` stay intact.
 */
function registryRow(entry: Subscription): Record<string, unknown> {
  const row: Record<string, unknown> = {
    key: entry.key,
    signal: entry.signal,
    owner: entry.owner,
    owner_only: entry.ownerOnly,
    hits: entry.hits,
    successes: entry.successes,
    failures: entry.failures,
    async_tasks: entry.asyncTasks,
    version: entry.version,
  };
  if (entry.lastError !== undefined) row.last_error = entry.lastError;
  if (entry.lastTriggerTick !== undefined) row.last_trigger_tick = entry.lastTriggerTick;
  if (entry.lastTriggerPlayer !== undefined) row.last_trigger_player = entry.lastTriggerPlayer;
  if (entry.temporaryRequestId !== undefined) row.temporary_request_id = entry.temporaryRequestId;
  return row;
}

export function clearSubscriptionsForOwner(owner: string): number {
  let removed = 0;
  for (const entry of [...registry.values()]) {
    if (entry.owner !== owner) continue;
    if (removeEntry(entry.registryKey) !== undefined) removed += 1;
  }
  return removed;
}

export function clearHostSubscriptions(): void {
  for (const entry of registry.values()) {
    if (entry.temporaryRequestId) removeEntry(entry.registryKey);
  }
}

/** Remove only temporary registrations owned by a specific execution request. */
export function clearTemporarySubscriptions(owner: string, requestId: string, version?: number): number {
  rememberClosedTemporaryRequest(temporaryLifecycleKey(owner, requestId, version));
  let removed = 0;
  for (const entry of [...registry.values()]) {
    if (entry.owner !== owner || entry.temporaryRequestId !== requestId) continue;
    if (version !== undefined && entry.version !== version) continue;
    if (removeEntry(entry.registryKey)) removed += 1;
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
          | {
              afterEvents?: { playerLeave?: { subscribe?: (cb: (event: { playerName?: string }) => void) => unknown } };
            }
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
  closedTemporaryRequests.clear();
}
