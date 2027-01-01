import type { CapabilityContext } from "../../sdk";
import { utf8ByteLength } from "../../sdk";

import { getClient } from "../../hostClient";
import { currentHostEpoch, isCurrentGeneration } from "./lifecycle";
import { mapStack } from "./stack";
import type { SystemLike, TimerOwner } from "./timers";

// 与 Host 的 MAX_DYNAMIC_JS_CODE_BYTES 一致；实际额度由 Host 配置。
export const MAX_CODE_BYTES = 48 * 1024;
export const MAX_VALUE_PREVIEW_BYTES = 2048;
export const MAX_RESULT_BYTES = 4096;
export const MAX_LOGS = 20;
export const MAX_LOG_CHARS = 200;
export const MAX_FRAMES = 8;
export const MAX_STACK_BYTES = 1024;
export const MAX_REPEAT = 256;

export type Mode = "function" | "expr";

export type EvalEnv = { player: unknown; dimension: unknown };

export type EvalContext = ReturnType<TimerOwner["scheduler"]["context"]> & {
  request_id: string;
  ownerName?: string;
  log: (...args: unknown[]) => void;
  repeat: (count: number, fn: (index: number) => unknown) => void;
  grant: (name: string) => boolean;
  cmd?: (command: string) => Promise<Record<string, unknown>>;
};

export type Runner = (ctx: EvalContext, mc: Record<string, unknown>, env: EvalEnv) => unknown;

export type LogCollector = { push: (...args: unknown[]) => void; snapshot: () => string[] };

export type FailureDetails = { reason: string; message: string; frames: string[]; stack_preview: string };

const INVALID_BINDING_NAMES = new Set(["default", "ctx", "player", "dimension"]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function truncateUtf8(
  text: string,
  maxBytes: number,
  measure = utf8ByteLength
): { text: string; truncated: boolean } {
  let bytes = 0;
  let output = "";
  for (const symbol of text) {
    const size = measure(symbol);
    if (bytes + size > maxBytes) return { text: output, truncated: true };
    output += symbol;
    bytes += size;
  }
  return { text, truncated: false };
}

function valueType(value: unknown): string {
  if (value === null) return "null";
  if (Array.isArray(value)) return "array";
  return typeof value;
}

/**
 * Serialize a user return value without trusting it: functions, undefined and
 * circular graphs each get a stable placeholder instead of throwing.
 */
export function describeValue(value: unknown): { text: string; type: string; truncated: boolean } {
  const type = valueType(value);
  let text: string;
  if (typeof value === "undefined") {
    text = "undefined";
  } else if (typeof value === "function") {
    text = "[function]";
  } else {
    try {
      const encoded = JSON.stringify(value);
      text = encoded === undefined ? String(value) : encoded;
    } catch {
      text = "[unserializable]";
    }
  }
  const bounded = truncateUtf8(text, MAX_VALUE_PREVIEW_BYTES);
  return { text: bounded.text, type, truncated: bounded.truncated };
}

function formatLogArg(value: unknown): string {
  if (typeof value === "string") return value;
  try {
    const encoded = JSON.stringify(value);
    return encoded === undefined ? String(value) : encoded;
  } catch {
    return "[unserializable]";
  }
}

export function createLogCollector(): LogCollector {
  const entries: string[] = [];
  return {
    push: (...args: unknown[]) => {
      const text = args.map(formatLogArg).join(" ");
      entries.push(Array.from(text).slice(0, MAX_LOG_CHARS).join(""));
      if (entries.length > MAX_LOGS) entries.shift();
    },
    snapshot: () => entries.slice(),
  };
}

export type ContextOptions = {
  requestId: string;
  ownerName?: string;
  grants: readonly string[];
  client: CapabilityContext["client"];
  playerName?: string;
  timerOwner: TimerOwner;
  system: SystemLike;
  logs: LogCollector;
  generation: number;
};

export function buildContext(options: ContextOptions): EvalContext {
  const { timerOwner, logs, grants } = options;
  const epoch = currentHostEpoch();
  const ctx: EvalContext = {
    request_id: options.requestId,
    ownerName: options.ownerName,
    log: logs.push,
    repeat: (count: number, fn: (index: number) => unknown) => {
      const bounded = Math.min(MAX_REPEAT, Math.max(0, Math.floor(Number(count) || 0)));
      for (let index = 0; index < bounded; index += 1) {
        if (timerOwner.cancelled || !isCurrentGeneration(options.generation)) throw new Error("cancelled");
        fn(index);
      }
    },
    ...timerOwner.scheduler.context(options.system),
    grant: (name: string) => grants.includes(name),
  };

  if (grants.includes("command")) {
    ctx.cmd = async (command: string) => {
      if (timerOwner.cancelled || !isCurrentGeneration(options.generation)) {
        return { ok: false, reason: "CANCELLED" };
      }
      const trimmed = typeof command === "string" ? command.trim() : "";
      if (!trimmed) return { ok: false, reason: "INVALID_PARAMS" };
      const client = epoch === currentHostEpoch() ? options.client : getClient();
      if (!client) return { ok: false, reason: "BRIDGE_NOT_READY" };

      const params: Record<string, unknown> = { command: trimmed, request_id: options.requestId };
      if (options.playerName !== undefined) params.player = options.playerName;
      try {
        const response = await client.request("host.command.request", params);
        const result = (response as { result?: unknown }).result;
        return isRecord(result) ? result : { ok: false, reason: "COMMAND_FAILED" };
      } catch (error) {
        const reason = isRecord(error) && typeof error.code === "string" ? error.code : "COMMAND_FAILED";
        return { ok: false, reason };
      }
    };
  }

  return ctx;
}

/** Wrapper header lines inserted before user code, used to restore stack lines. */
export function headerLines(mode: Mode): number {
  return mode === "expr" ? 2 : 3;
}

export function compileRunner(mc: Record<string, unknown>, code: string, mode: Mode): Runner {
  const keys = Object.keys(mc)
    .filter((key) => /^[A-Za-z_$][A-Za-z0-9_$]*$/.test(key) && !INVALID_BINDING_NAMES.has(key))
    .join(",");
  const bindings = `const {${keys}} = __mc; const ctx = __ctx; const player = __env.player; const dimension = __env.dimension;`;

  if (mode === "expr") {
    const expression = code.trimEnd().replace(/;+\s*$/, "");
    return new Function(
      "__ctx",
      "__mc",
      "__env",
      `"use strict";\n${bindings} return (\n${expression}\n);`
    ) as Runner;
  }

  return new Function(
    "__ctx",
    "__mc",
    "__env",
    `"use strict";\n${bindings}\nreturn (async () => {\n${code}\n})();`
  ) as Runner;
}

export function describeFailure(error: unknown, cancelled: boolean, mode: Mode): FailureDetails {
  if (cancelled) return { reason: "CANCELLED", message: "cancelled", frames: [], stack_preview: "" };

  const message = error instanceof Error ? error.message : String(error);
  const stack = error instanceof Error ? error.stack : undefined;
  const frames = mapStack(stack, headerLines(mode), MAX_FRAMES);
  const stack_preview = truncateUtf8(frames.join("\n"), MAX_STACK_BYTES).text;

  if (/interrupted/i.test(message)) return { reason: "WATCHDOG_INTERRUPTED", message, frames, stack_preview };
  if (/out of memory/i.test(message)) return { reason: "OOM", message, frames, stack_preview };
  if (/^cancelled$/i.test(message)) return { reason: "CANCELLED", message, frames, stack_preview };
  return { reason: "RUNTIME_ERROR", message, frames, stack_preview };
}

/** Keep the whole capability result under the wire budget, dropping optional detail first. */
export function finalizeResult(result: Record<string, unknown>): Record<string, unknown> {
  if (utf8ByteLength(JSON.stringify(result)) <= MAX_RESULT_BYTES) return result;

  const minimal: Record<string, unknown> = {
    ok: result.ok === true,
    truncated: true,
    ...(Array.isArray(result.schedules) ? { scheduled_count: result.schedules.length } : {}),
    ticks: typeof result.ticks === "number" ? result.ticks : 0,
  };
  // The SDK validates own properties before JSON.stringify can omit undefined.
  for (const key of ["queue_ms", "execution_ms", "business_ok", "phase", "side_effects", "reason", "value_type", "runtime"]) {
    if (result[key] !== undefined) minimal[key] = result[key];
  }

  // Count the JSON escapes inside the already budgeted pair of quotes.
  const fit = (text: string) => {
    const remaining = MAX_RESULT_BYTES - utf8ByteLength(JSON.stringify(minimal));
    return truncateUtf8(text, remaining, (symbol) => utf8ByteLength(JSON.stringify(symbol)) - 2).text;
  };
  const error = result.error;
  if (isRecord(error) && typeof error.code === "string" && typeof error.message === "string") {
    const detail = { code: error.code, message: "" };
    minimal.error = detail;
    detail.message = fit(error.message);
  } else if (typeof result.value_preview === "string") {
    minimal.value_preview = "";
    minimal.value_preview = fit(result.value_preview);
  }
  return minimal;
}
