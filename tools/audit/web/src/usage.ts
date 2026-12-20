import type { TokenPair, UsageResponse } from "./api";

export type Bucket = "hour" | "day";
export type Point = TokenPair & { label: string; detail: string };
export const total = (row: TokenPair) => row.input_tokens + row.output_tokens;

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
    const label = hourly ? (date.getUTCHours() === 0 ? day + " 0时" : hour) : day;
    const detail = date.getUTCFullYear() + "/" + day + (hourly ? " " + hour : "");
    return { ...(rows.get(time) ?? { input_tokens: 0, output_tokens: 0 }), label, detail };
  });
}
