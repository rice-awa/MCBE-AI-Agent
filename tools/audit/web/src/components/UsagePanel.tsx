import { ArrowDownOutlined, ArrowUpOutlined, DatabaseOutlined, InfoCircleOutlined, RightOutlined } from "@ant-design/icons";
import { useEffect, useMemo, useState } from "react";
import { api, type Ranking, type TokenPair, type UsageResponse } from "../api";
import { fmtTokens } from "../format";
import { sessionStats, turnStats } from "../stats";
import type { LoadStatus } from "../store";
import type { TrajectoryTurn } from "../types";
import { breakdown, cacheStats, callPoints, dollars, exact, metric, fmtRate, timeline, total, windowFor, type Bucket, type Point } from "../usage";
import { ModelInput } from "./ModelInput";
import { UsageTrend } from "./UsageTrend";
import "../styles/usage.css";

interface Props {
  target: { player: string; conversation: string } | null;
  turns: TrajectoryTurn[];
  status: LoadStatus;
  revision: number;
  onGlobal: () => void;
  onReturn: () => void;
  onOpen: (player: string, conversation: string, id?: string) => void;
}

function Sparkline({ values, color }: { values: number[]; color: string }) {
  const max = values.reduce((a, b) => Math.max(a, b), 0);
  if (!max || values.length < 2) return null;
  const path = values.map((value, i) => `${i * 100 / (values.length - 1)},${30 - value / max * 28}`).join(" ");
  return <svg className={`usage-spark ink-${color}`} viewBox="0 0 100 32" aria-hidden="true" preserveAspectRatio="none">
    <polygon points={`0,30 ${path} 100,30`} fill="currentColor" opacity=".1" />
    <polyline points={path} fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
  </svg>;
}

function Overview({ data, points }: {
  data: TokenPair & Pick<UsageResponse, "reasoning_tokens" | "cost">; points: Point[];
}) {
  const sum = total(data);
  const { read, write, miss, rate } = cacheStats(data);
  return <div className="usage-overview">
    <section className="usage-card usage-summary">
      <div>
        <h2><DatabaseOutlined />累计 Token</h2>
        <strong>{exact(sum)}</strong>
        <span>{data.cost == null ? "累计费用未报告" : `累计费用（已报告） ${dollars(data.cost)}`}</span>
      </div>
      <div>
        <h2><ArrowDownOutlined className="ink-in" />累计输入（含缓存）</h2>
        <div className="usage-value">
          <strong>{exact(data.input_tokens)}</strong>
          <Sparkline values={points.map(p => p.input_tokens)} color="in" />
        </div>
        <span>占总量 {fmtRate(sum ? data.input_tokens / sum * 100 : null)}</span>
      </div>
      <div>
        <h2><ArrowUpOutlined className="ink-out" />累计输出</h2>
        <div className="usage-value">
          <strong>{exact(data.output_tokens)}</strong>
          <Sparkline values={points.map(p => p.output_tokens)} color="out" />
        </div>
        {data.reasoning_tokens != null ? <span title={exact(data.reasoning_tokens)}>含推理 {fmtTokens(data.reasoning_tokens)}</span>
          : <span>占总量 {fmtRate(sum ? data.output_tokens / sum * 100 : null)}</span>}
      </div>
    </section>
    <section className="usage-card usage-cache">
      <div className="usage-ring" style={{ background: `conic-gradient(var(--usage-rate) ${rate ?? 0}%, var(--surface-3) 0)` }}>
        <strong>{fmtRate(rate)}</strong>
      </div>
      <div>
        <h2 title="缓存读取 ÷ 全部输入，未报告缓存按 0 计算">缓存命中率 <InfoCircleOutlined /></h2>
        <div><span>缓存读取</span><b>{metric(read)}</b></div>
        <div><span>未命中输入</span><b>{miss == null ? "—" : exact(miss)}</b></div>
        <div><span>缓存写入</span><b>{metric(write)}</b></div>
      </div>
    </section>
  </div>;
}

function Ranks({ title, rows }: { title: string; rows: Ranking[] }) {
  const peak = rows.length ? total(rows[0]) : 0;
  return <section className="usage-card">
    <header className="usage-rank"><h2>{title}</h2><span>总量</span><span>命中率</span></header>
    {rows.slice(0, 5).map(row => <div className="usage-rank" key={row.name} title={breakdown(row)}>
      <span className="usage-clip" title={row.name}>{row.name}</span>
      <span className="usage-meter">
        <span style={{ width: row.input_tokens / (peak || 1) * 100 + "%" }} />
        <span style={{ width: row.output_tokens / (peak || 1) * 100 + "%" }} />
      </span>
      <b>{fmtTokens(total(row))}</b><b className="ink-rate">{fmtRate(cacheStats(row).rate)}</b>
    </div>)}
    {!rows.length && <div className="usage-empty">暂无记录</div>}
  </section>;
}

const columns = ["输入", "输出", "缓存读取", "缓存写入", "命中率", "总量"];

function UsageRows({ title, column, rows, onOpen }: {
  title: string; column: string;
  rows: (TokenPair & { key: string; name: string })[];
  onOpen: (index: number) => void;
}) {
  return <section className="usage-card usage-list">
    <h2>{title}</h2>
    <div className="usage-row"><span>{column}</span>{columns.map(label => <span key={label}>{label}</span>)}</div>
    {rows.map((row, i) => {
      const { read, write, rate } = cacheStats(row);
      return <button key={row.key} className="usage-row" onClick={() => onOpen(i)} title={breakdown(row)}>
        <span className="usage-clip" title={row.name}>{row.name}</span>
        {[row.input_tokens, row.output_tokens, read, write].map((n, j) =>
          <span key={columns[j]} data-label={columns[j]}>{n == null ? "—" : exact(n)}</span>)}
        <b data-label="命中率" className="ink-rate">{fmtRate(rate)}</b>
        <b data-label="总量">{exact(total(row))}</b><RightOutlined />
      </button>;
    })}
    {!rows.length && <div className="usage-empty">暂无记录</div>}
  </section>;
}

function SessionUsage({ turns, status, target, onGlobal, onReturn, onOpen }: Props) {
  const stats = useMemo(() => sessionStats(turns), [turns]);
  const calls = useMemo(() => callPoints(turns), [turns]);
  const [byCall, setByCall] = useState(false);
  const showCalls = byCall && calls.length > 0;
  if (!target) return null;
  const openTurn = (id: string) => onOpen(target.player, target.conversation, id);
  const points = turns.map((turn, i) => {
    const { cache, modelCalls, cost, trajectoryMissing } = turnStats(turn);
    const count = trajectoryMissing ? "明细不可用" : `${modelCalls} 次调用`;
    const label = `#${i + 1}`;
    const question = turn.steps.find(step => step.kind === "user")?.text ?? "";
    return {
      input_tokens: turn.input_tokens, output_tokens: turn.output_tokens, ...cache,
      key: turn.request_id, cost, label, name: `${label} · ${count}　${question}`,
      detail: `第 ${i + 1} 轮 · ${count}`,
    };
  });
  return <>
    <header>
      <h1>{target.player} / {target.conversation} · 用量统计</h1>
      <button className="audit-btn" onClick={onGlobal}>全局用量</button>
      <button className="audit-btn" onClick={onReturn}>返回会话</button>
    </header>
    {status !== "ready" ? <div className="usage-empty">{status === "error" ? "轨迹载入失败" : "正在载入轨迹…"}</div> : <>
      <div className="usage-context">
        <span>{stats.turnCount} 轮对话 · {stats.trajectoryMissing && "已记录 "}{stats.modelCalls} 次模型调用</span>
        {stats.trajectoryMissing && <span>明细不全，累计输入和输出仍包含缺失轮次</span>}
        <ModelInput turns={turns} calls={calls} />
      </div>
      <Overview points={points} data={{ input_tokens: stats.inputTokens, output_tokens: stats.outputTokens,
        ...stats.cache, reasoning_tokens: stats.reasoningTokens, cost: stats.cost }} />
      <UsageTrend key={showCalls ? "calls" : "turns"} title={showCalls ? "单次调用用量" : "每轮合计用量"}
        points={showCalls ? calls : points} onTurn={i => openTurn(showCalls ? calls[i].requestId : points[i].key)}
        controls={calls.length > 0 && <div className="usage-switch" role="group" aria-label="统计粒度">
          <button aria-pressed={!showCalls} onClick={() => setByCall(false)}>按轮次</button>
          <button aria-pressed={showCalls} onClick={() => setByCall(true)}>按调用</button>
        </div>} />
      <UsageRows title="每轮合计" column="轮次 / 提问" rows={points} onOpen={i => openTurn(points[i].key)} />
    </>}
  </>;
}

function GlobalUsage({ revision, onOpen }: Props) {
  const [days, setDays] = useState(7);
  const [bucket, setBucket] = useState<Bucket>("day");
  const [player, setPlayer] = useState("");
  const [model, setModel] = useState("");
  const [retry, setRetry] = useState(0);
  const [result, setResult] = useState<{ data: UsageResponse; range: ReturnType<typeof windowFor> }>();
  const [filters, setFilters] = useState<UsageResponse["filters"]>({ players: [], models: [] });
  const [error, setError] = useState(false);
  const [loading, setLoading] = useState(false);
  useEffect(() => { setLoading(true); }, [days, bucket, player, model]);
  useEffect(() => {
    const controller = new AbortController();
    const range = windowFor(days, bucket);
    setError(false);
    api.usage({ ...range, player, model }, controller.signal).then(data => {
      if (controller.signal.aborted) return;
      setLoading(false);
      setResult({ data, range });
      setFilters(data.filters);
    }).catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [days, bucket, player, model, revision, retry]);
  const points = useMemo(() => result ? timeline(result.data.series, result.range) : [], [result]);
  const data = result?.data;
  return <>
    <header>
      <h1>用量统计</h1>
      <select aria-label="玩家" value={player} onChange={e => setPlayer(e.target.value)}>
        <option value="">全部玩家</option>
        {filters.players.map(name => <option key={name}>{name}</option>)}
      </select>
      <select aria-label="模型" value={model} onChange={e => setModel(e.target.value)}>
        <option value="">全部模型</option>
        {filters.models.map(name => <option key={name}>{name}</option>)}
      </select>
      <div className="usage-switch" role="group" aria-label="时间范围">
        {[1, 7, 30, 0].map(n => <button key={n} aria-pressed={days === n} onClick={() => {
          if (n === days) return;
          setDays(n);
          setBucket(n === 1 ? "hour" : "day");
        }}>{n === 1 ? "今天" : n ? `近 ${n} 天` : "全部时间"}</button>)}
      </div>
    </header>
    {error ? <div role="alert">用量加载失败　<button className="audit-btn" onClick={() => setRetry(n => n + 1)}>重试</button></div>
    : !data ? <div className="usage-empty">正在加载用量…</div> : <div className="usage-results" aria-busy={loading} inert={loading}>
      <Overview points={points} data={data} />
      <UsageTrend points={points} controls={<div className="usage-switch" role="group" aria-label="时间粒度">
        {(["hour", "day"] as const).map(key =>
          <button key={key} aria-pressed={bucket === key} onClick={() => setBucket(key)}>{key === "hour" ? "按小时" : "按天"}</button>)}
      </div>} />
      <div className="usage-ranks">
        <Ranks rows={data.models} title="模型用量" />
        <Ranks rows={data.players} title="玩家用量" />
      </div>
      <UsageRows title="高消耗会话" column="玩家 / 会话"
        rows={data.sessions.map(row => ({
          ...row, key: JSON.stringify([row.player, row.conversation]), name: row.player + " / " + row.conversation,
        }))}
        onOpen={i => onOpen(data.sessions[i].player, data.sessions[i].conversation)} />
    </div>}
  </>;
}

export function UsagePanel(props: Props) {
  return <main className="usage"><div className="usage-page">
    {props.target ? <SessionUsage {...props} /> : <GlobalUsage {...props} />}
  </div></main>;
}
