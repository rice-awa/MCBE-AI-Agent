import type { TokenPair, UsageResponse } from "./api";
import { uniqueSteps } from "./stats.ts";
import type { TrajectoryStep, TrajectoryTurn } from "./types";

export type Bucket = "hour" | "day";
export type Point = TokenPair & { label: string; detail: string; cost?: number | null };
export interface CallPoint extends Omit<Point, "input_tokens" | "output_tokens"> {
  input_tokens: number | null;
  output_tokens: number | null;
  requestId: string;
  turnIndex: number;
  step: TrajectoryStep;
  compressed: boolean;
}
export type TrendPoint = Point | CallPoint;
export const dollars = (cost?: number | null) => cost == null ? "未报告" : "$" + Number(cost.toPrecision(12));
export const total = (row: TokenPair) => row.input_tokens + row.output_tokens;

export const exact = (n: number) => n.toLocaleString("zh-CN");
export const metric = (n?: number | null) => n == null ? "未记录" : exact(n);
export const fmtRate = (rate: number | null) => rate == null ? "—" : +rate.toFixed(2) + "%";

// 累计视图按零计缺省缓存；单次调用只展示实际报告值。
export function cacheStats(row: TokenPair | CallPoint) {
  const fallback = "step" in row ? null : 0;
  const read = row.cache_read_tokens ?? fallback;
  const write = row.cache_write_tokens ?? fallback;
  const input = row.input_tokens;
  // 运行中可能先收到模型回执，之后才更新请求总量。
  const valid = input != null && read != null && read <= input;
  return { read, write, miss: valid ? input - read : null, rate: valid && input > 0 ? read / input * 100 : null };
}

export function breakdown(row: TokenPair | CallPoint) {
  if ("step" in row) {
    return `输入 ${metric(row.input_tokens)} · 输出 ${metric(row.output_tokens)} · 缓存读取 ${metric(row.cache_read_tokens)}` +
      ` · 未命中输入 ${metric(cacheStats(row).miss)} · 费用 ${dollars(row.cost)}`;
  }
  const { read, write, rate } = cacheStats(row);
  return `输入 ${exact(row.input_tokens)} · 输出 ${exact(row.output_tokens)} · 合计 ${exact(total(row))}` +
    ` · 缓存读取 ${metric(read)} · 缓存写入 ${metric(write)} · 命中率 ${fmtRate(rate)}`;
}

/** 单次上下文只看该次模型报告的输入，不用整轮总量推算。 */
export function callPoints(turns: TrajectoryTurn[]) {
  const points: CallPoint[] = [];
  let compressed = false;
  turns.forEach((turn, turnIndex) => {
    let call = 0;
    for (const step of uniqueSteps(turn)) {
      if (step.kind === "compact" && step.status === "ok") compressed = true;
      if (step.kind !== "model") continue;
      call++;
      const { tokens } = step;
      points.push({
        requestId: turn.request_id, step, turnIndex, compressed,
        input_tokens: step.input_reported === false ? null : tokens?.in ?? null,
        output_tokens: tokens?.out ?? null,
        cache_read_tokens: tokens?.cache_read_tokens,
        cache_write_tokens: tokens?.cache_write_tokens,
        cost: step.cost ?? null,
        label: `#${turnIndex + 1}.${call}`,
        detail: `第 ${turnIndex + 1} 轮 · 第 ${call} 次${step.auxiliary ? "辅助" : ""}调用`,
      });
      if (!step.auxiliary) compressed = false;
    }
  });
  return points;
}

// 与 /api/usage 使用同一固定 UTC 偏移，起点为首日的本地零点。
export function windowFor(days: number, bucket: Bucket, now = new Date()) {
  const offset_minutes = -now.getTimezoneOffset();
  const midnight = Math.floor((now.getTime() / 1000 + offset_minutes * 60) / 86400) * 86400 - offset_minutes * 60;
  return {
    bucket, offset_minutes,
    start: days ? midnight - (days - 1) * 86400 : undefined,
    end: days ? midnight + 86400 : undefined,
  };
}

export function timeline(series: UsageResponse["series"], range: ReturnType<typeof windowFor>): Point[] {
  const hourly = range.bucket === "hour";
  const rows = new Map(series.map(row => [row.time, row]));
  const step = hourly ? 3600 : 86400;
  // 有界范围保留空白时段；全部历史只画有记录的桶，避免跨度过大。
  const times = range.start != null && range.end != null
    ? Array.from({ length: (range.end - range.start) / step }, (_, i) => range.start! + i * step)
    : series.map(row => row.time);
  return times.map(time => {
    const date = new Date((time + range.offset_minutes * 60) * 1000);
    const day = (date.getUTCMonth() + 1) + "/" + date.getUTCDate();
    const hour = String(date.getUTCHours()).padStart(2, "0") + ":00";
    const label = !hourly ? day : times.length > 24 || range.start == null ? `${day} ${hour}` : hour;
    const detail = date.getUTCFullYear() + "/" + day + (hourly ? " " + hour : "");
    return { ...(rows.get(time) ?? { input_tokens: 0, output_tokens: 0 }), label, detail };
  });
}
