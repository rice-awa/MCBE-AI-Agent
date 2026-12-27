import type { TokenPair, UsageResponse } from "./api";

export type Bucket = "hour" | "day";
export type Point = TokenPair & { label: string; detail: string };
export const total = (row: TokenPair) => row.input_tokens + row.output_tokens;

export const exact = (n: number) => n.toLocaleString("zh-CN");
export const fmtRate = (rate: number | null) => rate == null ? "—" : +rate.toFixed(1) + "%";

// 审计接口保留未报告的 null；用量视图按零计，缓存已包含在输入中。
export function cacheStats(row: TokenPair) {
  const read = row.cache_read_tokens ?? 0;
  const write = row.cache_write_tokens ?? 0;
  const input = row.input_tokens;
  // 运行中可能先收到模型回执，之后才更新请求总量。
  const valid = input > 0 && read <= input;
  return { read, write, miss: valid ? input - read : null, rate: valid ? read / input * 100 : null };
}

export function breakdown(row: TokenPair) {
  const { read, write, rate } = cacheStats(row);
  return `输入 ${exact(row.input_tokens)} · 输出 ${exact(row.output_tokens)} · 合计 ${exact(total(row))}` +
    ` · 缓存读取 ${exact(read)} · 缓存写入 ${exact(write)} · 命中率 ${fmtRate(rate)}`;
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
