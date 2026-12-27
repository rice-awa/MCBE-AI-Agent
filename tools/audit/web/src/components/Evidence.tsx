import { useEffect, useState } from "react";
import { api, type ContextPart, type ModelContext } from "../api";
import type { TrajectoryStep, TrajectoryTurn } from "../types";
import { fmtClock } from "../format";
import { JsonBlock } from "./atoms";
import "../styles/evidence.css";

export type EvidenceView = "trajectory" | "context" | "internal";
const sections = { instructions: "系统指令", tools: "工具定义", messages: "输入消息" };
const phases: Record<string, string> = {
  announce: "调用提示", intent: "记录意图", command_setup: "命令准备", tool_return: "工具处理",
  receipt: "记录回执", notify: "状态通知", finish: "返回处理",
  typecheck_ms: "静态检查", compile_ms: "编译", queue_ms: "Addon 排队",
  execution_ms: "Addon 执行", round_trip_ms: "往返", transport_estimate_ms: "传输估算",
  lock_wait: "本轮操作串行等待", cancel_ms: "取消", preflight: "预检", gateway: "网关调用", dispatch: "等待调度",
};

export function Execution({ step }: { step: TrajectoryStep }) {
  const raw = step.result as Record<string, unknown> | undefined;
  const timing = { ...step.timings_ms };
  for (const source of [raw, raw?.data]) {
    if (!source || typeof source !== "object") continue;
    for (const [key, value] of Object.entries(source)) {
      if (key in phases && typeof value === "number") timing[key] = value;
    }
  }
  const script = ["execute_js", "run_workspace", "subscribe_js", "put_js_deployment"].includes(step.tool ?? "");
  const data = raw?.data as Record<string, unknown> | undefined;
  const oldGuard = (raw?.remote_receipt === true || data?.remote_receipt === true) &&
    (raw?.reason ?? data?.reason) === "GUARD_REJECTED" && [raw?.message, data?.message].some(
      message => typeof message === "string" && message.includes("use for...of/for...in or ctx.repeat"),
    );
  return <div className="audit-execution">
    <div>Span {step.span_id ?? "未记录"} {step.call_id && ` · 调用 ${step.call_id}`}</div>
    <dl>{Object.entries(timing).map(([key, ms]) => <div key={key}>
      <dt>{phases[key] ?? key}</dt><dd>{Number(ms.toFixed(2))} ms</dd>
    </div>)}</dl>
    {script && step.bridge_ready && <p>MCBEWS 传输协议：{step.bridge_ready.version} · 协商特性：
      {step.bridge_ready.features.join("、") || "无"}</p>}
    {script && <p>Addon 构建、Guard 版本、脚本能力：未知（本次请求未记录）。</p>}
    {script && oldGuard && <p className="audit-guard">远端拒绝文案与当前规则不同。此分支已在 93cc9c7 移除；请核对世界启用的双包和加载日志，不能据此确定安装版本。</p>}
    {step.result == null ? "未记录原始回执" : <JsonBlock value={step.result} />}
  </div>;
}

function Part({ row }: { row: ContextPart }) {
  const value = row.value as { type?: string; name?: string; content?: unknown } | null;
  const label = value?.type === "compaction" ? "压缩摘要" : row.role === "system" ? "系统提醒" : value?.type;
  return <div className="audit-part">
    <strong>{row.role && `${(row.message ?? 0) + 1}.${(row.part ?? 0) + 1} · ${row.role} / `}
      {label} {value?.name}</strong>
    {value?.type === "text" && typeof value.content === "string" && Object.keys(value).length === 2
      ? <pre>{value.content}</pre> : <JsonBlock value={row.value} />}
  </div>;
}

function Input({ id, span, diff }: { id: string; span: string; diff: boolean }) {
  const [data, setData] = useState<ModelContext>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    api.context(id, span, controller.signal).then(setData).catch(() => {
      if (!controller.signal.aborted) setFailed(true);
    });
    return () => controller.abort();
  }, [id, span]);
  if (failed) return <p>读取失败，请刷新本轮。</p>;
  if (!data) return <p>正在读取模型输入…</p>;
  const compare = diff && data.previous;
  return <>
    <p>框架观测输入 · {span}{compare && ` ← ${data.previous}`}</p>
    {Object.entries(sections).map(([field, name]) => {
      const missing = data.missing[field] || (compare && data.previous_missing?.[field]);
      const items = data.values[field] ?? [];
      const changes = data.changes?.[field] ?? [];
      if (missing) return <p key={field}>{name} · {compare && !data.missing[field] && "上次"}{missing}</p>;
      if (compare) return <section key={field}>
        <h3>{name} · {changes.length ? `${changes.length} 处变化` : "无变化"}</h3>
        {changes.map(({ op, old, new: after }, i) => <div key={i}>
          {op === "replace" && <strong>替换</strong>}
          {old && <div className="audit-removed">− 删除<Part row={old} /></div>}
          {after && <div className="audit-added">+ 新增<Part row={after} /></div>}
        </div>)}
      </section>;
      return <details key={field} open={field === "messages"}>
        <summary>{name} · {items.length}</summary>
        {items.map((row, i) => <Part key={i} row={row} />)}
      </details>;
    })}
  </>;
}

interface Props {
  turns: TrajectoryTurn[];
  view: EvidenceView;
  request?: string;
  span?: string;
  onView: (view: EvidenceView, request?: string, span?: string) => void;
  onReveal: (id: string) => void;
}

export function Evidence({ turns, view, request, span, onView, onReveal }: Props) {
  const [diff, setDiff] = useState(false);
  const turn = turns.find(t => t.request_id === request) ?? turns.at(-1);
  if (!turn) return null;
  const models = turn.steps.filter(s => s.kind === "model" && s.span_id);
  const main = models.filter(s => !s.auxiliary);
  const model = models.find(s => s.span_id === span) ?? main[0] ?? models[0];
  const canDiff = main.indexOf(model) > 0;
  return <>
    <nav className="audit-views" aria-label="审计视图">
      {([['trajectory', '对话轨迹'], ['context', '模型上下文'], ['internal', '内部事件']] as const)
        .map(([key, label]) => <button key={key} aria-pressed={key === view}
          onClick={() => onView(key, turn.request_id, span)}>{label}</button>)}
    </nav>
    {view !== "trajectory" && <div className="audit-evidence">
      <div className="audit-evidence-controls">
        <select aria-label="轮次" value={turn.request_id} onChange={e => onView(view, e.target.value)}>
          {turns.map((t, i) => <option key={t.request_id} value={t.request_id}>第 {i + 1} 轮 · {fmtClock(t.started_at)}</option>)}
        </select>
        {view === "context" && model && <>
          <select aria-label="模型请求" value={model.span_id ?? ""} onChange={e => onView(view, turn.request_id, e.target.value)}>
            {models.map(m => <option key={m.id} value={m.span_id ?? ""}>
              {m.auxiliary ? "压缩请求" : `模型请求 ${main.indexOf(m) + 1} / ${main.length}`} · {fmtClock(m.t0)}
            </option>)}
          </select>
          <button className="audit-btn" aria-pressed={!canDiff || !diff} onClick={() => setDiff(false)}>完整输入</button>
          <button className="audit-btn" aria-pressed={canDiff && diff} disabled={!canDiff} onClick={() => setDiff(true)}>与上次对比</button>
        </>}
      </div>
      <div className="audit-evidence-content" key={turn.request_id + model?.id}>
        {view === "context" ? model?.span_id ? <>
          <button className="audit-btn" onClick={() => onReveal(model.id)}>定位到对话轨迹 →</button>
          <Input key={models.map(s => s.span_id).join(":")} id={turn.request_id} span={model.span_id} diff={canDiff && diff} />
        </> : <p>{turn.status === "running" ? "运行中，尚未采集模型输入" : "未记录模型输入"}</p> : <>
          <p>请求 {turn.request_id} · Trace {turn.trace_id || "未记录"}</p>
          {turn.steps.filter(s => !["user", "answer", "think", "remind"].includes(s.kind)).map(s =>
            <details key={s.id}>
              <summary>{fmtClock(s.t0, true)} · {s.tool ?? s.model ?? s.code ?? s.kind} · {s.status}
                {s.t1 != null && ` · ${Math.max(0, (s.t1 - s.t0) * 1000).toFixed(2)} ms`}</summary>
              <button className="audit-btn" onClick={() => onReveal(s.id)}>定位到对话轨迹 →</button>
              {s.kind === "tool" ? <><h3>调用参数</h3><JsonBlock value={s.args} />
                <h3>内部执行详情</h3><Execution step={s} />
                {s.model_source === "chat" && <><h3>首次观测到的模型结果</h3><JsonBlock value={s.model_result} /></>}
              </> : <JsonBlock value={s} />}
            </details>)}
        </>}
      </div>
    </div>}
  </>;
}
