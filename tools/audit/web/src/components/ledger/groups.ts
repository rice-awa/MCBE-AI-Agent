import type { TrajectoryStep } from "../../types";

export interface Row {
  step: TrajectoryStep;
  children: Row[];
  depth: number;
}

/** 只接受本轮内唯一的调用 ID。重复 ID 不能用最后一条覆盖前一条。 */
function index(map: Map<string, Row | null>, key: string, row: Row) {
  map.set(key, map.has(key) ? null : row);
}

/** 不按工具名、时间窗口或相邻顺序猜父级。缺少证据时保留原行。 */
export function groupSteps(steps: TrajectoryStep[]): Row[] {
  const spans = new Map<string, Row | null>();
  const calls = new Map<string, Row | null>();
  const rows = steps.map(step => ({ step, children: [] as Row[], depth: 0 }));
  for (const row of rows) {
    const { kind, span_id, output_messages } = row.step;
    if ((kind === "model" || kind === "tool") && span_id) index(spans, span_id, row);
    if (kind !== "model" || !Array.isArray(output_messages)) continue;
    for (const message of output_messages) {
      if (!Array.isArray(message?.parts)) continue;
      for (const part of message.parts) {
        if (part?.type === "tool_call" && typeof part.id === "string") index(calls, part.id, row);
      }
    }
  }

  const roots: Row[] = [];
  for (const row of rows) {
    const { kind, span_id, parent_span_id, call_id } = row.step;
    let parent: Row | null | undefined;
    if ((kind === "sub" || kind === "answer") && parent_span_id) parent = spans.get(parent_span_id);
    if (kind === "think" && span_id) parent = spans.get(span_id);
    if (kind === "tool" && row.step.model_source !== "ambiguous") {
      parent = call_id && calls.has(call_id) ? calls.get(call_id) : spans.get(parent_span_id ?? "");
    }
    if (parent && (kind === "sub" || parent.step.kind === "model")) parent.children.push(row);
    else roots.push(row);
  }
  return roots;
}

/** 从同一份展示顺序生成 DOM 和键盘导航列表。 */
export function visibleRows(rows: Row[], collapsed: ReadonlySet<string>, depth = 0): Row[] {
  const result: Row[] = [];
  for (const row of rows) {
    result.push({ ...row, depth });
    if (row.children.length && !collapsed.has(row.step.id)) {
      result.push(...visibleRows(row.children, collapsed, depth + 1));
    }
  }
  return result;
}

export function expandPath(rows: Row[], target: string, collapsed: Set<string>): boolean {
  for (const row of rows) {
    if (row.step.id === target) return true;
    if (row.children.length && expandPath(row.children, target, collapsed)) {
      collapsed.delete(row.step.id);
      return true;
    }
  }
  return false;
}
