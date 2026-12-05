import type { RequestStatus, SpanRecord } from "./api";

export const STATUS_LABEL: Record<string, string> = {
  ok: "成功",
  error: "失败",
  running: "运行中",
  incomplete: "未完成",
};

export const OP_LABEL: Record<string, string> = {
  invoke_agent: "agent",
  chat: "chat",
  execute_tool: "tool",
};

export type StatusTone = "ok" | "error" | "running" | "incomplete" | "default";

export function statusLabel(status: RequestStatus | null | undefined): string {
  if (!status) return "未知";
  return STATUS_LABEL[status] ?? status;
}

export function statusTone(status: RequestStatus | null | undefined): StatusTone {
  if (status === "ok" || status === "error" || status === "running" || status === "incomplete") {
    return status;
  }
  return "default";
}

// Ant Design Tag/Badge colour names.
export function statusColor(status: RequestStatus | null | undefined): string {
  switch (status) {
    case "ok":
      return "success";
    case "error":
      return "error";
    case "running":
      return "processing";
    case "incomplete":
      return "warning";
    default:
      return "default";
  }
}

export function statusBadge(status: RequestStatus | null | undefined): "success" | "error" | "processing" | "warning" | "default" {
  switch (status) {
    case "ok":
      return "success";
    case "error":
      return "error";
    case "running":
      return "processing";
    case "incomplete":
      return "warning";
    default:
      return "default";
  }
}

export function timelineColor(status: RequestStatus | null | undefined): "green" | "red" | "blue" | "gray" {
  switch (status) {
    case "ok":
      return "green";
    case "error":
      return "red";
    case "running":
      return "blue";
    default:
      return "gray";
  }
}

const timeFormatter = new Intl.DateTimeFormat("zh-CN", {
  hour12: false,
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});

const dateTimeFormatter = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

export function fmtDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "—";
  const value = Number(ms);
  if (!Number.isFinite(value)) return "—";
  if (value < 1) return `${Math.round(value * 1000)} µs`;
  if (value < 1000) return `${value < 10 ? value.toFixed(2) : value.toFixed(1)} ms`;
  return `${(value / 1000).toFixed(2)} s`;
}

export function fmtNumber(value: number | null | undefined): string {
  const number = Number(value ?? 0);
  if (!Number.isFinite(number)) return "0";
  if (number >= 1_000_000) return `${(number / 1_000_000).toFixed(2)}M`;
  if (number >= 1_000) return `${(number / 1_000).toFixed(1)}k`;
  return String(number);
}

export function fmtTime(seconds: number | null | undefined): string {
  if (!seconds) return "—";
  return timeFormatter.format(new Date(Number(seconds) * 1000));
}

export function fmtDateTime(seconds: number | null | undefined): string {
  if (!seconds) return "—";
  return dateTimeFormatter.format(new Date(Number(seconds) * 1000));
}

export function fmtRelative(seconds: number | null | undefined): string {
  if (!seconds) return "";
  const diff = Date.now() / 1000 - Number(seconds);
  if (diff < 45) return "刚刚";
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
  return `${Math.floor(diff / 86400)} 天前`;
}

export function prettyJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function prettyValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string") return value;
  return prettyJson(value);
}

export type WaterfallClass = "invoke" | "chat" | "tool" | "other" | "error";

export function waterfallClass(span: SpanRecord): WaterfallClass {
  if (span.status === "ERROR") return "error";
  if (span.operation === "invoke_agent") return "invoke";
  if (span.operation === "chat") return "chat";
  if (span.operation === "execute_tool") return "tool";
  return "other";
}
