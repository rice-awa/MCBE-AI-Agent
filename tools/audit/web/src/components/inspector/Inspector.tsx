import { api } from "../../api";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { hiddenPartLabel, nextRequest, requestInput, truncated } from "../../diagnostics";
import { fmtClock, fmtSeconds, prettyJson, scriptDelivery, TURN_STATUS_LABEL } from "../../format";
import { reminderBody, reminderText, requestText } from "../../reminder";
import { toolSummary } from "../../summary";
import { CopyButton, Duration, JsonBlock, KindTag } from "../atoms";
import { Execution } from "../Evidence";
import { ResizeHandle } from "../ResizeHandle";
import type {
  SessionSummary,
  StepKind,
  StepStatus,
  ToolChannel,
  TrajectoryStep,
  TrajectoryTurn,
} from "../../types";
import { InspectorTabs, tabsFor, type InspectorTabId } from "./InspectorTabs";
import "../../styles/inspector.css";

/** 抽屉左边缘的拖动把柄；不传则不渲染。 */
export interface InspectorResize {
  value: number;
  min: number;
  max: number;
  defaultValue: number;
  onChange: (value: number) => void;
  onCommit: () => void;
}

export interface InspectorProps {
  /** null → 抽屉收起（关闭后仍保留上一条内容，滑出过程不闪空态）。 */
  step: TrajectoryStep | null;
  turn: TrajectoryTurn | null;
  session: SessionSummary | null;
  turns?: TrajectoryTurn[];
  onReveal?: (id: string) => void;
  onContext?: (span: string) => void;
  onClose: () => void;
  /** true：带遮罩并阻断背后的点击（窄屏）；false：浮动抽屉，背后的账本仍可见可点（宽屏）。 */
  scrim?: boolean;
  resize?: InspectorResize;
  className?: string;
}

const DASH = "—";
/** 概览下方内联预览的高度上限（px）。 */
const PREVIEW_MAX_HEIGHT = 220;
/** 独立 tab 里 JSON 的高度上限（px）。 */
const BLOCK_MAX_HEIGHT = 440;

const CHANNEL_LABEL: Record<ToolChannel, string> = {
  server: "server（宿主）",
  addon: "addon（脚本）",
  http: "http",
  mcp: "MCP",
};

const STEP_STATUS_LABEL: Record<StepStatus, string> = {
  ok: "成功",
  error: "失败",
  running: "运行中",
};

function text(value: string | null | undefined): string {
  return value == null || value === "" ? DASH : value;
}

function durationMs(step: TrajectoryStep): number | null {
  return step.t1 == null ? null : Math.max(0, (step.t1 - step.t0) * 1000);
}

function titleOf(step: TrajectoryStep): string {
  switch (step.kind) {
    case "tool":
    case "sub":
      return text(step.tool);
    case "model":
      return text(step.model);
    case "error":
      return text(step.code);
    case "user":
      return "玩家消息";
    case "remind":
      return "上下文提醒";
    case "think":
      return "思考";
    case "answer":
      return step.parent_span_id ? "工具调用前的说明" : step.t1 == null ? "模型消息" : "最终回答";
    case "script":
      return step.status === "error" ? "脚本运行错误" : "脚本故障提醒";
    case "compact":
      return "压缩";
  }
}

/** Raw JSON：去掉会话内定位用的 `id` / `n` / `turn`，其余原样。 */
function rawStep(step: TrajectoryStep): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(step)) {
    if (key === "id" || key === "n" || key === "turn") continue;
    out[key] = value;
  }
  return out;
}

function Row({
  label,
  children,
  tone,
}: {
  label: string;
  children: ReactNode;
  tone?: "ok" | "error" | "running" | "muted";
}) {
  return (
    <>
      <dt>{label}</dt>
      <dd className={tone ? `is-${tone}` : undefined}>{children}</dd>
    </>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="audit-insp-sec">
      <h4 className="audit-insp-h">{title}</h4>
      {children}
    </section>
  );
}

/** 结束时间：运行中没有 t1，写「运行中」，不伪造。 */
function endCell(step: TrajectoryStep) {
  if (step.t1 == null) return <span className="is-muted">运行中</span>;
  return fmtClock(step.t1, true);
}

function durationCell(step: TrajectoryStep) {
  const ms = durationMs(step);
  if (ms == null) return <span className="is-muted">运行中</span>;
  return <Duration ms={ms} />;
}

function Overview({
  step,
  turn,
  session,
}: {
  step: TrajectoryStep;
  turn: TrajectoryTurn | null;
  session: SessionSummary | null;
}) {
  const turnLabel = session ? `Turn ${step.turn} / ${session.turn_count}` : `Turn ${step.turn}`;
  const body = (() => {
    switch (step.kind) {
      case "user":
        return (
          <dl className="audit-insp-kv">
            <Row label="玩家">{text(session?.player)}</Row>
            <Row label="会话">{text(session?.conversation)}</Row>
            <Row label="时间">{fmtClock(step.t0, true)}</Row>
            <Row label="轮次">{turnLabel}</Row>
            <Row label="请求 ID">{text(turn?.request_id)}</Row>
            <Row label="Trace ID">{text(turn?.trace_id)}</Row>
          </dl>
        );
      case "model":
        return (
          <dl className="audit-insp-kv">
            <Row label="状态" tone={step.status}>{STEP_STATUS_LABEL[step.status]}</Row>
            <Row label="Provider">{text(step.provider)}</Row>
            <Row label="TTFT">{fmtSeconds(step.ttft)}</Row>
            <Row label="结束原因">{text(step.finish)}</Row>
            <Row label="响应 ID">{text(step.response_id)}</Row>
            <Row label="开始">{fmtClock(step.t0, true)}</Row>
            <Row label="结束">{endCell(step)}</Row>
            <Row label="耗时">{durationCell(step)}</Row>
          </dl>
        );
      case "tool":
      case "sub": {
        const status = step.status;
        return (
          <dl className="audit-insp-kv">
            <Row
              label="状态"
              tone={step.business_status === "unknown" ? "muted" : status}
            >
              {step.business_status === "unknown" ? "结果未知" : STEP_STATUS_LABEL[status]}
            </Row>
            <Row label="开始">{fmtClock(step.t0, true)}</Row>
            <Row label="结束">{endCell(step)}</Row>
            <Row label="耗时">{durationCell(step)}</Row>
            {step.channel && <Row label="通道">{CHANNEL_LABEL[step.channel]}</Row>}
            {step.call_id && <Row label="调用 ID">{step.call_id}</Row>}
          </dl>
        );
      }
      case "answer":
        return (
          <dl className="audit-insp-kv">
            <Row label="字符数">{step.text?.length ?? 0}</Row>
            <Row label="时间">{fmtClock(step.t0, true)}</Row>
            <Row label="轮次">{turnLabel}</Row>
          </dl>
        );
      case "think":
        return (
          <dl className="audit-insp-kv">
            <Row label="字符数">{step.text?.length ?? 0}</Row>
            {step.status === "error" ? (
              <Row label="状态" tone="error">
                已中断
              </Row>
            ) : null}
            <Row label="开始">{fmtClock(step.t0, true)}</Row>
            <Row label="结束">{endCell(step)}</Row>
            <Row label="耗时">{durationCell(step)}</Row>
          </dl>
        );
      case "remind":
        return (
          <dl className="audit-insp-kv">
            <Row label="可见范围">本次模型请求</Row>
            <Row label="时间">{fmtClock(step.t0, true)}</Row>
            <Row label="轮次">{turnLabel}</Row>
          </dl>
        );
      case "compact":
        return (
          <dl className="audit-insp-kv">
            <Row label="状态" tone={step.status}>{STEP_STATUS_LABEL[step.status]}</Row>
            {step.text && <Row label="摘要">{step.text}</Row>}
            {step.message && <Row label="原因" tone="error">{step.message}</Row>}
            {step.fallback && <Row label="处理方式">紧急裁剪</Row>}
            <Row label="耗时">{durationCell(step)}</Row>
          </dl>
        );
      case "script": {
        const script = step.script;
        if (!script) return null;
        return (
          <dl className="audit-insp-kv">
            <Row label="模型提醒" tone={script.status === "delivered" ? "ok" : "muted"}>{scriptDelivery(step)}</Row>
            {step.code && <Row label="异常" tone="error">{step.code}</Row>}
            {step.message && <Row label="消息">{step.message}</Row>}
            {script.location && <Row label="位置">{script.location}</Row>}
            {script.mapping_reason && (
              <Row label="源码映射" tone="muted">
                {script.mapping_reason === "no_map" ? "缺少映射文件" : "无法定位到源码"}
              </Row>
            )}
            {script.truncated && <Row label="诊断" tone="muted">已截断</Row>}
            {script.occurrences != null && <Row label="累计次数">{script.occurrences}</Row>}
            {script.phase && <Row label="阶段">{script.phase}</Row>}
            {script.schedule_key && <Row label="任务">{script.schedule_key}</Row>}
            {script.signal && <Row label="事件">{script.signal}</Row>}
            {script.faulted_task_stopped != null && (
              <Row label="故障任务">{script.faulted_task_stopped ? "已停止" : "未停止"}</Row>
            )}
            {script.key && <Row label="订阅">{script.key}</Row>}
            {script.target && <Row label="作用域">{script.target}</Row>}
            {script.deployment_id && <Row label="部署">{script.deployment_id}</Row>}
            {script.version != null && <Row label="版本">{script.version}</Row>}
            {script.execution_id && <Row label="执行 ID">{script.execution_id}</Row>}
            {script.instance_id && <Row label="实例 ID">{script.instance_id}</Row>}
            <Row label="记录时间">{fmtClock(step.t0, true)}</Row>
            {script.feedback_at != null && (
              <Row label={script.status === "delivered" ? "送达时间" : "选中时间"}>
                {fmtClock(script.feedback_at, true)}
              </Row>
            )}
            <Row label="发布请求">{script.origin_request_id}</Row>
            {script.consumer_request_id && <Row label="提醒请求">{script.consumer_request_id}</Row>}
            <Row label="聊天状态">{turn ? TURN_STATUS_LABEL[turn.status] : DASH}</Row>
          </dl>
        );
      }
      case "error":
        return (
          <dl className="audit-insp-kv">
            <Row label="错误码" tone="error">
              {text(step.code)}
            </Row>
            <Row label="消息" tone="error">
              {text(step.message)}
            </Row>
            <Row label="时间">{fmtClock(step.t0, true)}</Row>
            <Row label="轮次状态" tone={turn?.status === "error" ? "error" : undefined}>
              {turn ? TURN_STATUS_LABEL[turn.status] : STEP_STATUS_LABEL[step.status]}
            </Row>
          </dl>
        );
    }
  })();

  if (step.kind === "remind") {
    return (
      <>
        <div className="audit-prose audit-insp-lead">{reminderBody(step.text ?? "")}</div>
        {body}
      </>
    );
  }

  if (step.kind === "tool") {
    return <>
      {body}
      <Section title="调用参数"><JsonBlock value={step.args} maxHeight={PREVIEW_MAX_HEIGHT} /></Section>
      <ModelResult step={step} />
      <details><summary>内部执行详情</summary><Execution step={step} /></details>
    </>;
  }
  if (step.kind === "sub") {
    const summary = toolSummary(step);
    return (
      <>
        {summary && <div className="audit-prose audit-insp-lead">{summary}</div>}
        {body}
        {!summary && step.status !== "running" && step.result != null && (
          <Section title="结果预览">
            <JsonBlock value={step.result} maxHeight={PREVIEW_MAX_HEIGHT} />
          </Section>
        )}
      </>
    );
  }

  if (step.kind === "model") {
    const names = step.tool_names ?? [];
    return (
      <>
        {names.length > 0 && (
          <div className="audit-insp-lead">调用工具 · {names.join("、")}</div>
        )}
        {body}
      </>
    );
  }

  return body;
}

/** 本次调用窗口的右端：下一个 model 步骤的起点（没有下一个则为 +∞）。 */
function nextModelT0(turn: TrajectoryTurn | null, step: TrajectoryStep): number {
  if (!turn) return Number.POSITIVE_INFINITY;
  let next = Number.POSITIVE_INFINITY;
  for (const s of turn.steps) {
    if (s.kind === "model" && s.t0 > step.t0 && s.t0 < next) next = s.t0;
  }
  return next;
}

function MessageParts({ message, request = false }: { message: unknown; request?: boolean }) {
  if (truncated(message) && typeof message.omitted === "number") {
    return <p className="audit-insp-note">记录已截断，末尾 {message.omitted} 条消息不可用。</p>;
  }
  if (!message || typeof message !== "object" || !("parts" in message) || !Array.isArray(message.parts)) {
    return <JsonBlock value={message} maxHeight={BLOCK_MAX_HEIGHT} />;
  }
  const role = "role" in message ? message.role : null;
  return message.parts.map((part: unknown, index: number) => {
    const hidden = request && hiddenPartLabel(part);
    if (hidden) {
      return (
        <Fold key={index} title={hidden}>
          <JsonBlock value={part} maxHeight={BLOCK_MAX_HEIGHT} />
        </Fold>
      );
    }
    if (truncated(part)) {
      return <p key={index} className="audit-insp-note">消息已截断，末尾内容不可用。</p>;
    }
    if (part && typeof part === "object" && "type" in part) {
      if ("content" in part && truncated(part.content)) {
        return (
          <Section key={index} title="正文已截断">
            <div className="audit-prose">{part.content.preview}</div>
          </Section>
        );
      }
      if ((part.type === "thinking" || part.type === "text") && "content" in part && typeof part.content === "string") {
        const { label, content } = part.type === "text" && (role === "user" || role === "system")
          ? requestText(role, part.content)
          : { label: part.type === "thinking" ? "思考" : role === "assistant" ? "回答" : "输入", content: part.content };
        return (
          <Section key={index} title={label}>
            <div className="audit-prose">{content}</div>
          </Section>
        );
      }
      if (part.type === "tool_call" || part.type === "tool_call_response") {
        return (
          <Section key={index} title={part.type === "tool_call" ? "工具调用" : "工具结果"}>
            <JsonBlock value={part} maxHeight={BLOCK_MAX_HEIGHT} />
          </Section>
        );
      }
    }
    return <JsonBlock key={index} value={part} maxHeight={BLOCK_MAX_HEIGHT} />;
  });
}

/** 不提前为折叠的工具定义和历史构建数千个 JSON 高亮节点。 */
function Fold({ title, children }: { title: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <details className="audit-insp-fold" onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>{title}</summary>
      {open && children}
    </details>
  );
}

function RequestTab({ step, turn }: { step: TrajectoryStep; turn: TrajectoryTurn | null }) {
  const [payload, setPayload] = useState<Partial<TrajectoryStep>>();
  const [failed, setFailed] = useState(false);
  const id = turn?.request_id;
  const span = step.span_id;
  useEffect(() => {
    if (!id || !span) return;
    const controller = new AbortController();
    api.inspector(id, span, controller.signal).then(setPayload).catch(() => {
      if (!controller.signal.aborted) setFailed(true);
    });
    return () => controller.abort();
  }, [id, span]);
  if (failed) return <p>请求记录读取失败</p>;
  if (id && span && !payload) return <p>正在读取请求…</p>;
  step = { ...step, ...payload };
  const params =
    step.request_params && typeof step.request_params === "object" && !Array.isArray(step.request_params)
      ? (step.request_params as Record<string, unknown>)
      : {};
  const input = step.input_messages;
  const { recent, history, note } = requestInput(input);
  return (
    <>
      {note && <p className="audit-insp-note">{note}。</p>}
      {recent.map((message, i) => <MessageParts key={i} message={message} request />)}
      {history.length > 0 && (
        <Fold title={`${note ? "此前记录" : "历史消息"} · ${history.length}`}>
          {history.map((message, i) => <MessageParts key={i} message={message} request />)}
        </Fold>
      )}
      {input != null && !Array.isArray(input) && (
        <Section title="输入记录"><JsonBlock value={input} maxHeight={BLOCK_MAX_HEIGHT} /></Section>
      )}
      {step.system_instructions != null && (
        <Fold title="系统指令">
          <JsonBlock value={step.system_instructions} maxHeight={BLOCK_MAX_HEIGHT} />
        </Fold>
      )}
      {step.tools != null && (
        <Fold title="工具定义">
          <JsonBlock value={step.tools} maxHeight={BLOCK_MAX_HEIGHT} />
        </Fold>
      )}
      <Section title="请求参数">
        <JsonBlock value={{ model: step.model, provider: step.provider, ...params }} maxHeight={BLOCK_MAX_HEIGHT} />
      </Section>
    </>
  );
}

function ResponseTab({ step, turn }: { step: TrajectoryStep; turn: TrajectoryTurn | null }) {
  const calls = (step.tool_names ?? []).map(name => ({ type: "tool_call", name }));
  const usage = step.tokens
    ? {
        input_tokens: step.tokens.in,
        output_tokens: step.tokens.out,
        reasoning_tokens: step.tokens.reasoning,
        cache_read_tokens: step.tokens.cache_read_tokens,
        cache_write_tokens: step.tokens.cache_write_tokens,
      }
    : null;
  // span 没有 gen_ai.output.messages 时不编一份顶着这个标题：要么明确说没有，
  // 要么把推断出来的东西标成推断。文本兜底也只取本次调用窗口内的 answer，
  // 不把整轮的回答都塞进最后一次调用的响应里。
  const inferred = calls.length
    ? [{ role: "assistant", parts: calls }]
    : [
        {
          role: "assistant",
          parts: [
            {
              type: "text",
              content: (turn?.steps ?? [])
                .filter(
                  (s) =>
                    s.kind === "answer" &&
                    s.t0 >= step.t0 &&
                    s.t0 < nextModelT0(turn, step),
                )
                .map((s) => s.text ?? "")
                .join(""),
            },
          ],
        },
      ];
  return (
    <>
      {Array.isArray(step.output_messages) ? (
        step.output_messages.map((message, i) => <MessageParts key={i} message={message} />)
      ) : step.output_messages != null ? (
        <Section title="输出消息">
          <JsonBlock value={step.output_messages} maxHeight={BLOCK_MAX_HEIGHT} />
        </Section>
      ) : (
        <Section title="推断输出">
          <JsonBlock value={inferred} maxHeight={BLOCK_MAX_HEIGHT} />
          <p className="audit-insp-note">
            未记录响应正文，以上内容按本轮步骤推断。
          </p>
        </Section>
      )}
      <Section title="响应信息">
        <JsonBlock
          value={{
            id: step.response_id ?? null,
            finish_reasons: step.finish ? [step.finish] : [],
            usage,
          }}
          maxHeight={BLOCK_MAX_HEIGHT}
        />
      </Section>
    </>
  );
}

function ModelResult({ step }: { step: TrajectoryStep }) {
  return <Section title="模型输入中的结果">
    {step.model_source === "chat" ? <JsonBlock value={step.model_result} maxHeight={BLOCK_MAX_HEIGHT} />
      : <p>{step.model_source === "ambiguous" ? "调用 ID 缺失或重复，无法关联" :
        step.status === "running" ? "运行中…" : step.result != null ? "已生成，未确认送入模型" : "未记录模型输入"}</p>}
  </Section>;
}

function TabBody({
  tab,
  step,
  turn,
  session,
}: {
  tab: InspectorTabId;
  step: TrajectoryStep;
  turn: TrajectoryTurn | null;
  session: SessionSummary | null;
}) {
  switch (tab) {
    case "sum":
      return <Overview step={step} turn={turn} session={session} />;
    case "args":
      return (
        <Section title="调用参数">
          <JsonBlock value={step.args ?? {}} maxHeight={BLOCK_MAX_HEIGHT} />
        </Section>
      );
    case "res":
      if (step.kind === "tool") return <ModelResult step={step} />;
      return (
        <Section title="工具结果">
          {step.status === "running" ? (
            <p className="audit-insp-note">运行中…</p>
          ) : (
            <JsonBlock value={step.result} maxHeight={BLOCK_MAX_HEIGHT} />
          )}
        </Section>
      );
    case "req":
      return <RequestTab step={step} turn={turn} />;
    case "resp":
      return <ResponseTab step={step} turn={turn} />;
    case "text":
      return <div className="audit-prose">{step.kind === "remind" ? reminderText(step.text ?? "") : step.text}</div>;
    case "stack":
      return <pre className="audit-insp-stack">{step.stack ?? DASH}</pre>;
    case "raw": {
      const raw = rawStep(step);
      return (
        <div className="audit-insp-raw">
          <div className="audit-insp-raw-bar">
            <CopyButton text={prettyJson(raw)} />
          </div>
          <JsonBlock value={raw} maxHeight={BLOCK_MAX_HEIGHT} />
        </div>
      );
    }
  }
}

function CloseIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true" focusable="false">
      <path
        d="M3 3l8 8M11 3l-8 8"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
        fill="none"
      />
    </svg>
  );
}

/**
 * 右侧步骤详情抽屉。
 *
 * 永远是覆盖层（`position: fixed` + translateX 滑入），不再是常驻列：
 *
 * - 宽屏（`scrim=false`）：浮动抽屉，**没有遮罩**，账本仍在它背后可见可点——
 *   浏览整条轨迹的同时瞄一眼详情。
 * - 窄屏（`scrim=true`）：带遮罩并阻断背后的点击。
 *
 * 面板始终挂载（靠 `visibility` 与 `is-open` 控制）：关闭时保留上一条步骤的内容，
 * 滑出过程不闪空态，也不需要 JS 计时器。没有选中步骤时里面渲染 `null`——
 * 不再有「点账本里的任意一行…」的常驻空态。
 *
 * Esc 关闭由宿主（App）统一处理：面板内的 keydown 会冒泡到 window，宿主监听即可。
 */
export function Inspector({
  step,
  turn,
  session,
  turns,
  onReveal,
  onContext,
  onClose,
  scrim = false,
  resize,
  className,
}: InspectorProps) {
  // 同 kind 换行保留 tab；换 kind 回到「概览」。
  const [tab, setTab] = useState<{ kind: StepKind; id: InspectorTabId }>({
    kind: "user",
    id: "sum",
  });

  // 关闭后继续渲染上一条内容，滑出过程不闪空态。
  const last = useRef<{
    step: TrajectoryStep | null;
    turn: TrajectoryTurn | null;
    session: SessionSummary | null;
  }>({ step: null, turn: null, session: null });
  if (step) last.current = { step, turn, session };

  const shown = step ?? last.current.step;
  const shownTurn = step ? turn : last.current.turn;
  const shownSession = step ? session : last.current.session;

  const tabs = shown ? tabsFor(shown.kind) : [];
  const activeTab: InspectorTabId =
    shown && tab.kind === shown.kind && tabs.some((t) => t.id === tab.id) ? tab.id : "sum";
  const open = step !== null;
  const next = step?.kind === "error" && turns && turn ? nextRequest(turns, turn) : null;

  const rootClass = [
    "audit-insp",
    "audit-insp--overlay",
    scrim ? "audit-insp--narrow" : "audit-insp--float",
    open ? "is-open" : "",
    className ?? "",
  ]
    .filter(Boolean)
    .join(" ");

  const panelId = "audit-insp-panel";

  return (
    <>
      {scrim ? (
        <div
          className={`audit-insp-scrim${open ? " is-open" : ""}`}
          onClick={onClose}
          aria-hidden="true"
        />
      ) : null}
      <aside className={rootClass} aria-label="步骤详情" aria-hidden={!open}>
        {resize ? (
          <ResizeHandle
            label="详情抽屉宽度"
            panel="right"
            value={resize.value}
            min={resize.min}
            max={resize.max}
            defaultValue={resize.defaultValue}
            onChange={resize.onChange}
            onCommit={resize.onCommit}
          />
        ) : null}
        {shown ? (
          <>
            <header className="audit-insp-head">
              <KindTag kind={shown.kind} pulsing={shown.status === "running"} />
              <span className="audit-insp-title" title={titleOf(shown)}>
                {titleOf(shown)}
              </span>
              <button
                type="button"
                className="audit-insp-close"
                aria-label="关闭"
                title="关闭（Esc）"
                onClick={onClose}
              >
                <CloseIcon />
              </button>
            </header>
            <InspectorTabs
              tabs={tabs}
              active={activeTab}
              panelId={panelId}
              onSelect={(id) => setTab({ kind: shown.kind, id })}
            />
            <div
              key={shown.id + activeTab}
              className="audit-insp-body"
              role="tabpanel"
              id={panelId}
              aria-labelledby={`${panelId}-tab-${activeTab}`}
            >
              {/* 抽屉内部切换（换行 / 换 tab）**不做任何动画**：内容里有语法着色的
                  JSON，淡入会让高亮闪一下。只有抽屉自身的开合做位移。 */}
              {onContext && shownTurn && (activeTab === "sum" || activeTab === "res") &&
                shownTurn.steps.filter(s => s.kind === "model" && s.span_id && !s.auxiliary).map((s, i) =>
                  s.span_id && (shown.id === s.id || shown.model_spans?.includes(s.span_id)) &&
                  <button className="audit-btn audit-btn--on" key={s.id} onClick={() => onContext(s.span_id!)}>
                    查看模型请求 {i + 1} →
                  </button>)}
              <TabBody
                tab={activeTab}
                step={shown}
                turn={shownTurn}
                session={shownSession}
              />
              {next && onReveal && activeTab === "sum" && (
                <div className="audit-insp-next">
                  {next.id ? (
                    <button
                      type="button"
                      className="audit-btn audit-btn--on"
                      onClick={() => {
                        setTab({ kind: "model", id: "req" });
                        onReveal(next.id);
                      }}
                    >
                      查看下一轮首次模型请求 →
                    </button>
                  ) : <p className="audit-insp-note">{next.note}</p>}
                </div>
              )}
            </div>
          </>
        ) : null}
      </aside>
    </>
  );
}
