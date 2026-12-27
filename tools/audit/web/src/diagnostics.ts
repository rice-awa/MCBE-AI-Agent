import type { TrajectoryTurn } from "./types";

/** 终态按轮次计，工具按轨迹步骤计；不把 HTTP 子调用、脚本故障再计一次。 */
export function toolFailures(turn: TrajectoryTurn) {
  return turn.steps.filter(step => step.kind === "tool" && step.status === "error");
}

export function failureTargets(turns: TrajectoryTurn[]) {
  const errors: string[] = [];
  const tools: string[] = [];
  for (const turn of turns) {
    if (turn.status === "error") {
      const error = turn.steps.find(step => step.kind === "error");
      if (error) errors.push(error.id);
    }
    for (const step of toolFailures(turn)) tools.push(step.id);
  }
  return { errors, tools };
}

export function nextTarget(ids: string[], current: string | null) {
  const index = current ? ids.indexOf(current) : -1;
  return ids[(index + 1) % ids.length];
}

/** 只看紧邻的下一轮，不能跳过没有模型步骤的轮次。 */
export function nextRequest(turns: TrajectoryTurn[], turn: TrajectoryTurn) {
  const index = turns.indexOf(turn);
  const next = index >= 0 ? turns[index + 1] : undefined;
  if (!next) return { note: "尚无下一轮" };
  const model = next.steps.find(step => step.kind === "model" && !step.auxiliary);
  if (model) return { id: model.id };
  return { note: next.status === "running" ? "下一轮运行中，尚无模型请求记录" : "下一轮未记录模型请求" };
}

export function truncated(value: unknown): value is { __truncated__: true; preview?: string; omitted?: number } {
  return !!value && typeof value === "object" && "__truncated__" in value && value.__truncated__ === true;
}

/** 轨迹保留的历史 part 不一定对本次请求可见；只有显式 false 才表示不可见。 */
export function hiddenPartLabel(part: unknown) {
  if (part && typeof part === "object" && "visible" in part && part.visible === false) {
    return "历史记录 · 本次模型不可见";
  }
  return null;
}

/** user 也可能只是工具回执；不越过回执或 assistant 去寻找更早的玩家问题。 */
export function requestInput(input: unknown) {
  if (!Array.isArray(input) || !input.length) {
    return { recent: [], history: [], note: truncated(input) ? "输入记录已截断" :
      input == null ? "未记录本次模型请求的输入消息" :
      Array.isArray(input) ? "本次模型请求的输入消息为空" : "输入记录格式无法解析" };
  }
  const last = input.at(-1);
  if (truncated(last)) {
    return { recent: [], history: input.slice(0, -1), note: last.omitted != null
      ? `输入记录已截断，末尾 ${last.omitted} 条消息不可用` : "输入记录已截断" };
  }
  let start = input.length;
  while (start > 0 && input[start - 1]?.role === "system") start--;
  const before = input[start - 1];
  if (start === input.length || (before?.role === "user" && Array.isArray(before.parts) &&
      before.parts.some((part: { type?: string } | null) => part?.type === "text"))) {
    start--;
  }
  return { recent: input.slice(start), history: input.slice(0, start), note: null };
}
