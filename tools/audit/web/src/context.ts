import { missingTrajectory, uniqueSteps } from "./stats.ts";
import { callPoints, type CallPoint } from "./usage.ts";
import type { Change, ContextPart } from "./api";
import type { AuditEventFrame, Injection, InstructionMeta, TrajectoryStep, TrajectoryTurn } from "./types";

export interface ContextTarget {
  request?: string;
  span?: string;
  injection?: TrajectoryStep["injection"];
  call?: string;
}

/** 不把工具自身的 span 当成 chat，不按时间猜测模型。 */
export function stepTarget(turn: TrajectoryTurn, step: TrajectoryStep, span?: string): ContextTarget {
  const request = turn.request_id;
  if (step.kind === "remind" && step.span_id && step.injection) {
    return { request, span: step.span_id, injection: step.injection };
  }
  if (step.kind === "tool" && step.model_source === "chat") {
    return { request, span: span ?? step.model_spans?.[0], call: step.call_id ?? undefined };
  }
  if (step.kind === "model" || step.kind === "think") return { request, span: step.span_id ?? undefined };
  if (step.kind === "answer" && step.parent_span_id) return { request, span: step.parent_span_id };
  return { request };
}

export function selectModel(turns: TrajectoryTurn[], target: ContextTarget) {
  const turn = target.request ? turns.find(t => t.request_id === target.request) : turns.at(-1);
  const models = turn ? uniqueSteps(turn).filter(s => s.kind === "model" && s.span_id) : [];
  const main = models.filter(s => !s.auxiliary);
  const matches = models.filter(s => s.span_id === target.span);
  const model = target.span ? (matches.length === 1 ? matches[0] : undefined) : main.at(-1) ?? models.at(-1);
  const index = model ? main.indexOf(model) : -1;
  return { turn, models, main, model, previous: index > 0 ? main[index - 1].span_id : undefined };
}

function sameModel(a: CallPoint, b: CallPoint) {
  return a.step.provider === b.step.provider && a.step.model === b.step.model;
}

/** 最新回执只由会话决定，独立于详情选择。缺轨迹的轮次在曲线上留一个断点。 */
export function mainContext(turns: TrajectoryTurn[], calls = callPoints(turns)) {
  const trend: { call?: CallPoint; switched?: boolean }[] = [];
  let previous: CallPoint | undefined;
  let latest: CallPoint | undefined;
  let pending = false;
  let index = 0;
  turns.forEach((turn, turnIndex) => {
    if (missingTrajectory(turn)) {
      trend.push({});
      previous = latest = undefined;
      pending = false;
      // 刷新失败时账本保留上次的步骤，但不能把旧快照当作本次回执。
      while (calls[index]?.turnIndex === turnIndex) index++;
      return;
    }
    if (turn.status === "running") pending = true;
    while (calls[index]?.turnIndex === turnIndex) {
      const call = calls[index++];
      if (call.step.auxiliary) continue;
      trend.push({ call, switched: !!previous && !sameModel(previous, call) });
      previous = call;
      pending = turn.status === "running" && call.step.status === "running" && call.input_tokens == null;
      if (!pending) latest = call;
    }
  });
  let peak: number | null = null;
  for (const { call } of trend) {
    if (latest && call && sameModel(latest, call) && call.input_tokens != null) {
      peak = Math.max(peak ?? 0, call.input_tokens);
    }
  }
  return { trend, latest, peak, pending };
}

export function instructionTitle(meta?: InstructionMeta | null, index?: number) {
  if (meta?.name) return meta.name;
  if (meta?.label) return meta.label;
  const source = meta?.source;
  if (source?.kind === "agent" && !meta?.dynamic) return "Agent 基础指令";
  if (source?.kind === "capability" && source.id === "announce_working_directory") return "工作目录";
  return index == null ? "系统指令" : `系统指令 ${index + 1}`;
}

export function position(location: Pick<Injection, "message" | "part" | "end_part"> | { instruction_index: number }) {
  if ("instruction_index" in location) return `系统指令 ${location.instruction_index + 1}`;
  const { message, part, end_part } = location;
  const range = end_part != null && end_part > part ? `–${end_part + 1}` : "";
  return `消息 ${message + 1} · 片段 ${part + 1}${range}`;
}

export function focusInstruction(rows: ContextPart[] | undefined, target: ContextTarget) {
  const injection = target.injection;
  if (!injection || !("instruction_index" in injection)) return;
  const index = injection.instruction_index;
  const row = rows?.[index];
  if (row?.instruction && partValue(row.value).visible !== false &&
      instructionTitle(row.instruction, index) === injection.label) return row;
}

export function containsPart(injection: Injection, message: number, part: number) {
  return injection.message === message && part >= injection.part && part <= (injection.end_part ?? injection.part);
}

function sameRange(a: Injection, b: Injection) {
  return a.message === b.message && a.part === b.part && (a.end_part ?? a.part) === (b.end_part ?? b.part);
}

type PartValue = {
  type?: string;
  name?: string;
  id?: string;
  content?: unknown;
  visible?: boolean;
};

export function partValue(value: unknown): PartValue {
  return value && typeof value === "object" ? value : {};
}

/** 只有后端核实的原始位置才能改变角色；工具、隐藏记录和模型输出不参与注入分组。 */
function injectionAt(row: ContextPart) {
  const { injection, message, part, role } = row;
  const value = partValue(row.value);
  if (injection && message != null && part != null && containsPart(injection, message, part) &&
      (role === "user" || role === "system") && value.visible !== false && value.type === "text") {
    return injection;
  }
}

export interface PartGroup {
  parts: ContextPart[];
  injection?: Injection;
}

export function groupParts(rows: ContextPart[]): PartGroup[] {
  const groups: PartGroup[] = [];
  for (const row of rows) {
    const injection = injectionAt(row);
    const last = groups.at(-1);
    if (injection && last?.injection && sameRange(injection, last.injection) &&
        last.parts.at(-1)?.part === row.part! - 1) {
      last.parts.push(row);
    } else {
      groups.push({ parts: [row], injection });
    }
  }
  return groups;
}

export function inspectorParts(parts: unknown[], role: string | undefined, message: number, request?: TrajectoryStep) {
  return groupParts(parts.map((value, part) => ({
    value, role, message, part,
    injection: request?.injections?.find(item => containsPart(item, message, part)),
    semantic: request?.semantics?.find(item => item.message === message && item.part === part)?.semantic,
  })));
}

function adjacent(a?: ContextPart, b?: ContextPart) {
  if (!a || !b) return a === b;
  const first = injectionAt(a);
  const next = injectionAt(b);
  return first && next && sameRange(first, next) && a.part! + 1 === b.part;
}

/** 差异按原始片段计算；相邻同一注入的变化合起来读，保留两侧的全部原始片段。 */
export function groupChanges(changes: Change[]) {
  const result: Change[][] = [];
  for (const change of changes) {
    const group = result.at(-1);
    const last = group?.at(-1);
    if (group && last?.op === change.op && adjacent(last.old, change.old) && adjacent(last.new, change.new)) {
      group.push(change);
    } else result.push([change]);
  }
  return result;
}

export function completeRange({ parts, injection }: PartGroup) {
  return injection && parts[0].part === injection.part && parts.at(-1)?.part === (injection.end_part ?? injection.part);
}

export function focusGroup(groups: PartGroup[], target: ContextTarget) {
  const matches = groups.filter(group => {
    const { parts, injection } = group;
    if (target.injection) return "message" in target.injection && injection && sameRange(injection, target.injection) && completeRange(group);
    const value = partValue(parts[0].value);
    return target.call && value.type === "tool_call_response" && value.id === target.call;
  });
  return matches.length === 1 ? matches[0] : undefined;
}

export function partLabel(group: PartGroup, legacyAbort = false) {
  const row = group.parts[0];
  const value = partValue(row.value);
  if (value.visible === false) return "历史记录 · 本次模型不可见";
  if (legacyAbort) return "历史中断标记";
  if (group.injection) return "上下文注入";
  if (row.semantic) return row.semantic;
  switch (value.type) {
    case "tool_call": return "工具调用";
    case "tool_call_response": return "工具结果";
    case "compaction": return "压缩摘要";
    case "thinking": return "思考";
    case "retry_prompt": return "重试提示";
    case "text":
      if (row.role === "user") return "玩家";
      if (row.role === "assistant") return "回答";
      if (row.role === "system") return "系统消息";
  }
  return "消息片段";
}

export function outputState(model: TrajectoryStep, turn: TrajectoryTurn | null, missing?: string) {
  const pending = model.status === "running";
  const interrupted = pending && turn && turn.status !== "running";
  const cancelled = turn?.error_code === "CANCELLED";
  if (pending && !interrupted) return "生成中…";
  const state = interrupted || (model.status === "error" && cancelled) ? "已中断" :
    model.status === "error" ? "请求失败" : null;
  return [state, missing].filter(Boolean).join(" · ");
}

/** 全局增量只使记录失效，正文始终重读当前 span。 */
export function invalidatesContext({ event, span }: AuditEventFrame) {
  return event === "request.finished" || event === "request.failed" ||
    (event === "request.updated" && span?.operation === "chat" && !!span.end_ns) ||
    event === "step.script_feedback" || event === "step.reminder";
}
