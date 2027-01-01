/**
 * 审计状态：会话列表 / 当前会话轨迹 / SSE 增量合并 / 请求视图。
 *
 * 约定：
 *  - reducer 只做纯状态变换，并保持结构共享：没变的 turn / step 必须是同一个对象引用，
 *    这样 LedgerRow 靠 React.memo 只重渲染真正变化的那一行。
 *  - 网络副作用都在 useAuditStore 里，通过 ref 读最新 state，避免闭包陈旧。
 *  - SSE 增量按 step id 合并（见 types.ts 的 StepId 方案）；只在「终态」「脚本事件」「span 无法映射
 *    到已有 step」「断线重连」「手动刷新」时重取**那一轮**的 trajectory，不重取整份 detail。
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useReducer, useRef } from "react";
import { api } from "./api.ts";
import { invalidatesContext } from "./context.ts";
import { locatedInjection } from "./format.ts";
import type {
  AuditEventFrame,
  AuditEventType,
  RequestRecord,
  SessionSummary,
  SessionTurnRecord,
  SpanDelta,
  StepEventPayload,
  StepKind,
  StepTextDelta,
  StripMode,
  TrajectoryStep,
  TrajectoryTurn,
  TurnStatus,
} from "./types";
import { readUrl, writeUrl, type View } from "./url.ts";

/** 与 components/strip/TimelineStrip.tsx 的 StripRange 结构一致（不 import，避免循环依赖）。 */
export interface StripRange {
  a: number;
  b: number;
  stepIds: string[];
}

export type LiveStatus = "connecting" | "live" | "retry" | "off";
export type LoadStatus = "idle" | "loading" | "ready" | "error";

const PAGE = 50;
const REFETCH_DEBOUNCE_MS = 250;
const LIST_REFRESH_MS = 300;

export interface AuditState {
  view: View;
  sessions: SessionSummary[];
  sessionsTotal: number;
  sessionsStatus: LoadStatus;
  sessionsError: string | null;
  /** 选中的会话（来自 URL 或点击）；session 载入后才有完整摘要。 */
  target: { player: string; conversation: string } | null;
  session: SessionSummary | null;
  turns: TrajectoryTurn[];
  previews: SessionTurnRecord[];
  turnsStatus: LoadStatus;
  turnsError: string | null;
  selectedStepId: string | null;
  collapsed: ReadonlySet<string>;
  query: string;
  range: StripRange | null;
  mode: StripMode;
  requests: RequestRecord[];
  requestsTotal: number;
  requestsStatus: LoadStatus;
  requestsError: string | null;
  live: LiveStatus;
  /** 全库运行中的请求数（`/api/stats`）。不是当前页会话之和——搜索/分页会让它少算。 */
  runningTotal: number;
  usageRevision: number;
  /** 服务端当前时间（epoch 秒）。运行中步骤的右端由它算，不用浏览器时钟。 */
  serverTime: number | null;
}

type Action =
  | { type: "view"; view: View }
  | { type: "query"; query: string }
  | { type: "mode"; mode: StripMode }
  | { type: "range"; range: StripRange | null }
  | { type: "selectStep"; stepId: string | null }
  | { type: "selectSession"; player: string; conversation: string }
  | { type: "toggleTurn"; requestId: string }
  | { type: "setCollapsed"; requestIds: string[] }
  | { type: "sessions/loading" }
  | { type: "sessions/error"; message: string }
  | { type: "sessions/loaded"; items: SessionSummary[]; total: number; append: boolean }
  | { type: "requests/error"; message: string }
  | { type: "requests/loading" }
  | { type: "requests/loaded"; items: RequestRecord[]; total: number }
  | { type: "turns/loading" }
  | { type: "turns/preview"; session: SessionSummary; turns: SessionTurnRecord[] }
  | { type: "turns/loaded"; baseline: TrajectoryTurn[]; refreshed: ReadonlySet<string>; session: SessionSummary; turns: TrajectoryTurn[]; serverTime: number }
  | { type: "turns/error"; message: string }
  | { type: "turn/missing"; requestId: string }
  | { type: "turn/steps"; requestId: string; steps: TrajectoryStep[]; serverTime: number }
  | { type: "serverTime"; serverTime: number }
  | { type: "stats"; running: number }
  | { type: "frame"; frame: AuditEventFrame }
  | { type: "live"; status: LiveStatus };

/* ── 纯函数 ─────────────────────────────────────────────────────────── */

const KIND_ORDER: Record<StepKind, number> = {
  user: 0,
  remind: 1,
  think: 2,
  model: 3,
  tool: 4,
  sub: 5,
  answer: 6,
  error: 7,
  compact: 8,
  script: 9,
};

/** 后端把 NULL / '' / '(default)' 归一成 '(default)'。 */
const normConv = (value: string | null | undefined) => (!value ? "(default)" : value);

function sortSteps(steps: TrajectoryStep[]): TrajectoryStep[] {
  return [...steps].sort(
    (a, b) =>
      a.t0 - b.t0 ||
      KIND_ORDER[a.kind] - KIND_ORDER[b.kind] ||
      // 同 t0 同 kind 时按后端给的产生顺序（n），不用 id：id 里的 call_10 会排到
      // call_9 前面，和后端的顺序不一致。本地新建的行 n 仍是 0，再退回 id 兜底。
      (a.n || 0) - (b.n || 0) ||
      a.id.localeCompare(b.id),
  );
}

function sortTurns(turns: TrajectoryTurn[]): TrajectoryTurn[] {
  return [...turns].sort((a, b) => a.started_at - b.started_at || a.request_id.localeCompare(b.request_id));
}

/** 只覆盖有定义的字段；`null` 是有意的值（运行中的 t1），`undefined` 是「没给」。 */
function mergeDefined<T extends object>(base: T, patch: Partial<T>): T {
  const out = { ...base } as Record<string, unknown>;
  for (const [key, value] of Object.entries(patch)) {
    if (value !== undefined) out[key] = value;
  }
  return out as T;
}

function upsertStep(turn: TrajectoryTurn, step: TrajectoryStep): TrajectoryTurn {
  const index = turn.steps.findIndex((s) => s.id === step.id);
  if (index < 0) return { ...turn, steps: sortSteps([...turn.steps, step]) };
  const merged = mergeDefined(turn.steps[index], step);
  const steps = turn.steps.slice();
  steps[index] = merged;
  return { ...turn, steps };
}

/** 首次主调用带本轮完整指令，后续调用只列变化。消息类提醒是独立事件。 */
function repeatedInstructions(turns: TrajectoryTurn[]): Set<string> {
  const repeated = new Set<string>();
  type Group = { span: string; texts: Map<string, number> };
  let previous = new Map<string, Group>();
  for (const turn of turns) {
    const first = turn.steps.find(s => s.kind === "model" && !s.auxiliary);
    if (!first) continue;
    const current = new Map<string, Group>();
    for (const step of turn.steps) {
      const meta = locatedInjection(step);
      if (!meta || !("instruction_index" in meta) || !step.span_id || !step.text) continue;
      const key = JSON.stringify([meta.source, meta.label]);
      let group = current.get(key);
      if (group?.span !== step.span_id) {
        group = { span: step.span_id, texts: new Map() };
        current.set(key, group);
      }
      const count = (group.texts.get(step.text) ?? 0) + 1;
      group.texts.set(step.text, count);
      if (step.span_id === first.span_id && count <= (previous.get(key)?.texts.get(step.text) ?? 0)) {
        repeated.add(step.id);
      }
    }
    previous = current;
  }
  return repeated;
}

/** 重复行保留在原始轮次中，便于迟到的轨迹更正后重新比较；只给展示行连续编号。 */
function renumber(turns: TrajectoryTurn[]): TrajectoryTurn[] {
  const repeated = repeatedInstructions(turns);
  let n = 0;
  let changed = false;
  const out = turns.map((turn, index) => {
    const turnNo = index + 1;
    let stepChanged = false;
    const steps = turn.steps.map((step) => {
      const number = repeated.has(step.id) ? 0 : ++n;
      if (step.n === number && step.turn === turnNo) return step;
      stepChanged = true;
      return { ...step, n: number, turn: turnNo };
    });
    if (!stepChanged) return turn;
    changed = true;
    return { ...turn, steps };
  });
  return changed ? out : turns;
}

function turnFromRecord(record: SessionTurnRecord, steps: TrajectoryStep[]): TrajectoryTurn {
  return {
    request_id: record.id,
    trace_id: record.trace_id,
    status: record.status,
    started_at: record.started_at ?? record.created_at,
    ended_at: record.ended_at,
    duration_ms: record.duration_ms,
    error_code: record.error_code,
    error_message: record.error_message,
    input_tokens: record.input_tokens,
    output_tokens: record.output_tokens,
    steps: sortSteps(steps),
  };
}

function patchTurn(turn: TrajectoryTurn, row: RequestRecord): TrajectoryTurn {
  const next: TrajectoryTurn = {
    ...turn,
    trace_id: row.trace_id ?? turn.trace_id,
    status: row.status,
    started_at: row.started_at ?? turn.started_at,
    ended_at: row.ended_at,
    duration_ms: row.duration_ms,
    error_code: row.error_code,
    error_message: row.error_message,
    input_tokens: row.input_tokens,
    output_tokens: row.output_tokens,
  };
  const same =
    next.trace_id === turn.trace_id &&
    next.status === turn.status &&
    next.started_at === turn.started_at &&
    next.ended_at === turn.ended_at &&
    next.duration_ms === turn.duration_ms &&
    next.error_code === turn.error_code &&
    next.error_message === turn.error_message &&
    next.input_tokens === turn.input_tokens &&
    next.output_tokens === turn.output_tokens;
  return same ? turn : next;
}

/** 工具结果里的 `ok` 布尔；没有就返回 null（与后端 `trajectory.tool_status` 同一判据）。 */
function resultOk(result: unknown): boolean | null {
  if (result && typeof result === "object") {
    const { ok, status } = result as { ok?: unknown; status?: unknown };
    if (typeof ok === "boolean") return ok;
    if (typeof status === "string" && status && status !== "ok") return false;
  }
  return null;
}

function applyStepEvent(turn: TrajectoryTurn, payload: StepEventPayload, event: AuditEventType, createdAt: number): TrajectoryTurn {
  if (event === "step.steered" && payload.enqueue_id && payload.text) {
    const t0 = payload.t0 ?? createdAt;
    return upsertStep(turn, {
      id: `${turn.request_id}:user:${payload.enqueue_id}`,
      n: 0,
      kind: "user",
      status: "ok",
      t0,
      t1: t0,
      turn: 1,
      text: payload.text,
    });
  }
  if (event === "step.error") {
    const t0 = payload.t0 ?? createdAt;
    const step: TrajectoryStep = {
      id: `${turn.request_id}:error:0`,
      n: 0,
      kind: "error",
      status: "error",
      t0,
      t1: t0,
      turn: 1,
      code: payload.code ?? null,
      message: payload.message ?? null,
    };
    return {
      ...upsertStep(turn, step),
      status: "error",
      error_code: payload.code ?? turn.error_code,
      error_message: payload.message ?? turn.error_message,
    };
  }
  if (!payload.call_id || (event !== "step.tool_started" && event !== "step.tool_finished")) return turn;
  const id = `${turn.request_id}:tool:${payload.call_id}`;
  const existing = turn.steps.find((s) => s.id === id);
  const finished = event === "step.tool_finished";
  // 旧事件可能将业务失败标成 success，仍须读取回执。
  const ok = resultOk(payload.result);
  const status = payload.outcome === "failed" || ok === false ? "error" : "ok";
  const step: TrajectoryStep = {
    id,
    n: 0,
    kind: "tool",
    turn: 1,
    status: finished ? status : "running",
    t0: payload.t0 ?? existing?.t0 ?? createdAt,
    t1: finished ? (payload.t1 ?? createdAt) : null,
    tool: payload.tool ?? existing?.tool ?? null,
    channel: payload.channel ?? existing?.channel ?? null,
    call_id: payload.call_id,
    call_outcome: payload.call_outcome,
    business_status: payload.business_status,
    timings_ms: payload.timings_ms,
    args: payload.args ?? existing?.args,
    result: payload.result ?? existing?.result,
  };
  return upsertStep(turn, step);
}

function applyThinkEvent(
  turn: TrajectoryTurn,
  payload: StepEventPayload,
  event: AuditEventType,
  createdAt: number,
): TrajectoryTurn {
  if (payload.index === undefined) return turn;
  const id = `${turn.request_id}:think:${payload.index}`;
  const existing = turn.steps.find((s) => s.id === id);
  const finished = event === "step.think_finished";
  const t0 = payload.t0 ?? existing?.t0 ?? createdAt;
  const step: TrajectoryStep = {
    id,
    n: 0,
    kind: "think",
    turn: 1,
    status: finished ? (payload.interrupted ? "error" : "ok") : "running",
    t0,
    t1: finished ? (payload.t1 ?? t0) : null,
    text: existing?.text,
  };
  return upsertStep(turn, step);
}

function applyTextDelta(turn: TrajectoryTurn, delta: StepTextDelta, createdAt: number): TrajectoryTurn {
  const kind: StepKind = delta.kind === "thinking" ? "think" : "answer";
  const id = `${turn.request_id}:${kind}:${delta.index ?? 0}`;
  const existing = turn.steps.find((s) => s.id === id);
  // 已定稿的步骤不再追加增量，避免终态重取后文本重复。
  if (existing && existing.t1 !== null) return turn;
  const base: TrajectoryStep = existing ?? {
    id,
    n: 0,
    kind,
    status: "running",
    t0: createdAt,
    t1: null,
    turn: 1,
    text: "",
  };
  return upsertStep(turn, { ...base, text: (base.text ?? "") + delta.delta });
}

function applySpan(turn: TrajectoryTurn, span: SpanDelta): TrajectoryTurn {
  if (!span.end_ns) return turn;
  let index = -1;
  if (span.call_id) {
    // `step.tool_started` 产生的运行中行还没有 span_id，只能靠 call_id 并回去。
    index = turn.steps.findIndex((s) => !s.span_id && s.model_source !== "ambiguous" && s.call_id === span.call_id);
  }
  if (index < 0) {
    // think 行与它的 model 行共用同一个 chat span_id（think 没有自己的时钟）。
    // 按 span_id 找会先命中 think，把 span 终点写到 think 上，model 行永远收不到。
    index = turn.steps.findIndex((s) => s.span_id === span.span_id &&
      (s.kind === "model" || s.kind === "tool" || s.kind === "sub"));
  }
  if (index < 0) return turn;
  const step = turn.steps[index];
  const next: TrajectoryStep = {
    ...step,
    span_id: step.span_id ?? span.span_id,
    t1: step.timings_ms ? step.t1 : span.end_ns / 1e9,
    // `execute_tool` span 的状态是 UNSET（工具不抛异常），不能把已判定的失败改回成功。
    status: step.status === "error" || span.status === "ERROR" ? "error" : "ok",
  };
  const steps = turn.steps.slice();
  steps[index] = next;
  return { ...turn, steps };
}

function applyFrame(state: AuditState, frame: AuditEventFrame): AuditState {
  const row = frame.request;
  const requestId = row?.id ?? frame.step?.request_id ?? frame.delta?.request_id;
  if (!requestId || !state.target) return state;

  const index = state.turns.findIndex((t) => t.request_id === requestId);
  const inSession =
    index >= 0 ||
    (!!row &&
      row.player === state.target.player &&
      normConv(row.conversation) === normConv(state.target.conversation));
  if (!inSession) return state;

  let turn = index >= 0 ? state.turns[index] : null;
  if (!turn && row && frame.event === "request.started") {
    const t0 = row.started_at ?? frame.created_at;
    turn = {
      request_id: requestId,
      trace_id: row.trace_id,
      status: "running",
      started_at: t0,
      ended_at: null,
      duration_ms: null,
      error_code: null,
      error_message: null,
      input_tokens: 0,
      output_tokens: 0,
      steps: row.input_preview
        ? [
            {
              id: `${requestId}:user:0`,
              n: 0,
              kind: "user",
              status: "ok",
              t0,
              t1: t0,
              turn: 1,
              text: row.input_preview,
            },
          ]
        : [],
    };
  }
  if (!turn) return state;

  if (row) turn = patchTurn(turn, row);
  // 按事件类型区分本轮失败、上一轮反馈和压缩失败，不能仅凭 code / message 判错。
  if (frame.step) {
    turn =
      frame.event === "step.think_started" || frame.event === "step.think_finished"
        ? applyThinkEvent(turn, frame.step, frame.event, frame.created_at)
        : applyStepEvent(turn, frame.step, frame.event, frame.created_at);
  }
  if (frame.delta && turn.status === "running") turn = applyTextDelta(turn, frame.delta, frame.created_at);
  if (frame.span) turn = applySpan(turn, frame.span);
  if (invalidatesContext(frame)) turn = { ...turn, contextRevision: (turn.contextRevision ?? 0) + 1 };

  const turns =
    index >= 0 ? state.turns.map((t, i) => (i === index ? (turn as TrajectoryTurn) : t)) : sortTurns([...state.turns, turn]);
  return { ...state, turns: renumber(turns) };
}

const TERMINAL_TURN: ReadonlySet<TurnStatus> = new Set<TurnStatus>(["ok", "error", "incomplete"]);

/**
 * 后端 trajectory 是权威，但**轮次还在跑**时它看不到尚未导出的 span：本地已经收到的
 * `step.tool_finished` / `step.text` 行不在 incoming 里。这时丢掉它们会让行先消失再出现
 * （闪烁），或者让一个后端永远不会有的行永远停在「运行中」。所以非终态轮次保留所有
 * 本地行；只有终态轮次才按后端裁剪。
 */
function mergeAuthoritativeSteps(
  turn: TrajectoryTurn,
  incoming: TrajectoryStep[],
  terminal: boolean,
): TrajectoryTurn {
  if (terminal) return { ...turn, steps: sortSteps(incoming) };
  const byId = new Set(incoming.map((s) => s.id));
  // HTTP 子行、注入均由后端投影，归属变化时不能继续保留旧行。
  const ambiguous = new Set(incoming.filter(s => s.model_source === "ambiguous" && s.call_id).map(s => s.call_id));
  const kept = turn.steps.filter(s => s.kind !== "sub" && s.kind !== "remind" && !byId.has(s.id) && !ambiguous.has(s.call_id));
  if (!kept.length) return { ...turn, steps: sortSteps(incoming) };
  return { ...turn, steps: sortSteps([...incoming, ...kept]) };
}

function createInitial(): AuditState {
  const url = readUrl();
  return {
    view: url.view,
    sessions: [],
    sessionsTotal: 0,
    sessionsStatus: "loading",
    sessionsError: null,
    target: url.player ? { player: url.player, conversation: url.conversation ?? "(default)" } : null,
    session: null,
    turns: [],
    previews: [],
    turnsStatus: "idle",
    turnsError: null,
    selectedStepId: url.stepId,
    collapsed: new Set<string>(),
    query: url.query,
    range: null,
    mode: url.mode,
    requests: [],
    requestsTotal: 0,
    requestsStatus: url.view === "requests" ? "loading" : "idle",
    requestsError: null,
    live: "connecting",
    runningTotal: 0,
    usageRevision: 0,
    serverTime: null,
  };
}

/** 服务端时间只前进：重取与 SSE 帧都可能带来更旧的时间戳。 */
const laterServerTime = (current: number | null, incoming: number) =>
  current == null || incoming > current ? incoming : current;

function reducer(state: AuditState, action: Action): AuditState {
  switch (action.type) {
    case "view":
      if (action.view === state.view) return state;
      // 离开期间列表不跟随 SSE。切回来时不能把上一次快照当成实时状态。
      return action.view === "requests"
        ? { ...state, view: action.view, selectedStepId: null, requests: [], requestsTotal: 0, requestsStatus: "loading", requestsError: null }
        : { ...state, view: action.view };
    case "query":
      if (state.query === action.query) return state;
      return {
        ...state, query: action.query,
        sessions: [], sessionsTotal: 0, sessionsStatus: "loading", sessionsError: null,
        requests: [], requestsTotal: 0, requestsError: null,
        requestsStatus: state.view === "requests" ? "loading" : "idle",
      };
    case "mode":
      return { ...state, mode: action.mode, range: null };
    case "range":
      return { ...state, range: action.range };
    case "selectStep":
      return { ...state, selectedStepId: action.stepId };
    case "selectSession":
      return {
        ...state,
        view: "sessions",
        target: { player: action.player, conversation: action.conversation },
        session: null,
        turns: [],
        previews: [],
        turnsStatus: "loading",
        turnsError: null,
        selectedStepId: null,
        collapsed: new Set<string>(),
        range: null,
      };
    case "toggleTurn": {
      const next = new Set(state.collapsed);
      if (next.has(action.requestId)) next.delete(action.requestId);
      else next.add(action.requestId);
      return { ...state, collapsed: next };
    }
    case "setCollapsed":
      return { ...state, collapsed: new Set(action.requestIds) };
    case "sessions/loading":
      return { ...state, sessionsStatus: "loading", sessionsError: null };
    case "sessions/error":
      return { ...state, sessionsStatus: "error", sessionsError: action.message };
    case "sessions/loaded":
      return {
        ...state,
        sessions: action.append ? [...state.sessions, ...action.items] : action.items,
        sessionsTotal: action.total,
        sessionsStatus: "ready",
        sessionsError: null,
      };
    case "requests/loading":
      return { ...state, requestsStatus: "loading", requestsError: null };
    case "requests/error":
      return { ...state, requestsStatus: "error", requestsError: action.message };
    case "requests/loaded":
      return { ...state, requests: action.items, requestsTotal: action.total, requestsStatus: "ready", requestsError: null };
    case "turns/loading":
      return { ...state, turnsStatus: "loading", turnsError: null };
    case "turns/preview":
      return state.turns.length ? state : { ...state, session: action.session, previews: action.turns };
    case "turns/loaded": {
      // 刷新 / 断线重连时不能整份替换：已经消费掉的 step.* 事件不会重放，
      // 整份替换会把运行中轮次的本地行全丢掉。按轮次合并。
      const existing = new Map(state.turns.map((t) => [t.request_id, t]));
      const baseline = new Map(action.baseline.map(t => [t.request_id, t.contextRevision]));
      const turns = action.turns.map((turn) => {
        const previous = existing.get(turn.request_id);
        if (!previous) return turn;
        existing.delete(turn.request_id);
        // 并行的单轮补拉可能已成功返回空轨迹，也可能已失败。两者都不能用旧快照覆盖。
        const refreshed = action.refreshed.has(turn.request_id);
        const changed = previous.contextRevision !== baseline.get(turn.request_id);
        const keepSteps = refreshed || turn.trajectoryMissing || (changed && previous.steps.some(s => s.kind === "model"));
        // 读取会话摘要和各轮轨迹之间可能收到更新帧，不能回退终态或已报告用量。
        const terminal = TERMINAL_TURN.has(previous.status);
        const keepSummary = (changed && terminal) || (turn.status === "running" && (changed || terminal));
        return {
          ...(keepSummary ? previous : turn),
          contextRevision: (previous.contextRevision ?? 0) + 1,
          trajectoryMissing: refreshed ? previous.trajectoryMissing : turn.trajectoryMissing,
          steps: keepSteps ? previous.steps : mergeAuthoritativeSteps(previous, turn.steps, TERMINAL_TURN.has(turn.status)).steps,
        };
      });
      // 请求列表读取后才开始的轮次不在这次快照里。
      for (const [id, turn] of existing) if (!baseline.has(id)) turns.push(turn);
      return {
        ...state,
        session: action.session,
        previews: [],
        turns: renumber(sortTurns(turns)),
        turnsStatus: "ready",
        serverTime: laterServerTime(state.serverTime, action.serverTime),
      };
    }
    case "turns/error":
      return { ...state, turnsStatus: "error", turnsError: action.message };
    case "stats":
      return { ...state, runningTotal: action.running, usageRevision: state.usageRevision + 1 };
    case "serverTime": {
      const serverTime = laterServerTime(state.serverTime, action.serverTime);
      return serverTime === state.serverTime ? state : { ...state, serverTime };
    }
    case "turn/missing":
      return {
        ...state,
        turns: state.turns.map(turn => turn.request_id === action.requestId ? { ...turn, trajectoryMissing: true } : turn),
      };
    case "turn/steps": {
      const index = state.turns.findIndex((t) => t.request_id === action.requestId);
      if (index < 0) return state;
      const turns = state.turns.slice();
      const turn = turns[index];
      turns[index] = mergeAuthoritativeSteps(
        { ...turn, trajectoryMissing: false },
        action.steps,
        TERMINAL_TURN.has(turn.status),
      );
      return {
        ...state,
        turns: renumber(turns),
        serverTime: laterServerTime(state.serverTime, action.serverTime),
      };
    }
    case "frame":
      return applyFrame(state, action.frame);
    case "live":
      return { ...state, live: action.status };
    default:
      return state;
  }
}

/* ── 副作用 ─────────────────────────────────────────────────────────── */

async function mapPool<T, R>(items: T[], limit: number, fn: (item: T) => Promise<R>): Promise<R[]> {
  const out = new Array<R>(items.length);
  let next = 0;
  const workers = Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (next < items.length) {
      const index = next++;
      out[index] = await fn(items[index]);
    }
  });
  await Promise.all(workers);
  return out;
}

function hasStepForSpan(state: AuditState, requestId: string, span: SpanDelta): boolean {
  return state.turns.some(t => t.request_id === requestId && t.steps.some(s => s.span_id === span.span_id));
}

export interface AuditActions {
  setView: (view: View) => void;
  setQuery: (query: string) => void;
  setMode: (mode: StripMode) => void;
  setRange: (range: StripRange | null) => void;
  selectStep: (stepId: string | null) => void;
  selectSession: (player: string, conversation: string) => void;
  toggleTurn: (requestId: string) => void;
  setCollapsed: (requestIds: string[]) => void;
  loadMoreSessions: () => void;
  refresh: () => void;
  retryRequests: () => void;
  retrySessions: () => void;
}

// 每个资源独立串行读取。事件再密也不打断慢请求；同一轮内的刷新合并为一次补拉。
function listReader(read: (signal: AbortSignal, append: boolean) => Promise<void>) {
  let active: { controller: AbortController; append: boolean; pending: boolean } | null = null;
  function cancel() {
    active?.controller.abort();
    active = null;
  }
  async function load(append = false) {
    if (active) {
      if (append) return;
      if (!active.append) {
        active.pending = true;
        return;
      }
      // 列表顺序可能已变，旧 offset 不能再用于追加。
      cancel();
    }
    const task = { controller: new AbortController(), append, pending: false };
    active = task;
    try {
      await read(task.controller.signal, append);
    } finally {
      if (active === task) {
        active = null;
        if (task.pending) void load();
      }
    }
  }
  return { load, cancel };
}

export function useAuditStore(): { state: AuditState; actions: AuditActions } {
  const [state, dispatch] = useReducer(reducer, undefined, createInitial);
  const stateRef = useRef(state);
  useLayoutEffect(() => { stateRef.current = state; });

  const pendingRefetch = useRef(new Set<string>());
  const refetchTimer = useRef<number | undefined>(undefined);
  const listTimer = useRef<number | undefined>(undefined);
  const firstOpen = useRef(true);
  const sessionLoad = useRef<{ controller: AbortController; refreshed: Set<string> } | null>(null);
  const turnLoads = useRef(new Map<string, AbortController>());

  const stats = useMemo(() => listReader(async signal => {
    try {
      const result = await api.stats(signal);
      if (!signal.aborted) dispatch({ type: "stats", running: result.running });
    } catch {
      /* 顶栏计数失败不影响主流程 */
    }
  }), []);

  const sessions = useMemo(() => listReader(async (signal, append) => {
    const { query, sessions: rows } = stateRef.current;
    const limit = append ? PAGE : Math.max(PAGE, rows.length);
    const offset = append ? rows.length : 0;
    const q = query || undefined;
    dispatch({ type: "sessions/loading" });
    try {
      const res = await api.sessions({ limit, offset, q }, signal);
      const items = [...res.items];
      // 服务端限制单页大小；刷新时一次替换整个已展开范围。
      let total = res.total;
      while (!signal.aborted && res.limit < limit && items.length && items.length < Math.min(limit, total - offset)) {
        const next = await api.sessions({ limit: limit - items.length, offset: offset + items.length, q }, signal);
        total = next.total;
        if (!next.items.length) break;
        items.push(...next.items);
      }
      if (!signal.aborted) dispatch({ type: "sessions/loaded", items, total, append });
    } catch (error) {
      if (!signal.aborted) dispatch({ type: "sessions/error", message: String(error) });
    }
  }), []);

  const requests = useMemo(() => listReader(async signal => {
    const { query, view } = stateRef.current;
    if (view !== "requests") return;
    dispatch({ type: "requests/loading" });
    try {
      const res = await api.requests({ limit: PAGE, q: query || undefined }, signal);
      if (!signal.aborted) dispatch({ type: "requests/loaded", items: res.items, total: res.total });
    } catch (error) {
      if (!signal.aborted) dispatch({ type: "requests/error", message: String(error) });
    }
  }), []);

  const loadSession = useCallback(async (player: string, conversation: string) => {
    sessionLoad.current?.controller.abort();
    const baseline = stateRef.current.turns;
    const controller = new AbortController();
    for (const load of turnLoads.current.values()) load.abort();
    turnLoads.current.clear();
    const refreshed = new Set<string>();
    sessionLoad.current = { controller, refreshed };
    const { signal } = controller;
    dispatch({ type: "turns/loading" });
    try {
      const detail = await api.session(player, conversation, signal);
      if (signal.aborted) return;
      dispatch({ type: "turns/preview", session: detail.session, turns: detail.turns });
      const turns = await mapPool(detail.turns, 6, async (record) => {
        try {
          const traj = await api.trajectory(record.id, signal);
          return turnFromRecord(record, traj.steps);
        } catch {
          // 单轮 trajectory 失败不拖垮整个会话；这一轮先只显示摘要。
          return { ...turnFromRecord(record, []), trajectoryMissing: true };
        }
      });
      if (signal.aborted) return;
      dispatch({ type: "turns/loaded", baseline, refreshed, session: detail.session, turns, serverTime: detail.server_time });
    } catch (error) {
      if (signal.aborted) return;
      dispatch({ type: "turns/error", message: String(error) });
    } finally {
      if (sessionLoad.current?.controller === controller) sessionLoad.current = null;
    }
  }, []);

  const refetchTurn = useCallback(async (requestId: string) => {
    const loads = turnLoads.current;
    loads.get(requestId)?.abort();
    const controller = new AbortController();
    loads.set(requestId, controller);
    try {
      const traj = await api.trajectory(requestId, controller.signal);
      if (controller.signal.aborted) return;
      sessionLoad.current?.refreshed.add(requestId);
      dispatch({ type: "turn/steps", requestId, steps: traj.steps, serverTime: traj.server_time });
    } catch {
      if (controller.signal.aborted) return;
      sessionLoad.current?.refreshed.add(requestId);
      dispatch({ type: "turn/missing", requestId });
    } finally {
      if (loads.get(requestId) === controller) loads.delete(requestId);
    }
  }, []);

  const scheduleRefetch = useCallback(
    (requestId: string, immediate = false) => {
      if (immediate) {
        pendingRefetch.current.delete(requestId);
        void refetchTurn(requestId);
        return;
      }
      pendingRefetch.current.add(requestId);
      window.clearTimeout(refetchTimer.current);
      refetchTimer.current = window.setTimeout(() => {
        const ids = [...pendingRefetch.current];
        pendingRefetch.current.clear();
        ids.forEach((id) => void refetchTurn(id));
      }, REFETCH_DEBOUNCE_MS);
    },
    [refetchTurn],
  );

  const scheduleListRefresh = useCallback(() => {
    if (listTimer.current !== undefined) return;
    listTimer.current = window.setTimeout(() => {
      listTimer.current = undefined;
      void stats.load();
      void sessions.load();
      void requests.load();
    }, LIST_REFRESH_MS);
  }, [requests, sessions, stats]);

  const handleFrame = useCallback(
    (frame: AuditEventFrame) => {
      const before = stateRef.current;
      dispatch({ type: "frame", frame });
      // 帧的 created_at 就是服务端「此刻」：运行中步骤的右端跟着它走，不需要前端时钟。
      dispatch({ type: "serverTime", serverTime: frame.created_at });

      const requestId = frame.request?.id ?? frame.step?.request_id ?? frame.delta?.request_id;
      const terminal = frame.event === "request.finished" || frame.event === "request.failed";
      const started = frame.event === "request.started";
      if (started || terminal || (before.view === "usage" && frame.span?.operation === "chat")) scheduleListRefresh();
      if (!requestId || !before.target) return;

      const origin = frame.step?.origin_request_id;
      if (frame.event === "step.script_feedback" && origin && origin !== requestId &&
          before.turns.some((t) => t.request_id === origin)) {
        scheduleRefetch(origin);
      }
      const inSession =
        before.turns.some((t) => t.request_id === requestId) ||
        (!!frame.request &&
          frame.request.player === before.target.player &&
          normConv(frame.request.conversation) === normConv(before.target.conversation));
      if (!inSession) return;

      if (terminal) {
        scheduleRefetch(requestId, true);
      } else if (frame.event === "script.runtime_error" || frame.event === "step.script_feedback" || frame.event === "step.reminder") {
        // 脚本运行期可超出发布轮次，结束后仍要接收故障和提醒回执。
        scheduleRefetch(requestId);
      } else if (frame.event === "request.updated" && frame.span) {
        // 同一 chat 结束也要补齐输出、工具关系及注入，不能只给时间条写终点。
        if (invalidatesContext(frame)) scheduleRefetch(requestId, true);
        else if (!hasStepForSpan(before, requestId, frame.span)) scheduleRefetch(requestId);
      }
    },
    [scheduleListRefresh, scheduleRefetch],
  );

  useEffect(() => {
    void stats.load();
    return stats.cancel;
  }, [stats]);

  // 顶栏已经对搜索输入做了防抖。提交新查询时同步作废旧读取和待补拉标记。
  useLayoutEffect(() => {
    void sessions.load();
    return sessions.cancel;
  }, [state.query, sessions]);

  useLayoutEffect(() => {
    if (state.view === "requests") void requests.load();
    return requests.cancel;
  }, [state.view, state.query, requests]);

  const refresh = useCallback(() => {
    window.clearTimeout(listTimer.current);
    listTimer.current = undefined;
    for (const reader of [stats, sessions, requests]) {
      reader.cancel();
      void reader.load();
    }
    const { target } = stateRef.current;
    if (target) void loadSession(target.player, target.conversation);
  }, [requests, sessions, stats, loadSession]);

  // 选中会话变化：载入轮次 + 每轮 trajectory。
  // target 只在 selectSession 时换新对象，直接依赖它——不拼复合键（玩家名 / 会话 id 里
  // 可能有空格，拼键再 split 会切错）。
  const target = state.target;
  useEffect(() => {
    if (!target) return;
    const loads = turnLoads.current;
    const queued = pendingRefetch.current;
    void loadSession(target.player, target.conversation);
    return () => {
      window.clearTimeout(refetchTimer.current);
      queued.clear();
      sessionLoad.current?.controller.abort();
      for (const controller of loads.values()) controller.abort();
      loads.clear();
    };
  }, [target, loadSession]);

  // SSE
  useEffect(() => {
    if (typeof EventSource === "undefined") {
      dispatch({ type: "live", status: "off" });
      return;
    }
    const source = new EventSource("/api/events");
    source.onopen = () => {
      const first = firstOpen.current;
      firstOpen.current = false;
      dispatch({ type: "live", status: "live" });
      if (!first) {
        // 断线重连：Last-Event-ID 只覆盖本浏览器收过的事件，整取一次对齐。
        refresh();
      }
    };
    source.onerror = () => {
      firstOpen.current = false;
      dispatch({ type: "live", status: "retry" });
    };
    source.onmessage = (event) => {
      let frame: AuditEventFrame;
      try {
        frame = JSON.parse(event.data) as AuditEventFrame;
      } catch {
        return;
      }
      handleFrame(frame);
    };
    return () => source.close();
  }, [handleFrame, refresh]);

  // URL 深链
  useEffect(() => {
    writeUrl({
      view: state.view,
      player: state.target?.player ?? null,
      conversation: state.target?.conversation ?? null,
      stepId: state.selectedStepId,
      query: state.query,
      mode: state.mode,
    });
  }, [state.view, state.target, state.selectedStepId, state.query, state.mode]);

  useEffect(
    () => () => {
      window.clearTimeout(refetchTimer.current);
      window.clearTimeout(listTimer.current);
      listTimer.current = undefined;
    },
    [],
  );

  const actions = useMemo<AuditActions>(
    () => ({
      setView: (view) => dispatch({ type: "view", view }),
      setQuery: (query) => dispatch({ type: "query", query }),
      setMode: (mode) => dispatch({ type: "mode", mode }),
      setRange: (range) => dispatch({ type: "range", range }),
      selectStep: (stepId) => dispatch({ type: "selectStep", stepId }),
      selectSession: (player, conversation) => dispatch({ type: "selectSession", player, conversation }),
      toggleTurn: (requestId) => dispatch({ type: "toggleTurn", requestId }),
      setCollapsed: (requestIds) => dispatch({ type: "setCollapsed", requestIds }),
      loadMoreSessions: () => void sessions.load(true),
      retryRequests: () => void requests.load(),
      retrySessions: () => void sessions.load(),
      refresh,
    }),
    [requests, sessions, refresh],
  );

  const turns = useMemo(() => state.turns.map(turn =>
    turn.steps.some(step => step.n === 0)
      ? { ...turn, steps: turn.steps.filter(step => step.n !== 0) }
      : turn,
  ), [state.turns]);
  return { state: { ...state, turns }, actions };
}
