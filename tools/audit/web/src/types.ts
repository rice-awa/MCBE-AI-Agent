/**
 * 审计轨迹数据契约。
 *
 * 与后端一一对应：`tools/audit/trajectory.py`（Step）+ `tools/audit/server.py`（SSE 帧）。
 * 改这里必须同步后端，并更新 `.trellis/tasks/12-06-audit-trajectory-ui/design.md` §3/§4。
 * 后端未落地前，harness 用 `dev/fixtures.ts` 的同形状假数据。
 */

export type StepKind =
  | "user"
  | "remind"
  | "model"
  | "think"
  | "tool"
  | "sub"
  | "answer"
  | "error"
  | "compact"
  | "script";
export type StepStatus = "ok" | "error" | "running";
export type TurnStatus = "running" | "ok" | "error" | "incomplete";
export type ToolChannel = "server" | "addon" | "http" | "mcp";

export interface CacheUsage {
  cache_read_tokens?: number | null;
  cache_write_tokens?: number | null;
}

export interface TokenUsage extends CacheUsage {
  in: number;
  out: number;
  reasoning: number | null;
}

interface InjectionInfo {
  label: string;
  source?: string;
  nature?: "指令" | "数据";
  scope?: string;
}

/** 消息注入占用同一条消息中的连续片段，原始下标从 0 起，含尾。 */
export interface Injection extends InjectionInfo {
  message: number;
  part: number;
  end_part?: number;
}

export interface InstructionInjection extends InjectionInfo {
  instruction_index: number;
}

export type PartSemantic = "压缩摘要" | "重试提示" | "框架说明";

export interface InstructionMeta {
  label?: string;
  source?: { kind: string; id?: string } | null;
  name?: string | null;
  dynamic?: boolean;
}

interface ToolFeedback {
  call_outcome?: string | null;
  business_status?: string | null;
  timings_ms?: Record<string, number> | null;
}

/** 轨迹上的一步。字段全部可选地按 kind 出现，界面不要假设某 kind 一定有某字段。 */
export interface TrajectoryStep extends ToolFeedback {
  /** 会话内稳定唯一：`${request_id}:${kind}:${key}`。SSE 增量按它合并。 */
  id: string;
  /** 会话内连续序号，从 1 起。 */
  n: number;
  kind: StepKind;
  status: StepStatus;
  /** epoch 秒（浮点）。 */
  t0: number;
  /** epoch 秒。运行中为 null —— 界面不得为它伪造递增耗时。 */
  t1: number | null;
  /** 所属轮次，从 1 起。 */
  turn: number;

  /** user / remind / answer / think 正文。 */
  text?: string | null;

  injection?: Injection | InstructionInjection;

  // ── model ──────────────────────────────────────────────────────────
  model?: string | null;
  provider?: string | null;
  /** 首 token 延迟，秒。拿不到时为 null，界面不画 TTFT 段。 */
  ttft?: number | null;
  /** 只报输出时 tokens.in 也为 0；以原始输入字段区分未记录和真实零值。 */
  input_reported?: boolean;
  tokens?: TokenUsage | null;
  cost?: number | null;
  finish?: string | null;
  response_id?: string | null;
  /** 本次模型调用决定调用的工具名。 */
  tool_names?: string[];
  /** 本次调用可用的工具定义（`gen_ai.tool.definitions`）。 */
  tools?: unknown;
  /** `model_request_parameters`：temperature / tool_choice / stream 等真实请求参数。 */
  request_params?: unknown;
  /** `gen_ai.input.messages`（含历史）。后端按字段限长。 */
  input_messages?: unknown;
  /** 合并消息中的旧宿主标记：消息下标 → part 下标。 */
  legacy_abort_parts?: Record<number, number>;
  /** `gen_ai.output.messages`。后端按字段限长。 */
  output_messages?: unknown;
  /** `gen_ai.system_instructions`。后端按字段限长。 */
  system_instructions?: unknown;
  injections?: Injection[];
  semantics?: { message: number; part: number; semantic: PartSemantic }[];
  instruction_meta?: (InstructionMeta | null)[];

  // ── tool / sub ─────────────────────────────────────────────────────
  tool?: string | null;
  channel?: ToolChannel | null;
  /** message part 的 `tool_call.id` == `execute_tool` span 的 `gen_ai.tool.call.id`。 */
  call_id?: string | null;
  args?: unknown;
  result?: unknown;
  model_source?: "chat" | "pending" | "missing" | "ambiguous";
  bridge_ready?: { version: string; features: string[] };
  model_result?: unknown;
  model_spans?: string[];
  auxiliary?: boolean;

  /** 脚本运行故障或提醒记录。故障状态和模型送达状态彼此独立。 */
  script?: {
    deployment_id?: string;
    execution_id?: string;
    instance_id?: string;
    version?: string | number;
    phase?: string;
    schedule_key?: string;
    signal?: string;
    location?: string;
    occurrences?: number;
    faulted_task_stopped?: boolean;
    status: "received" | "selected" | "delivered";
    origin_request_id: string;
    consumer_request_id?: string;
    feedback_at?: number;
    target?: string;
    key?: string;
    mapping_reason?: string;
    truncated?: boolean;
  };

  // ── compact ────────────────────────────────────────────────────────
  /** 压缩前总轮数 / 压缩后保留原文的轮数（轮次口径，与压缩后保留的逐字尾部一致）。 */
  from_turns?: number | null;
  kept_turns?: number | null;
  /** 摘要字符数；事件没带正文时，界面可据此展示概述。 */
  summary_chars?: number | null;
  /** 压缩后保留的消息条数 / 摘要覆盖的轮数。 */
  kept_messages?: number | null;
  covered_turns?: number | null;
  /** 摘要模型用量，key 为 `i` / `o`（输入 / 输出 token），由产生方给出。 */
  usage?: Record<string, number> | null;
  /** 事件给出的压缩耗时；与 `t1 - t0` 同源，保留原始精度。 */
  duration_ms?: number | null;
  /** 失败时的兜底方式（当前恒为 `"emergency_trim"`，即内存内紧急裁剪）。 */
  fallback?: string | null;

  // ── error ──────────────────────────────────────────────────────────
  code?: string | null;
  message?: string | null;
  stack?: string | null;

  span_id?: string | null;
  parent_span_id?: string | null;
}

export interface TrajectoryTurn {
  /** 手动刷新、重连或补到 chat 实录后，使当前打开的模型记录失效。 */
  contextRevision?: number;
  /** 请求摘要仍可用，但单轮轨迹未能读取。 */
  trajectoryMissing?: boolean;
  request_id: string;
  trace_id: string | null;
  status: TurnStatus;
  started_at: number;
  ended_at: number | null;
  duration_ms: number | null;
  error_code: string | null;
  error_message: string | null;
  input_tokens: number;
  output_tokens: number;
  steps: TrajectoryStep[];
}

export interface SessionSummary {
  player: string;
  conversation: string;
  title: string;
  turn_count: number;
  first_activity_at: number;
  last_activity_at: number;
  ok_count: number;
  error_count: number;
  running_count: number;
  input_tokens: number;
  output_tokens: number;
}

/** `GET /api/requests/{id}/trajectory` */
export interface TrajectoryResponse {
  steps: TrajectoryStep[];
  turn_count: number;
  /** 根 span 是否带 `pydantic_ai.new_message_index`；false 时历史与本轮无法区分。 */
  has_new_message_index: boolean;
  /** 服务端当前时间，epoch 秒。运行中步骤的右端用它算，不用浏览器时钟。 */
  server_time: number;
}

/**
 * `/api/requests` 与 SSE 用的精简请求行。
 * 不含 `input_messages_json` / `attributes_json` / `system_prompt`（单帧可达数百 KB）。
 */
export interface RequestRecord {
  id: string;
  trace_id: string | null;
  player: string | null;
  conversation: string | null;
  provider: string | null;
  model: string | null;
  status: TurnStatus;
  started_at: number | null;
  ended_at: number | null;
  duration_ms: number | null;
  input_tokens: number;
  output_tokens: number;
  error_code: string | null;
  error_message: string | null;
  input_preview: string | null;
  output_text: string | null;
  tool_call_count: number;
  span_count: number;
  updated_seq: number;
}

/** SSE `request.updated` 附带的 span 增量（纳秒）。 */
export interface SpanDelta {
  span_id: string;
  parent_id: string | null;
  name: string;
  operation: string | null;
  status: string | null;
  start_ns: number;
  end_ns: number | null;
  /** instrumentation scope；`opentelemetry.instrumentation.httpx` 即 sub 行。 */
  scope?: string | null;
  /** `gen_ai.tool.call.id`：把 span 增量并回 `step.tool_started` 产生的运行中行。 */
  call_id?: string | null;
}

export type AuditEventType =
  | "request.started"
  | "request.updated"
  | "request.finished"
  | "request.failed"
  | "step.tool_started"
  | "step.tool_finished"
  | "step.steered"
  | "step.text"
  | "step.think_started"
  | "step.think_finished"
  | "step.error"
  | "step.error_feedback"
  | "step.reminder"
  | "script.runtime_error"
  | "step.script_feedback"
  | "step.compaction_started"
  | "step.compaction_finished"
  | "step.compaction_failed";

/**
 * `step.text` 的 payload：思考 / 正文增量，后端按 ~150ms 合并。
 * `index` 与 step id 的 index 一致：text 按含正文的模型响应从 0 编号；thinking 是本轮内 think part 的 0 基序号。
 */
export interface StepTextDelta {
  request_id: string;
  kind: "text" | "thinking";
  index: number;
  delta: string;
  seq: number;
}

/**
 * `step.tool_started` / `step.tool_finished` / `step.think_started` /
 * `step.think_finished` / `step.error` 的 payload。
 * 时间戳由后端给（epoch 秒），前端不猜时间。
 */
export interface StepEventPayload extends ToolFeedback {
  /** step.script_feedback：同时刷新发布轮次。 */
  origin_request_id?: string;
  /** step.steered：系统提醒也会入队，只有玩家补充才有正文。 */
  enqueue_id?: string;
  text?: string;
  request_id: string;
  /** epoch 秒。脚本事件只传刷新用的请求 ID。 */
  t0?: number;
  /** epoch 秒；仅 tool_finished / think_finished 有。 */
  t1?: number;
  /** 仅 think_*：think part 在本轮内的 0 基序号，与 step id 的 index 一致。 */
  index?: number;
  /** 仅 think_finished：思考被取消 / 异常打断（不是自然结束）。 */
  interrupted?: boolean;
  tool?: string;
  call_id?: string;
  channel?: ToolChannel;
  args?: unknown;
  outcome?: "success" | "failed";
  duration_ms?: number;
  /** 仅 tool_finished。后端按字段限长（超长时为 `{__truncated__, size, preview}`）。 */
  result?: unknown;
  code?: string;
  message?: string;
}

export interface AuditEventFrame {
  seq: number;
  event: AuditEventType;
  /** events 行的时间，epoch 秒。 */
  created_at: number;
  request: RequestRecord | null;
  span: SpanDelta | null;
  step: StepEventPayload | null;
  delta: StepTextDelta | null;
}

/** 时间概览条的投影方式。 */
export type StripMode = "equal" | "duration" | "actual";

/**
 * 步骤 id 方案（前端按 id 合并 SSE 增量，后端必须一致）：
 * `${request_id}:user:0` · `${request_id}:answer:${index}` · `${request_id}:think:${index}` ·
 * `${request_id}:tool:${call_id}` · `${request_id}:sub:${span_id}` ·
 * `${request_id}:sub:setup:${host}` ·
 * `${request_id}:model:${span_id}` · `${request_id}:error:0` · `${request_id}:compact:${index}` · `${request_id}:script:${seq}`
 */
export type StepId = string;

/** `GET /api/sessions/{player}/{conversation}` 的单轮摘要（现有接口，未改）。 */
export interface SessionTurnRecord {
  id: string;
  run_id: string;
  player: string;
  conversation: string;
  status: TurnStatus;
  input_preview: string | null;
  output_preview: string | null;
  started_at: number | null;
  ended_at: number | null;
  duration_ms: number | null;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  error_code: string | null;
  error_message: string | null;
  trace_id: string | null;
  created_at: number;
}

export interface SessionDetailResponse {
  session: SessionSummary;
  turns: SessionTurnRecord[];
  /** 服务端当前时间，epoch 秒。 */
  server_time: number;
}
