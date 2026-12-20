import type { CapabilityContext } from "../../sdk";
import { utf8ByteLength } from "../../sdk";

import { Health, wireText } from "./health";
import { resetWorkspaceDeploymentsForTests } from "./workspaceDeployments";
import { checkCode } from "./guards";
import { assertWorldReady, currentGeneration, currentHostEpoch, onWorldReload, isCurrentGeneration } from "./lifecycle";
import { isEvalAvailable } from "./probe";
import { MAX_CODE_BYTES, buildContext, createLogCollector, type EvalContext } from "./runtime";
import { ownedModule } from "./native";
import {
  inRestricted, isBeforeSignal, isRestricted, releaseEngine, scheduleWritable,
} from "./release";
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
  filtered: number;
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
  unsub: (reason?: "replaced" | "stopped") => void;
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

const SIGNAL_MEMBER = /^[A-Za-z_$][A-Za-z0-9_$]*$/;
const SIGNAL_FORMS = "world.beforeEvents.*, world.afterEvents.* or system.afterEvents.*";

type Actor = { typeId?: string; name?: string };

/** Player-typed fields have a different contract from a general Entity. */
function triggerPlayer(signal: string, event: unknown): string | undefined {
  const e = event as {
    player?: Actor; playerName?: string; entity?: Actor; source?: Actor; sourceEntity?: Actor;
    damagingEntity?: Actor; damageSource?: { damagingEntity?: Actor };
  };
  const player = (entity?: Actor) => entity?.typeId === "minecraft:player" ? entity.name : undefined;
  try {
    switch (signal) {
      case "system.afterEvents.scriptEventReceive":
        return player(e.sourceEntity);
      case "world.beforeEvents.entityItemPickup":
      case "world.afterEvents.entityItemPickup":
      case "world.afterEvents.entityItemDrop":
        return player(e.entity);
      case "world.afterEvents.entityHitBlock":
      case "world.afterEvents.entityHitEntity":
        return player(e.damagingEntity);
      case "world.beforeEvents.entityHurt":
      case "world.afterEvents.entityHurt":
      case "world.afterEvents.entityDie":
        return player(e.damageSource?.damagingEntity);
      case "world.afterEvents.playerJoin":
      case "world.afterEvents.playerLeave":
        return e.playerName;
      case "world.afterEvents.projectileHitBlock":
      case "world.afterEvents.projectileHitEntity":
      case "world.afterEvents.buttonPush":
      case "world.afterEvents.pressurePlatePush":
      case "world.afterEvents.targetBlockHit":
      case "world.afterEvents.blockExplode":
      case "world.afterEvents.explosion":
      case "world.beforeEvents.explosion":
        return player(e.source);
      default: {
        const actor = /^world\.(before|after)Events\.item/.test(signal) ? e.source
          : /^world\.(before|after)Events\.(player|leverAction)/.test(signal) ? e.player : undefined;
        return actor?.typeId === undefined ? actor?.name : player(actor);
      }
    }
  } catch {
    // An entity may already be invalid when the callback reads it.
    return undefined;
  }
}

function resolveSignal(
  mc: Record<string, unknown>,
  signal: string,
): { event: EventLike } | { reason: string; message: string } {
  const parts = signal.split(".");
  if (parts.length !== 3 || !SIGNAL_MEMBER.test(parts[2])) {
    return { reason: "UNKNOWN_SIGNAL", message: `cannot resolve signal: ${signal}; expected ${SIGNAL_FORMS}` };
  }
  const [rootName, family, member] = parts;
  if (rootName === "system" && family === "beforeEvents") {
    return {
      reason: "BEFORE_EVENTS_UNSUPPORTED",
      message: "system.beforeEvents cannot be registered dynamically; use world.beforeEvents.* or afterEvents.*",
    };
  }
  const allowed =
    (rootName === "world" && (family === "beforeEvents" || family === "afterEvents")) ||
    (rootName === "system" && family === "afterEvents");
  if (!allowed) {
    return { reason: "UNKNOWN_SIGNAL", message: `cannot resolve signal: ${signal}; expected ${SIGNAL_FORMS}` };
  }
  const root = (rootName === "world" ? mc.world : mc.system) as
    | { beforeEvents?: Record<string, unknown>; afterEvents?: Record<string, unknown> }
    | undefined;
  const event = root?.[family]?.[member] as EventLike | undefined;
  if (!event || typeof event.subscribe !== "function") {
    return {
      reason: "UNKNOWN_SIGNAL",
      message: `cannot resolve signal: ${signal}; event is unavailable; expected ${SIGNAL_FORMS}`,
    };
  }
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
  const deliver = () => {
    try {
      void Promise.resolve(client.notify("eval_event", { key: entry.key, signal: entry.signal, hits: entry.hits })).catch(
        () => {}
      );
    } catch {
      // Best-effort notification; a closed endpoint must not break dispatch.
    }
  };
  // The bridge notification sends a carrier command; defer it out of a
  // restricted before-event callback to the next writable phase.
  if (isRestricted() && scheduleWritable(entry.system, deliver)) return;
  deliver();
}

function removeEntry(composite: string, reason?: "replaced" | "stopped"): Subscription | undefined {
  const entry = registry.get(composite);
  if (!entry) return undefined;
  registry.delete(composite);
  entry.unsub(reason);
  return entry;
}

function errorSummary(error: unknown): string {
  const message = error instanceof Error ? error.message : String(error);
  return wireText(message, 240);
}

function isBusinessFailure(value: unknown): boolean {
  return typeof value === "object" && value !== null && (value as { ok?: unknown }).ok === false;
}

export async function handleEvalSubscribe(
  payload: Record<string, unknown>,
  context: CapabilityContext
): Promise<Record<string, unknown>> {
  const epoch = currentHostEpoch();
  const generation = currentGeneration();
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

  if (epoch !== currentHostEpoch() || !isCurrentGeneration(generation)) return { ok: false, reason: "REQUEST_CLOSED" };
  return registerSubscription(mc, payload, context);
}

/** No await between binding a dormant candidate, persisting it and swapping owners. */
export function registerSubscription(
  mc: Record<string, unknown>, payload: Record<string, unknown>, context: CapabilityContext,
  commit?: () => void,
): Record<string, unknown> {
  const epoch = currentHostEpoch();
  if (!isEvalAvailable()) return { ok: false, reason: "EVAL_UNAVAILABLE" };
  if (context.cancellation?.cancelled) return { ok: false, reason: "CANCELLED" };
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

  if (!key || !signal || key !== wireText(key, 128)) {
    return {
      ok: false,
      reason: "INVALID_PARAMS",
      error: { code: "INVALID_PARAMS", message: "key and signal are required; key must be printable and at most 128 characters" },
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

  const resolved = resolveSignal(mc, signal);
  if ("reason" in resolved) {
    return {
      ok: false,
      reason: resolved.reason,
      error: { code: resolved.reason, message: resolved.message },
    };
  }

  let handler: ReturnType<typeof compileHandler>;
  const composite = registryKey(owner, key);
  const generation = currentGeneration();
  if (!registry.has(composite) && registry.size >= limit) return { ok: false, reason: "SUBSCRIPTION_LIMIT" };
  const world = owner.startsWith("world-deployment:");
  const publisher = world ? (typeof payload.player === "string" ? payload.player : "") :
    owner.startsWith("player:") ? owner.slice(7) : "";
  const system = systemOf(mc);
  const health = new Health(publisher, {
    target: world ? "world" : "subscription", version,
    ...(world ? { deployment_id: key } : { key }),
    ...(temporaryRequestId ? { turn_id: temporaryRequestId } : {}),
    execution_id: typeof payload.execution_id === "string" ? payload.execution_id : "",
  });
  health.system = system;
  const timerOwner = createTimerOwner(generation, health);
  timerOwner.scheduler.ready = false;
  timerOwner.system = system;
  const handlerModule = ownedModule(mc, system, timerOwner);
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
    client: world ? undefined : context.client,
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
    filtered: 0,
    successes: 0,
    failures: 0,
    asyncTasks: 0,
    temporaryRequestId,
    version,
    generation,
    lastNotifyTick: -1,
    client: world ? undefined : context.client,
    system,
    timerOwner,
    unsub: () => {},
  };

  const live = () => timerOwner.live() && timerOwner.scheduler.ready;
  const failed = (kind: NonNullable<Subscription["failureKind"]>, error: unknown) => {
    if (!live()) return;
    entry.failures++;
    entry.failureKind = kind;
    health.failure({ phase: "event", signal }, error, system.currentTick);
    try { entry.lastError = errorSummary(error); } catch { entry.lastError = "handler failed"; }
  };
  const success = (value: unknown) => {
    if (!live()) return;
    if (isBusinessFailure(value)) failed("HANDLER_RETURNED_FALSE", (value as {reason?: unknown}).reason ?? "handler returned ok:false");
    else entry.successes++;
  };
  const restricted = isBeforeSignal(signal);
  const callback = (event: unknown): void => {
    if (!live()) return;
    inRestricted(restricted, () => {
      entry.hits += 1;
      entry.lastTriggerTick = typeof system.currentTick === "number" ? system.currentTick : undefined;
      const actor = world ? undefined : triggerPlayer(signal, event);
      entry.lastTriggerPlayer = actor === publisher ? actor : undefined;
      if (entry.ownerOnly && entry.lastTriggerPlayer !== entry.owner.slice("player:".length)) {
        entry.filtered++;
        notifyHit(entry);
        return;
      }
      try {
        const result = handler(handlerModule, event, ctx);
        if (result && typeof (result as PromiseLike<unknown>).then === "function") {
          entry.asyncTasks += 1;
          // Continuations after the first await run in the writable phase.
          void Promise.resolve(result).then(
            (value) => success(value),
          ).catch(
            (error) => failed("HANDLER_REJECTED", error),
          ).finally(() => {
            if (!live()) return;
            entry.asyncTasks = Math.max(0, entry.asyncTasks - 1);
            notifyHit(entry);
          });
        } else success(result);
      } catch (error) {
        failed("HANDLER_THROW", error);
      }
      notifyHit(entry);
    });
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

  timerOwner.rootListener = true;
  let released = false;
  entry.unsub = (reason) => {
    if (released) return;
    released = true;
    cancelTimerOwner(timerOwner, system, reason);
    releaseEngine(entry, () => {
      if (subscription && typeof subscription.unsubscribe === "function") subscription.unsubscribe();
      else resolved.event.unsubscribe?.(callback);
    }, {
      system,
      onFailure: (error, attempts) => health.cleanupFailure(
        error, system.currentTick ?? 0, { signal, attempts },
      ),
    });
  };
  if (!timerOwner.live() || context.cancellation?.cancelled || epoch !== currentHostEpoch() ||
    (lifecycleKey && (closedTemporaryRequests.has(lifecycleKey) ||
      closedTemporaryRequests.has(temporaryLifecycleKey(owner, temporaryRequestId as string))))) {
    entry.unsub();
    return { ok: false, reason: "REQUEST_CLOSED" };
  }
  try {
    commit?.();
  } catch (error) {
    entry.unsub();
    const reason = (error as { reason?: unknown } | null)?.reason;
    if (typeof reason === "string" && reason.startsWith("STORAGE_")) {
      return { ok: false, reason, error: errorSummary(error) };
    }
    return { ok: false, reason: "STORAGE_WRITE_FAILED", error: errorSummary(error) };
  }
  removeEntry(composite, "replaced");
  registry.set(composite, entry);
  timerOwner.activate();
  return { ok: true, key, owner, signal, active: true, runtime: timerOwner.summary() };
}

export function handleEvalUnsubscribe(payload: Record<string, unknown>): Record<string, unknown> {
  const key = typeof payload.key === "string" ? payload.key.trim() : "";
  const owner = typeof payload.owner === "string" ? payload.owner : "";
  const removed = removeEntry(registryKey(owner, key));
  const execution = removed?.timerOwner.health.identity.execution_id;
  return { ok: true, key, owner, removed: !!removed, ...(execution ? { stopped_execution_id: execution } : {}) };
}

// The world list is shared: never forward event identity or script-controlled error text.
export function deploymentStats(owner: string, key: string, version: number, signal: string) {
  const entry = registry.get(registryKey(owner, key));
  if (!entry || entry.version !== version || entry.signal !== signal || !isCurrentGeneration(entry.generation)) {
    return undefined;
  }
  return {
    runtime: entry.timerOwner.summary(true),
    hits: entry.hits,
    successes: entry.successes,
    failures: entry.failures,
    async_tasks: entry.asyncTasks,
    ...(entry.lastTriggerTick === undefined ? {} : { last_trigger_tick: entry.lastTriggerTick }),
    ...(entry.failureKind === undefined ? {} : { last_error: entry.failureKind }),
  };
}

export function handleEvalRegistry(player?: unknown) {
  const entries = [...registry.values()].filter(entry => player === undefined || entry.owner === `player:${player}`);
  return {
    ok: true,
    size: entries.length,
    entries: entries.map(registryRow),
  };
}

/**
 * Build the public entry explicitly. MCBEWS/2 rejects `undefined` values during
 * encoding, so optional fields are added only when the subscription actually
 * recorded them; measured zeros, `false` and contract-level `null` stay intact.
 */
function registryRow(entry: Subscription): Record<string, unknown> {
  const row: Record<string, unknown> = {
    runtime: entry.timerOwner.summary(),
    key: entry.key,
    signal: entry.signal,
    owner: entry.owner,
    owner_only: entry.ownerOnly,
    hits: entry.hits,
    filtered: entry.filtered,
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

onWorldReload(() => {
  for (const key of registry.keys()) removeEntry(key);
  closedTemporaryRequests.clear();
  playerLeaveRegistered = false;
});

/** @internal Reset registry bookkeeping between tests. */
export function resetSubscriptionsForTests(): void {
  for (const composite of [...registry.keys()]) removeEntry(composite);
  playerLeaveRegistered = false;
  closedTemporaryRequests.clear();
  resetWorkspaceDeploymentsForTests();
}
