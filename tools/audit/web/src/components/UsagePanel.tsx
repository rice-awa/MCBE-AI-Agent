import { useEffect, useMemo, useState, type ReactNode } from "react";
import { api, type Ranking, type TokenPair, type UsageResponse } from "../api";
import { fmtTokens } from "../format";
import { useMediaQuery } from "../hooks/useMediaQuery";
import { sessionStats, turnStats } from "../stats";
import type { LoadStatus } from "../store";
import type { TrajectoryTurn } from "../types";
import { timeline, total, windowFor, type Bucket, type Point } from "../usage";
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

const exact = (n: number) => n.toLocaleString("zh-CN");
const reported = (value?: number | null) => value == null ? "未报告" : exact(value);
const breakdown = (row: TokenPair) =>
  "输入 " + exact(row.input_tokens) + " · 输出 " + exact(row.output_tokens) + " · 合计 " + exact(total(row)) +
  " · 缓存读取 " + reported(row.cache_read_tokens) + " · 缓存写入 " + reported(row.cache_write_tokens);

function Overview({ data }: { data: TokenPair & Pick<UsageResponse, "reasoning_tokens" | "cost"> }) {
  const sum = total(data);
  const input = sum ? Math.round(data.input_tokens / sum * 1000) / 10 : 0;
  return <section className="usage-card">
    <div className="usage-metrics">
      <div>Token 总量<strong title={exact(sum)}>{fmtTokens(sum)}</strong></div>
      <div><i />输入 {sum > 0 && <small>{input}%</small>}<strong title={exact(data.input_tokens)}>{fmtTokens(data.input_tokens)}</strong></div>
      <div><i className="out" />输出 {sum > 0 && <small>{+(100 - input).toFixed(1)}%</small>}<strong title={exact(data.output_tokens)}>{fmtTokens(data.output_tokens)}</strong></div>
      {data.reasoning_tokens != null && <div><i className="reason" />推理<strong title={exact(data.reasoning_tokens)}>{fmtTokens(data.reasoning_tokens)}</strong></div>}
      {data.cost != null && <div>已报告费用<strong title={"$" + data.cost}>{"$" + data.cost.toFixed(5)}</strong></div>}
    </div>
    {sum > 0 && <Meter row={data} max={sum} />}
    <div className="usage-cache">
      <span>缓存读取 <b>{reported(data.cache_read_tokens)}</b></span>
      <span>缓存写入 <b>{reported(data.cache_write_tokens)}</b></span>
      <span>仅统计已报告的 token，已含在输入中</span>
    </div>
  </section>;
}

function Meter({ row, max }: { row: TokenPair; max: number }) {
  return <span className="usage-meter" title={breakdown(row)}>
    <span style={{ width: row.input_tokens / (max || 1) * 100 + "%" }} />
    <span style={{ width: row.output_tokens / (max || 1) * 100 + "%" }} />
  </span>;
}

function Trend({ points, controls, onTurn }: {
  points: Point[]; controls?: ReactNode; onTurn?: (index: number) => void;
}) {
  const [index, setIndex] = useState<number | null>(null);
  const active = index == null ? null : points[index];
  const peak = points.reduce((n, p) => Math.max(n, total(p)), 0);
  const unit = Math.max(1, 10 ** Math.floor(Math.log10(peak / 4 || 1)));
  const max = Math.max(4, Math.ceil(peak / (4 * unit)) * unit * 4);
  const narrow = useMediaQuery("(max-width: 760px)");
  const stride = Math.min(9, Math.ceil(points.length / (narrow ? 5 : 10)));
  return <section className="usage-card">
    <header><h2>{onTurn ? "逐轮用量" : "用量趋势"}</h2>{controls}</header>
    {!peak ? <div className="usage-empty">暂无 Token 用量</div> : <>
      <div className="usage-detail">{active ? active.detail + "　" + breakdown(active) : null}</div>
      <div className="usage-chart">
        <div className="usage-axis">{[4,3,2,1,0].map(i => <span key={i}>{fmtTokens(max * i / 4)}</span>)}</div>
        <div className="usage-scroll">
          <div className="usage-bars" style={{ minWidth: points.length * 10 }}>
            {points.map((point, i) => {
              const label = point.detail + " " + breakdown(point);
              const content = <>
                <span className="usage-stack" style={{ height: total(point) / max * 100 + "%" }}>
                  <span style={{ flex: point.input_tokens }} />
                  <span style={{ flex: point.output_tokens }} />
                </span>
                {i % stride === 0 && <span className="usage-tick">{point.label}</span>}
              </>;
              const props = {
                className: "usage-bar", "aria-label": label,
                onMouseEnter: () => setIndex(i), onMouseLeave: () => setIndex(null),
                onFocus: () => setIndex(i), onBlur: () => setIndex(null),
              };
              return onTurn
                ? <button key={i} {...props} onClick={() => onTurn(i)}>{content}</button>
                : <div key={i} {...props} role="img" tabIndex={0}>{content}</div>;
            })}
          </div>
        </div>
      </div>
    </>}
  </section>;
}

function Ranks({ title, rows }: { title: string; rows: Ranking[] }) {
  return <section className="usage-card">
    <h2>{title}</h2>
    {rows.slice(0, 5).map(row => <div className="usage-rank" key={row.name}>
      <span title={row.name}>{row.name}</span>
      <Meter row={row} max={total(rows[0])} />
      <b title={breakdown(row)}>{fmtTokens(total(row))}</b>
    </div>)}
    {!rows.length && <div className="usage-empty">暂无记录</div>}
  </section>;
}

function UsageRows({ title, column, rows, onOpen }: {
  title: string; column: string;
  rows: (TokenPair & { key: string; name: string })[];
  onOpen: (index: number) => void;
}) {
  return <section className="usage-card">
    <h2>{title}</h2>
    <div className="usage-row"><span>{column}</span><span>输入</span><span>输出</span><span>缓存读取</span><span>缓存写入</span><span>总量</span></div>
    {rows.map((row, i) => <button key={row.key} className="usage-row"
      onClick={() => onOpen(i)} title={breakdown(row)}>
      <span>{row.name}</span>
      <span>{fmtTokens(row.input_tokens)}</span><span>{fmtTokens(row.output_tokens)}</span>
      <span>{fmtTokens(row.cache_read_tokens)}</span><span>{fmtTokens(row.cache_write_tokens)}</span>
      <b>{fmtTokens(total(row))} ↗</b>
    </button>)}
    {!rows.length && <div className="usage-empty">暂无记录</div>}
  </section>;
}

function SessionUsage({ turns, status, target, onGlobal, onReturn, onOpen }: Props) {
  const stats = useMemo(() => sessionStats(turns), [turns]);
  if (!target) return null;
  const openTurn = (i: number) => onOpen(target.player, target.conversation, turns[i].request_id);
  const points = turns.map((turn, i) => ({
    input_tokens: turn.input_tokens, output_tokens: turn.output_tokens,
    ...turnStats(turn).cache,
    key: turn.request_id,
    name: "#" + (i + 1) + "　" + (turn.steps.find(step => step.kind === "user")?.text ?? ""),
    label: "#" + (i + 1), detail: "第 " + (i + 1) + " 轮",
  }));
  return <>
    <header>
      <h1>{target.player} / {target.conversation} · 用量统计</h1>
      <button className="audit-btn" onClick={onGlobal}>全局用量</button>
      <button className="audit-btn" onClick={onReturn}>返回会话</button>
    </header>
    {status !== "ready" ? <div className="usage-empty">{status === "error" ? "轨迹载入失败" : "正在载入轨迹…"}</div> : <>
      <Overview data={{ input_tokens: stats.inputTokens, output_tokens: stats.outputTokens,
        ...stats.cache, reasoning_tokens: stats.reasoningTokens, cost: stats.cost }} />
      <Trend points={points} onTurn={openTurn} />
      <UsageRows title="轮次明细" column="轮次 / 提问" rows={points} onOpen={openTurn} />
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
  useEffect(() => { setResult(undefined); }, [days, bucket, player, model]);
  useEffect(() => {
    const controller = new AbortController();
    const range = windowFor(days, bucket);
    setError(false);
    api.usage({ ...range, player, model }, controller.signal).then(data => {
      if (controller.signal.aborted) return;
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
      <select aria-label="时间范围" value={days} onChange={e => {
        const n = Number(e.target.value);
        setDays(n);
        setBucket(n === 1 ? "hour" : "day");
      }}>
        <option value={1}>今天</option><option value={7}>近 7 天</option>
        <option value={30}>近 30 天</option><option value={0}>全部时间</option>
      </select>
    </header>
    {error ? <div role="alert">用量加载失败　<button className="audit-btn" onClick={() => setRetry(n => n + 1)}>重试</button></div>
    : !data ? <div className="usage-empty">正在加载用量…</div> : <>
      <Overview data={data} />
      <Trend points={points} controls={<div className="usage-switch">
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
    </>}
  </>;
}

export function UsagePanel(props: Props) {
  return <main className="usage"><div className="usage-page">
    {props.target ? <SessionUsage {...props} /> : <GlobalUsage {...props} />}
  </div></main>;
}
