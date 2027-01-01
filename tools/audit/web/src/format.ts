/**
 * 纯格式化函数，无依赖。组件之间共用——不要在组件里重复实现同一套。
 */
import type { StepKind, TrajectoryStep, TurnStatus } from "./types";

/** 毫秒 → `18ms` / `1.42s`。null / undefined → `—`（运行中；不要伪造耗时）。 */
export function fmtDuration(ms: number | null | undefined): string {
  if (ms == null || Number.isNaN(ms)) return "—";
  if (ms < 1) return "<1ms";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(2)}s`;
}

/** 秒 → `0.42s`。 */
export function fmtSeconds(sec: number | null | undefined): string {
  if (sec == null || Number.isNaN(sec)) return "—";
  return `${sec.toFixed(2)}s`;
}

/** token 数 → `96` / `3.2k`。 */
export function fmtTokens(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return "—";
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return String(n);
}

const pad2 = (n: number) => String(n).padStart(2, "0");
const pad3 = (n: number) => String(n).padStart(3, "0");

/** epoch 秒 → `09:42:13`（可选毫秒）。 */
export function fmtClock(epochSec: number | null | undefined, withMs = false): string {
  if (epochSec == null) return "—";
  const d = new Date(epochSec * 1000);
  const base = `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
  return withMs ? `${base}.${pad3(d.getMilliseconds())}` : base;
}

/** epoch 秒 → `刚刚` / `3 分钟前` / `2 小时前`。`nowSec` 可注入，便于测试与 harness 复现。 */
export function fmtAgo(epochSec: number | null | undefined, nowSec = Date.now() / 1000): string {
  if (epochSec == null) return "—";
  const min = Math.max(0, Math.round((nowSec - epochSec) / 60));
  if (min < 1) return "刚刚";
  if (min < 60) return `${min} 分钟前`;
  const hours = Math.round(min / 60);
  if (hours < 24) return `${hours} 小时前`;
  return `${Math.round(hours / 24)} 天前`;
}

/** 单行 JSON，用于账本行的参数 / 结果预览（CSS 负责省略号）。 */
export function compactJson(value: unknown): string {
  if (value === undefined) return "";
  try {
    const s = JSON.stringify(value);
    return s === undefined ? String(value) : s;
  } catch {
    return String(value);
  }
}

/** 2 空格缩进 JSON，用于 inspector。 */
export function prettyJson(value: unknown): string {
  if (value === undefined) return "";
  try {
    const s = JSON.stringify(value, null, 2);
    return s === undefined ? String(value) : s;
  } catch {
    return String(value);
  }
}

export const STEP_LABEL: Record<StepKind, string> = {
  user: "玩家",
  remind: "上下文注入",
  model: "模型",
  think: "思考",
  tool: "工具",
  sub: "子调用",
  answer: "回答",
  error: "错误",
  compact: "压缩",
  script: "脚本",
};

export function locatedInjection(step: TrajectoryStep) {
  const meta = step.injection;
  if (step.kind !== "remind" || !step.span_id || !meta) return;
  if ("instruction_index" in meta) {
    if (Number.isInteger(meta.instruction_index) && meta.instruction_index >= 0) return meta;
  } else if (Number.isInteger(meta.message) && meta.message >= 0 &&
             Number.isInteger(meta.part) && meta.part >= 0) return meta;
}

export const TURN_STATUS_LABEL: Record<TurnStatus, string> = {
  running: "RUNNING",
  ok: "OK",
  error: "ERROR",
  incomplete: "INCOMPLETE",
};

export function stepStatus(step: TrajectoryStep): string {
  if (step.status === "running") return "运行中";
  if (step.kind === "tool" && step.business_status === "unknown") return "无回执";
  return step.status === "error" ? "失败" : "成功";
}

export function missingModelResult(step: TrajectoryStep, view: "ledger" | "detail"): string {
  if (view === "ledger") return "未记录送达";
  if (step.model_source === "ambiguous") return "调用 ID 缺失或重复，无法关联";
  if (step.status === "running") return "运行中…";
  return step.result == null ? "无回执" : "已生成";
}

export function scriptDelivery(step: TrajectoryStep): string {
  switch (step.script?.status) {
    case "delivered": return "已送达模型";
    case "selected": return "已选中";
    default: return "未记录送达";
  }
}

/** 账本行内容用的单行文本（给搜索 / 无障碍 / harness 断言用，不用于渲染）。 */
export function stepSearchText(step: TrajectoryStep): string {
  const parts = [step.kind, STEP_LABEL[step.kind]];
  if (step.kind === "remind") {
    const injection = locatedInjection(step);
    if (injection) {
      parts.push(injection.label, injection.source ?? "", injection.nature ?? "", injection.scope ?? "", step.span_id ?? "");
    } else return [step.kind, "历史记录", "提醒未定位", step.text].join(" ").toLowerCase();
  }
  if (step.text) parts.push(step.text);
  if (step.model) parts.push(step.model);
  if (step.tool) parts.push(step.tool);
  if (step.tool_names?.length) parts.push(...step.tool_names);
  if (step.code) parts.push(step.code);
  if (step.message) parts.push(step.message);
  if (step.script) parts.push("脚本", scriptDelivery(step), compactJson(step.script));
  if (step.args !== undefined) parts.push(compactJson(step.args));
  if (step.result !== undefined) parts.push(compactJson(step.result));
  return parts.join(" ").toLowerCase();
}
