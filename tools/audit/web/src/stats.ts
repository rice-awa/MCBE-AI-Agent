/**
 * 会话 / 轮次统计。只读轨迹投影，不额外请求后端。
 *
 * 口径：
 *  - 工具调用 = `kind === "tool"` 的行数；`sub`（httpx 子调用）不算工具，避免重复计数。
 *  - token 用轮次上的 `input_tokens` / `output_tokens`（与请求行同源）；缓存和推理 token 只在
 *    model 行上出现，按行累加。
 *  - 费用只在至少一个 model 行报告了 `cost` 时才给出，否则为 null（界面显示 `—` 不如不显示）。
 */
import type { CacheUsage, TrajectoryTurn } from "./types";

function addCache(sum: CacheUsage, usage?: CacheUsage | null) {
  for (const key of ["cache_read_tokens", "cache_write_tokens"] as const) {
    if (usage?.[key] != null) sum[key] = (sum[key] ?? 0) + usage[key];
  }
}

// 同一步骤的终态替换运行中快照，不改变它在调用序列中的位置。
export function uniqueSteps(turn: TrajectoryTurn) {
  return [...new Map(turn.steps.map(step => [step.id ?? step, step])).values()];
}

// 一些旧库只有请求行：HTTP 读取成功也可能没有任何 chat 明细。
export function missingTrajectory(turn: TrajectoryTurn) {
  return !!turn.trajectoryMissing || (turn.status !== "running" &&
    (turn.input_tokens > 0 || turn.output_tokens > 0) && !turn.steps.some(step => step.kind === "model"));
}

export interface TurnStats {
  trajectoryMissing: boolean;
  cache: CacheUsage;
  stepCount: number;
  toolCalls: number;
  modelCalls: number;
  inputTokens: number;
  outputTokens: number;
  reasoningTokens: number | null;
  cost: number | null;
}

export interface SessionStats extends TurnStats {
  turnCount: number;
  okCount: number;
  errorCount: number;
  runningCount: number;
  /** 已结束轮次的耗时之和；运行中轮次不计。 */
  durationMs: number;
}

export function turnStats(turn: TrajectoryTurn): TurnStats {
  const cache: CacheUsage = { cache_read_tokens: null, cache_write_tokens: null };
  let toolCalls = 0;
  let modelCalls = 0;
  let reasoningTokens: number | null = null;
  let cost = 0;
  let hasCost = false;

  const steps = uniqueSteps(turn);
  for (const step of steps) {
    if (step.kind === "tool") {
      toolCalls += 1;
    } else if (step.kind === "model") {
      modelCalls += 1;
      addCache(cache, step.tokens);
      if (step.tokens?.reasoning != null) reasoningTokens = (reasoningTokens ?? 0) + step.tokens.reasoning;
      if (step.cost != null) {
        cost += step.cost;
        hasCost = true;
      }
    }
  }

  return {
    cache,
    stepCount: steps.length,
    trajectoryMissing: missingTrajectory(turn),
    toolCalls,
    modelCalls,
    inputTokens: turn.input_tokens,
    outputTokens: turn.output_tokens,
    reasoningTokens,
    cost: hasCost ? cost : null,
  };
}

export function sessionStats(turns: TrajectoryTurn[]): SessionStats {
  const stats: SessionStats = {
    cache: { cache_read_tokens: null, cache_write_tokens: null },
    turnCount: turns.length,
    trajectoryMissing: false,
    okCount: 0,
    errorCount: 0,
    runningCount: 0,
    stepCount: 0,
    toolCalls: 0,
    modelCalls: 0,
    inputTokens: 0,
    outputTokens: 0,
    reasoningTokens: null,
    cost: null,
    durationMs: 0,
  };

  for (const turn of turns) {
    const one = turnStats(turn);
    addCache(stats.cache, one.cache);
    stats.trajectoryMissing ||= one.trajectoryMissing;
    stats.stepCount += one.stepCount;
    stats.toolCalls += one.toolCalls;
    stats.modelCalls += one.modelCalls;
    stats.inputTokens += one.inputTokens;
    stats.outputTokens += one.outputTokens;
    if (one.reasoningTokens != null) stats.reasoningTokens = (stats.reasoningTokens ?? 0) + one.reasoningTokens;
    stats.durationMs += turn.duration_ms ?? 0;
    if (one.cost != null) stats.cost = (stats.cost ?? 0) + one.cost;
    if (turn.status === "ok") stats.okCount += 1;
    else if (turn.status === "error") stats.errorCount += 1;
    else if (turn.status === "running") stats.runningCount += 1;
  }

  return stats;
}
