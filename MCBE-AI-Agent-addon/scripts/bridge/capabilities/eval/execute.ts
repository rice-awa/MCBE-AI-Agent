import type { CapabilityContext } from "../../sdk";
import { utf8ByteLength } from "../../sdk";

import { Health } from "./health";
import { ownedModule } from "./native";
import { checkCode } from "./guards";
import { assertWorldReady, currentGeneration, currentHostEpoch, invalidateHost, onWorldReload } from "./lifecycle";
import { isEvalAvailable } from "./probe";
import { clearHostSubscriptions, clearTemporarySubscriptions } from "./subscriptions";
import {
  MAX_CODE_BYTES,
  buildContext,
  compileRunner,
  createLogCollector,
  describeFailure,
  describeValue,
  finalizeResult,
  headerLines,
  type Mode,
} from "./runtime";
import {
  UNAVAILABLE_SYSTEM,
  cancelTimerOwner,
  clearHostTimers,
  createTimerOwner,
  clearTemporaryTimers,
  publishTimers,
  turnClosed,
  waitForCancellation,
  type SystemLike,
  type TimerOwner,
} from "./timers";

type PlayerLike = {
  name?: string;
  dimension?: unknown;
  sendMessage?: (message: string) => void;
};

type WorldLike = {
  getAllPlayers?: () => PlayerLike[];
  getDimension?: (id: string) => unknown;
};

type Execution = {
  timerOwner: TimerOwner;
  owner: string;
  turnId: string;
  deploymentId: string;
  system: SystemLike | null;
};

export const activeExecutions = new Map<string, Execution>();
onWorldReload(() => {
  for (const execution of activeExecutions.values()) cancelTimerOwner(execution.timerOwner);
});
const riskNotified = new Set<string>();
let running = false;
let idSeed = 0;

function moduleOf(value: unknown): Record<string, unknown> {
  return value as Record<string, unknown>;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function systemOf(mc: Record<string, unknown>): SystemLike | null {
  const system = mc.system as Partial<SystemLike> | undefined;
  if (!system || typeof system.runTimeout !== "function" || typeof system.clearRun !== "function") return null;
  return system as SystemLike;
}

function currentTick(mc: Record<string, unknown>): number | null {
  const system = mc.system as { currentTick?: unknown } | undefined;
  const value = system?.currentTick;
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function elapsedTicks(mc: Record<string, unknown>, start: number | null): number {
  if (start === null) return 0;
  const end = currentTick(mc);
  return end === null ? 0 : Math.max(0, end - start);
}

function resolvePlayer(mc: Record<string, unknown>, name: string | undefined): PlayerLike | undefined {
  if (!name) return undefined;
  try {
    const world = mc.world as WorldLike | undefined;
    return world?.getAllPlayers?.().find((player) => player?.name === name);
  } catch {
    return undefined;
  }
}

function resolveDimension(mc: Record<string, unknown>, player: PlayerLike | undefined): unknown {
  if (player?.dimension !== undefined) return player.dimension;
  try {
    return (mc.world as WorldLike | undefined)?.getDimension?.("overworld");
  } catch {
    return undefined;
  }
}

function notifyRisk(player: PlayerLike | undefined): void {
  if (!player || typeof player.name !== "string" || riskNotified.has(player.name)) return;
  riskNotified.add(player.name);
  try {
    player.sendMessage?.("§7AI 正在执行动态脚本，可能修改世界。仅管理员可用。");
  } catch {
    // A disappearing player must not fail the execution.
  }
}

function resolveRequestId(payload: Record<string, unknown>): string {
  for (const key of ["request_id", "id"]) {
    const value = payload[key];
    if (typeof value === "string" && value.trim()) return value.trim();
  }
  idSeed += 1;
  return `eval-${idSeed}`;
}

function unavailable(): Record<string, unknown> {
  return {
    ok: false,
    reason: "EVAL_UNAVAILABLE",
    error: { code: "EVAL_UNAVAILABLE", message: "script_eval is not enabled" },
  };
}

function worldNotReady(): Record<string, unknown> {
  return { ok: false, reason: "WORLD_NOT_READY", error: { code: "WORLD_NOT_READY", message: "world is not ready" } };
}

export async function handleEvalExecute(
  payload: Record<string, unknown>,
  context: CapabilityContext
): Promise<Record<string, unknown>> {
  const received = Date.now();
  let started: number | undefined;
  const result = await execute(payload, context, () => (started = Date.now()));
  const finished = Date.now();
  return finalizeResult({
    ...result,
    queue_ms: Math.max(0, (started ?? finished) - received),
    execution_ms: started === undefined ? 0 : Math.max(0, finished - started),
  });
}

async function execute(
  payload: Record<string, unknown>,
  context: CapabilityContext,
  begin: () => number
): Promise<Record<string, unknown>> {
  if (!isEvalAvailable()) return unavailable();
  const epoch = currentHostEpoch();
  if (!(await assertWorldReady())) return worldNotReady();
  if (epoch !== currentHostEpoch()) return { ok: false, reason: "REQUEST_CLOSED" };

  const code = typeof payload.code === "string" ? payload.code : "";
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

  if (running) {
    return { ok: false, reason: "BUSY", error: { code: "BUSY", message: "another execution is active" } };
  }

  const mode: Mode = payload.mode === "expr" ? "expr" : "function";
  const grants = Array.isArray(payload.grants)
    ? payload.grants.filter((grant): grant is string => typeof grant === "string")
    : [];
  const playerName = typeof payload.player === "string" ? payload.player : undefined;
  const deploymentId = typeof payload.deployment_id === "string" ? payload.deployment_id.trim() : "";
  if (payload.deployment_id !== undefined && (!playerName || !deploymentId || deploymentId.length > 128)) {
    return { ok: false, reason: "INVALID_PARAMS" };
  }
  const requestId = resolveRequestId(payload);
  const turnId = typeof payload.turn_id === "string" && payload.turn_id ? payload.turn_id : requestId;
  const owner = "player:" + (playerName ?? "");
  if (!deploymentId && turnClosed(owner, turnId)) return { ok: false, reason: "REQUEST_CLOSED" };
  const generation = currentGeneration();
  const health = new Health(playerName ?? "", {
    target: deploymentId ? "schedule" : "temporary", execution_id: typeof payload.execution_id === "string" ? payload.execution_id : requestId,
    turn_id: turnId, ...(deploymentId ? { deployment_id: deploymentId } : {}),
  }, headerLines(mode));
  const timerOwner = createTimerOwner(generation, health);
  timerOwner.scheduler.ready = !deploymentId;
  let committed = false;
  let watchdog: number | undefined;
  let expired = false;
  const execution: Execution = { timerOwner, system: null, owner, turnId, deploymentId };

  running = true;
  activeExecutions.set(requestId, execution);

  const unregisterCancellation = context.cancellation?.onCancel(() => {
    cancelTimerOwner(timerOwner, execution.system ?? undefined);
  });

  try {
    if (timerOwner.cancelled) {
      return {
        ok: false,
        reason: "CANCELLED",
        error: { code: "CANCELLED", message: "cancelled" },
        phase: "running",
        side_effects: "possible",
        frames: [],
        ticks: 0,
      };
    }

    let mc: Record<string, unknown>;
    try {
      mc = moduleOf(await import("@minecraft/server" /* webpackIgnore: true */));
    } catch {
      return unavailable();
    }
    // server-ui 只取导出对象做解构注入；模块缺失不应让整次执行失败。
    // server 的导出优先，避免同名标识符互相覆盖。只接受合法标识符，且跳过
    // 下划线开头的内部/测试导出。
    try {
      const ui = moduleOf(await import("@minecraft/server-ui" /* webpackIgnore: true */));
      const merged: Record<string, unknown> = {};
      for (const [name, value] of Object.entries(ui)) {
        if (!/^[A-Za-z$][A-Za-z0-9_$]*$/.test(name)) continue;
        merged[name] = value;
      }
      mc = { ...merged, ...mc };
    } catch {
      // 目标引擎没有 server-ui 时保持原样。
    }

    const system = systemOf(mc) ?? UNAVAILABLE_SYSTEM;
    execution.system = system;
    health.system = system;
    timerOwner.system = system;
    if (timerOwner.cancelled) return { ok: false, reason: "CANCELLED" };
    const started = begin();
    const timeout = typeof payload.timeout_ms === "number" && payload.timeout_ms > 0
      ? Math.min(3000, payload.timeout_ms) : 3000;
    const monitor = () => {
      const remaining = timeout - (Date.now() - started);
      if (remaining > 0) {
        watchdog = system.runTimeout(monitor, Math.max(1, Math.ceil(remaining / 50)));
        return;
      }
      expired = true;
      cancelTimerOwner(timerOwner);
    };
    if (system !== UNAVAILABLE_SYSTEM) monitor();

    const player = resolvePlayer(mc, playerName);
    const dimension = resolveDimension(mc, player);
    if (payload.notify_risk === true) notifyRisk(player);

    mc = ownedModule(mc, system, timerOwner);
    const logs = createLogCollector();
    const ctx = buildContext({
      requestId,
      grants,
      client: context.client,
      playerName,
      timerOwner,
      system,
      logs,
      generation,
    });
    const startTick = currentTick(mc);

    let runner;
    try {
      runner = compileRunner(mc, code, mode);
    } catch (error) {
      const details = describeFailure(error, false, mode);
      const result: Record<string, unknown> = {
        ok: false,
        error: { code: "SYNTAX_ERROR", message: details.message },
        reason: "SYNTAX_ERROR",
        frames: details.frames,
        ticks: 0,
      };
      if (details.stack_preview) result.stack_preview = details.stack_preview;
      return result;
    }

    try {
      const runPromise = runner(ctx, mc, { player, dimension });
      const value = await Promise.race([
        runPromise,
        waitForCancellation(timerOwner).then(() => {
          throw new Error("cancelled");
        }),
      ]);
      const ticks = elapsedTicks(mc, startTick);
      if (Date.now() - started >= timeout || expired) throw new Error("execution timeout");
      if (timerOwner.cancelled) {
        return {
          ok: false,
          reason: "CANCELLED",
          error: { code: "CANCELLED", message: "cancelled" },
          phase: "running",
          side_effects: "possible",
          frames: [],
          ticks,
        };
      }

      const preview = describeValue(value);
      const businessFailure = isRecord(value) && value.ok === false;
      const schedules = businessFailure ? [] : publishTimers(playerName ?? "", deploymentId, requestId, turnId, timerOwner);
      committed = !businessFailure && timerOwner.size > 0;
      const result: Record<string, unknown> = {
        ...(businessFailure ? { business_ok: false } : {}),
        ...(committed ? { runtime: timerOwner.summary() } : {}),
        ...(schedules.length ? { schedules } : {}),
        ok: true,
        phase: "completed",
        side_effects: "possible",
        value_preview: preview.text,
        value_type: preview.type,
        ticks,
        logs: logs.snapshot(),
        frames: [],
      };
      if (preview.truncated) result.truncated = true;
      return result;
    } catch (error) {
      const ticks = elapsedTicks(mc, startTick);
      const details = describeFailure(error, timerOwner.cancelled, mode);
      if (expired || Date.now() - started >= timeout) {
        details.reason = "EXECUTION_TIMEOUT";
        details.message = "execution timeout";
      }
      const result: Record<string, unknown> = {
        ok: false,
        error: { code: details.reason, message: details.message },
        reason: details.reason,
        phase: "running",
        side_effects: "possible",
        frames: details.frames,
        ticks,
      };
      if (details.stack_preview) result.stack_preview = details.stack_preview;
      return result;
    }
  } finally {
    if (!expired && watchdog !== undefined) execution.system?.clearRun(watchdog);
    if (!committed) cancelTimerOwner(timerOwner);
    unregisterCancellation?.();
    if (playerName) clearTemporarySubscriptions(`player:${playerName}`, requestId);
    running = false;
    activeExecutions.delete(requestId);
  }
}

/**
 * Cancellation is cooperative: this flips the flag and clears pending timers;
 * user code exits at the next `ctx.repeat` / `ctx.after` checkpoint.  The Host
 * sends its own `request_id` alongside the SDK wire id, so a stale wire id can
 * never cancel a later execution.
 */
export function handleEvalCancel(payload: Record<string, unknown>): Record<string, unknown> {
  const id = typeof payload.id === "string" ? payload.id.trim() : "";
  const correlation = typeof payload.request_id === "string" ? payload.request_id.trim() : "";
  const target =
    (id ? activeExecutions.get(id) : undefined) ?? (correlation ? activeExecutions.get(correlation) : undefined);
  if (!target) return { ok: true, cancelled: clearTemporaryTimers(correlation || id) > 0 };

  cancelTimerOwner(target.timerOwner, target.system ?? undefined);
  return { ok: true, cancelled: true };
}

export function cleanupTurn(owner: string, turnId: string): number {
  for (const execution of activeExecutions.values()) {
    if (!execution.deploymentId && execution.owner === owner && execution.turnId === turnId) {
      cancelTimerOwner(execution.timerOwner);
    }
  }
  return clearTemporaryTimers(turnId, owner);
}

/** host.events has one active generation; formal deployments belong to the world. */
export function closeHostWork(): void {
  invalidateHost();
  for (const execution of activeExecutions.values()) {
    cancelTimerOwner(execution.timerOwner);
  }
  clearHostTimers();
  clearHostSubscriptions();
}

/** @internal Clear per-connection risk notices when a fresh endpoint binds. */
export function resetRiskNotices(): void {
  riskNotified.clear();
}

/** @internal Reset execution bookkeeping between tests. */
export function resetExecuteStateForTests(): void {
  activeExecutions.clear();
  riskNotified.clear();
  running = false;
  idSeed = 0;
}
