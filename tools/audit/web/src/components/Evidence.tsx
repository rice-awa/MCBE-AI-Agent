import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { api, type ModelContext } from "../api";
import type { TrajectoryStep, TrajectoryTurn } from "../types";
import { mainContext, focusGroup, focusInstruction, groupChanges, groupParts, outputState, selectModel, type ContextTarget } from "../context";
import { useModelRecord } from "../hooks/useModelRecord";
import { Definition, Fold, Part } from "./ContextParts";
import { fmtClock } from "../format";
import { callPoints, exact } from "../usage";
import { inputLabel, modelName } from "./ModelInput";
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
    {step.result == null ? "无回执" : <JsonBlock value={step.result} />}
  </div>;
}

function Changes({ data }: { data: ModelContext }) {
  return Object.entries(sections).map(([field, name]) => {
    const missing = data.missing[field] || (data.previous_missing?.[field] && `上次${data.previous_missing[field]}`);
    const changes = data.changes?.[field];
    if (missing || !changes) return <p key={field}>{name} · {missing || "无法对比"}</p>;
    if (!changes.length) return <p key={field}>{name} · 无变化</p>;
    const groups = groupChanges(changes);
    return <Fold key={field} expanded={field === "messages"} title={`${name} · ${groups.length} 处变化${changes.length !== groups.length ? `（${changes.length} 条原始差异）` : ""}`}>
      {groups.map((group, i) => <div key={i}>
        {group[0].op === "replace" && <strong>替换</strong>}
        {(["old", "new"] as const).map(side => {
          const rows = group.flatMap(change => change[side] ?? []);
          if (!rows.length) return null;
          return <div key={side} className={side === "new" ? "audit-added" : "audit-removed"}>
            {side === "new" ? "+ 新增" : "− 删除"}
            {field === "messages" ? groupParts(rows).map((item, j) => <Part key={j} group={item} />)
              : <Definition row={rows[0]} tool={field === "tools"} />}
          </div>;
        })}
      </div>)}
    </Fold>;
  });
}

function Input({ data, target, model }: { data: ModelContext; target: ContextTarget; model: TrajectoryStep }) {
  const { values, turn_start: start, missing } = data;
  const groups = groupParts(values.messages ?? []);
  const focus = focusGroup(groups, target);
  const instruction = focusInstruction(values.instructions, target);
  const known = start != null && start >= 0 && !model.auxiliary;
  const boundary = known ? groups.findIndex(g => g.parts[0].message! >= start) : 0;
  const split = boundary === -1 ? groups.length : boundary;
  const history = groups.slice(0, split);
  const count = new Set(history.map(g => g.parts[0].message)).size;
  const rows = (items: typeof groups) => items.map(group => {
    const { message, part } = group.parts[0];
    return <Part key={`${message}:${part}`} group={group} target={focus === group}
      legacyAbort={message != null && model.legacy_abort_parts?.[message] === part} />;
  });
  return <>
    {(["instructions", "tools"] as const).map(field => {
      const items = values[field] ?? [];
      if (missing[field]) return <p key={field}>{sections[field]} · {missing[field]}</p>;
      return <Fold key={field} title={`${sections[field]} · ${items.length}`} expanded={field === "instructions" && !!instruction}>
        {items.map((item, i) => <Definition key={i} row={item} index={i} tool={field === "tools"} target={item === instruction} />)}
      </Fold>;
    })}
    {count > 0 && <Fold title={`历史消息 · ${count}`} expanded={!!focus && history.includes(focus)}>
      {rows(history)}
    </Fold>}
    <h3>{known ? "本轮输入" : "输入消息"}</h3>
    {(target.injection || target.call) && !focus && !instruction && <p>这次输入中未能定位目标片段。</p>}
    {missing.messages ? <p>{missing.messages}</p> : split === groups.length ? <p>无可见消息</p> : rows(groups.slice(split))}
  </>;
}

function ModelRecord({ turn, model, target, previous, diff }: {
  turn: TrajectoryTurn; model: TrajectoryStep; target: ContextTarget; previous?: string | null; diff: boolean;
}) {
  const { data, failed } = useModelRecord(api.context, turn, model, previous);
  const root = useRef<HTMLDivElement>(null);
  const positioned = useRef(false);
  const compare = diff && !!previous && data?.previous === previous;
  const output = groupParts(data?.output ?? []);
  const state = outputState(model, turn, data?.missing.output ?? (!output.length ? "未记录输出" : undefined));
  // 首次加载才移动视口；同 span 补齐终态、重连及差异切换不打断阅读。
  useLayoutEffect(() => {
    if (!root.current || positioned.current || !data) return;
    const fragment = root.current.querySelector<HTMLElement>(".audit-part--target");
    const result = root.current.querySelector<HTMLElement>(".audit-output");
    if (target.injection || target.call) {
      if (!fragment) return;
      fragment.scrollIntoView({ block: fragment.offsetHeight > root.current.parentElement!.clientHeight ? "start" : "center" });
    } else {
      const viewport = root.current.parentElement!;
      if (result && result.getBoundingClientRect().bottom > viewport.getBoundingClientRect().bottom) {
        result.scrollIntoView({ block: result.offsetHeight > viewport.clientHeight * 0.8 ? "start" : "end" });
      }
    }
    positioned.current = true;
  }, [data, target]);
  if (failed) return <p>读取模型上下文失败，请刷新本轮。</p>;
  if (!data) return <p>正在读取模型上下文…</p>;
  return <div ref={root} className="audit-record">
    <div className="audit-origin">框架观测 · {model.span_id}{compare && ` ← ${data.previous}`}</div>
    {diff && !compare && <p>无法确认相邻主请求，以下为完整上下文。</p>}
    {compare ? <Changes data={data} /> : <Input data={data} target={target} model={model} />}
    <section className="audit-output" aria-label="本次模型输出">
      <h3>本次模型输出</h3>
      <div role="status" className={model.status === "error" ? "audit-output-error" : "audit-origin"}>{state}</div>
      {output.map((group, i) => <Part key={i} group={group} />)}
    </section>
  </div>;
}

interface Props {
  turns: TrajectoryTurn[];
  view: EvidenceView;
  target: ContextTarget;
  onView: (view: EvidenceView, target: ContextTarget) => void;
  onReveal: (id: string) => void;
}

function ContextTrend({ turns, model, onView }: Pick<Props, "turns" | "onView"> & { model?: TrajectoryStep }) {
  const calls = useMemo(() => callPoints(turns), [turns]);
  const { trend, latest, peak } = useMemo(() => mainContext(turns, calls), [turns, calls]);
  const selected = calls.find(p => p.step === model);
  const max = trend.reduce((n, p) => Math.max(n, p.call?.input_tokens ?? 0), 1);
  const x = (i: number) => (i + .5) / trend.length * 100;
  const y = (n: number) => 95 - n / max * 90;
  const path = trend.map(({ call }, i) => {
    if (call?.input_tokens == null) return "";
    const move = trend[i - 1]?.call?.input_tokens == null;
    return `${move ? "M" : "L"}${x(i)},${y(call.input_tokens)}`;
  }).join(" ");
  return <section className="audit-context-trend" aria-label="主模型输入趋势">
    <div>
      <strong>{selected?.step.auxiliary ? "辅助调用" : "选中调用"} {selected?.label} · 输入 {inputLabel(selected)}</strong>
      <span>主模型输入趋势</span>
      {latest && peak != null && <span>{modelName(latest)} · 会话单次峰值 {exact(peak)} Token</span>}
    </div>
    {trend.length > 0 && <div className="audit-context-chart">
      <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        <path d={path} fill="none" stroke="currentColor" strokeWidth="2" vectorEffect="non-scaling-stroke" />
      </svg>
      {trend.map(({ call, switched }, i) => {
        if (!call) return <span key={i} title="明细不可用" />;
        const events = [call.compressed && "压缩后", switched && "切换模型"].filter(Boolean).join(" · ");
        const label = [call.label, events, modelName(call), inputLabel(call), fmtClock(call.step.t1)].filter(Boolean).join(" · ");
        return <button key={call.step.id} title={label} aria-label={label} aria-pressed={selected === call}
          disabled={!call.step.span_id} onClick={() => onView("context", { request: call.requestId, span: call.step.span_id! })}>
          {call.input_tokens != null && <i style={{ top: `${y(call.input_tokens)}%` }} />}
          {events && <small>{call.compressed && "◆"}{switched && "▲"}</small>}
        </button>;
      })}
    </div>}
    {trend.some(p => p.call?.compressed || p.switched) && <div className="audit-context-events">
      {trend.some(p => p.call?.compressed) && <span>◆ 压缩后</span>}
      {trend.some(p => p.switched) && <span>▲ 切换模型</span>}
    </div>}
  </section>;
}

export function Evidence({ turns, view, target, onView, onReveal }: Props) {
  const [diff, setDiff] = useState(false);
  const content = useRef<HTMLDivElement>(null);
  const { turn, models, model, previous } = selectModel(turns, target);
  const comparing = !!previous && diff && !target.injection && !target.call;
  if (!turn) return null;
  const request = turn.request_id;
  const changeMode = (enabled: boolean) => {
    setDiff(enabled);
    onView("context", { request, span: model?.span_id ?? undefined });
  };
  return <>
    <nav className="audit-views" aria-label="审计视图">
      {([['trajectory', '对话轨迹'], ['context', '模型上下文'], ['internal', '内部事件']] as const)
        .map(([key, label]) => <button key={key} aria-pressed={key === view}
          onClick={() => onView(key, target)}>{label}</button>)}
    </nav>
    {view !== "trajectory" && <div className="audit-evidence">
      <div className="audit-evidence-controls">
        <select aria-label="轮次" value={request} onChange={e => onView(view, { request: e.target.value })}>
          {turns.map((t, i) => <option key={t.request_id} value={t.request_id}>第 {i + 1} 轮 · {fmtClock(t.started_at)}</option>)}
        </select>
        {view === "context" && models.length > 0 && <>
          <select aria-label="模型请求" value={model?.span_id ?? ""} onChange={e => onView(view, { request, span: e.target.value })}>
            {!model && <option disabled value="">请求未定位</option>}
            {models.map((m, i) => <option key={m.id} value={m.span_id ?? ""}>
              {m.auxiliary ? "辅助请求" : "模型请求"} {i + 1} / {models.length} · {fmtClock(m.t0)}
            </option>)}
          </select>
          {model && <>
            <div className="audit-read-mode">
              <button className="audit-btn" aria-pressed={!comparing} onClick={() => changeMode(false)}>完整上下文</button>
              <button className="audit-btn" aria-pressed={comparing} disabled={!previous} onClick={() => changeMode(true)}>与上次对比</button>
            </div>
            <button className="audit-jump" onClick={() => content.current?.querySelector(".audit-output")?.scrollIntoView()}>本次输出 ↓</button>
            <button className="audit-jump" onClick={() => onReveal(model.id)}>定位到对话轨迹 →</button>
          </>}
        </>}
      </div>
      {view === "context" && <ContextTrend turns={turns} model={model} onView={onView} />}
      <div className="audit-evidence-content" ref={content} key={`${view}:${request}:${model?.id}`}>
        {view === "context" ? model?.span_id ?
          <ModelRecord turn={turn} model={model} target={target} previous={previous} diff={comparing} />
          : <p>{target.span ? "未定位到指定的模型请求" : turn.status === "running" ? "运行中，尚未采集模型请求" : "未记录模型请求"}</p> : <>
          <p>请求 {request} · Trace {turn.trace_id || "未记录"}</p>
          {turn.steps.filter(s => !["user", "answer", "think", "remind"].includes(s.kind)).map(s =>
            <Fold key={s.id} title={<>{fmtClock(s.t0, true)} · {s.tool ?? s.model ?? s.code ?? s.kind} · {s.status}
                {s.t1 != null && ` · ${Math.max(0, (s.t1 - s.t0) * 1000).toFixed(2)} ms`}</>}>
              <button className="audit-btn" onClick={() => onReveal(s.id)}>定位到对话轨迹 →</button>
              {s.kind === "tool" ? <><h3>调用参数</h3><JsonBlock value={s.args} />
                <h3>内部执行详情</h3><Execution step={s} />
                {s.model_source === "chat" && <><h3>首次观测到的模型结果</h3><JsonBlock value={s.model_result} /></>}
              </> : <JsonBlock value={s} />}
            </Fold>)}
        </>}
      </div>
    </div>}
  </>;
}
