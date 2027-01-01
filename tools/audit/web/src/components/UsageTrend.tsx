import { BarChartOutlined, LineChartOutlined } from "@ant-design/icons";
import { useMemo, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";
import { fmtClock, fmtTokens } from "../format";
import { useMediaQuery } from "../hooks/useMediaQuery";
import { breakdown, cacheStats, dollars, fmtRate, metric, type TrendPoint } from "../usage";

const series = [
  { key: "input_tokens", label: "输入", color: "in" },
  { key: "output_tokens", label: "输出", color: "out" },
  { key: "cache_read_tokens", label: "缓存读取", color: "read" },
  { key: "cache_write_tokens", label: "缓存写入", color: "write" },
] as const;
type Metric = typeof series[number]["key"];

interface Props {
  points: TrendPoint[];
  title?: string;
  controls?: ReactNode;
  onTurn?: (index: number) => void;
}

function value(point: TrendPoint, key: Metric) {
  return point[key] ?? ("step" in point ? null : 0);
}

function sum(point: TrendPoint) {
  return point.input_tokens == null || point.output_tokens == null ? null : point.input_tokens + point.output_tokens;
}

function PointDetail({ point }: { point: TrendPoint }) {
  const { rate, miss } = cacheStats(point);
  return <div className="usage-detail">
    <b>{point.detail}{"step" in point && point.step.t1 != null && ` · ${fmtClock(point.step.t1)}`}</b>
    <span>Token 总量</span><b>{metric(sum(point))}</b>
    {series.map(({ key, label, color }) => <div key={key}>
      <span><i className={`ink-${color}`} />{label}</span><b>{metric(value(point, key))}</b>
    </div>)}
    <span>未命中输入</span><b>{metric(miss)}</b>
    <span>缓存命中率</span><b className="ink-rate">{fmtRate(rate)}</b>
    {"cost" in point && <><span>费用</span><b>{dollars(point.cost)}</b></>}
  </div>;
}

// 两幅图共用桶中心，单点也能定位。缺少分母时断线，不把空时段画成零命中。
function Line({ values, max, color, labels }: {
  values: (number | null)[]; max: number; color: string; labels?: boolean;
}) {
  const x = (i: number) => (i + .5) / values.length * 100;
  const y = (value: number) => 100 - value / max * 100;
  const path = values.map((v, i) => v == null ? "" :
    (values[i - 1] == null ? "M" : "L") + x(i) + "," + y(v)).join(" ");
  return <div className={`usage-line ink-${color}`}>
    <svg viewBox="0 0 100 100" preserveAspectRatio="none">
      {color === "in" && values.length > 1 && !values.includes(null) && <>
        <defs><linearGradient id="usage-fill" x1="0" y1="0" x2="0" y2="1">
          <stop stopColor="currentColor" stopOpacity=".2" />
          <stop offset="1" stopColor="currentColor" stopOpacity=".02" />
        </linearGradient></defs>
        <path d={`${path} V100 H${x(0)} Z`} fill="url(#usage-fill)" />
      </>}
      <path d={path} fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinejoin="round"
        vectorEffect="non-scaling-stroke" strokeDasharray={color === "read" ? "6 4" : undefined} />
    </svg>
    {values.map((v, i) => v != null && ((values.length <= 32 && (v !== 0 || color === "rate")) ||
      (values[i - 1] == null && values[i + 1] == null)) &&
      <i key={i} style={{ left: x(i) + "%", top: y(v) + "%" }}>
        {labels && <b>{fmtRate(v)}</b>}
      </i>)}
  </div>;
}

function Chart({ points, stacked, visible }: { points: TrendPoint[]; stacked: boolean; visible: Metric[] }) {
  const narrow = useMediaQuery("(max-width: 760px)");
  const peak = points.reduce((n, p) => stacked ? Math.max(n, sum(p) ?? 0) :
    Math.max(n, ...visible.map(key => p[key] ?? 0)), 0);
  const unit = Math.max(1, 10 ** Math.floor(Math.log10(peak / 4 || 1)));
  const max = Math.max(1, Math.ceil(peak / (4 * unit))) * unit * 4;
  const rates = points.map(p => cacheStats(p).rate);
  const long = points.some(p => p.label.length > 6);
  const count = Math.min(points.length, long ? (narrow ? 2 : 6) : (narrow ? 4 : 10));
  return <>
    <div className="usage-grid">
      {[4, 3, 2, 1, 0].map(i => <span className="usage-guide" key={i} style={{ top: (4 - i) * 25 + "%" }}>
        <span>{fmtTokens(max * i / 4).replace(/\.0+([kM])$/, "$1")}</span>
      </span>)}
      {stacked ? points.map((p, i) => <span className="usage-stack" key={i}
        style={{ height: (sum(p) ?? 0) / max * 100 + "%", width: 56 / points.length + "%" }}>
        <span style={{ flex: p.input_tokens ?? 0 }} /><span style={{ flex: p.output_tokens ?? 0 }} />
      </span>) : series.map(({ key, color }) => visible.includes(key) &&
        <Line key={key} values={points.map(p => value(p, key))} color={color} max={max} />)}
    </div>
    <div className="usage-rate-label"><i className="ink-rate" />缓存命中率</div>
    <div className="usage-grid usage-rate-grid">
      {[100, 50, 0].map(n => <span className="usage-guide" key={n} style={{ top: 100 - n + "%" }}><span>{n}%</span></span>)}
      <Line values={rates} color="rate" max={100} labels={points.length <= (narrow ? 4 : 12)} />
      {Array.from({ length: count }, (_, k) => {
        const i = count === 1 ? 0 : Math.round(k * (points.length - 1) / (count - 1));
        const pos = (i + .5) / points.length * 100;
        const align = points.length === count || (!long && points.length <= 12) ? 50 : k === 0 ? 0 : k === count - 1 ? 100 : 50;
        return <span className="usage-tick" key={i} style={{ left: pos + "%", transform: `translateX(-${align}%)` }}>
          {points[i].label}
        </span>;
      })}
    </div>
  </>;
}

export function UsageTrend({ points, controls, onTurn, title = "Token 用量趋势" }: Props) {
  const [index, select] = useState<number | null>(null);
  const [stacked, setStacked] = useState(false);
  const [visible, setVisible] = useState<Metric[]>(["input_tokens", "output_tokens", "cache_read_tokens"]);
  const chart = useMemo(() => <Chart points={points} stacked={stacked} visible={visible} />,
    [points, stacked, visible]);
  const last = points.length - 1;
  const current = Math.min(index ?? last, last);
  const point = points[current];
  const pos = points.length ? (current + .5) / points.length * 100 : 0;
  const track = (e: PointerEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const i = Math.floor((e.clientX - rect.left) / rect.width * points.length);
    select(Math.max(0, Math.min(last, i)));
  };
  const navigate = (e: KeyboardEvent) => {
    switch (e.key) {
      case "ArrowRight": case "ArrowUp": select(Math.min(last, current + 1)); break;
      case "ArrowLeft": case "ArrowDown": select(Math.max(0, current - 1)); break;
      case "Home": select(0); break;
      case "End": select(last); break;
      case "Escape": select(null); break;
      case "Enter": onTurn?.(current); break;
      default: return;
    }
    e.preventDefault();
  };
  return <section className="usage-card usage-trend">
    <header>
      <h2>{title}</h2>
      <div className="usage-legend">
        {series.map(({ key, label, color }, i) => {
          const name = <><i className={`ink-${color}`} />{label}</>;
          if (stacked) return i < 2 && <span key={key}>{name}</span>;
          const active = visible.includes(key);
          return <button key={key} aria-pressed={active} disabled={active && visible.length === 1}
            onClick={() => setVisible(active ? visible.filter(k => k !== key) : [...visible, key])}>{name}</button>;
        })}
      </div>
      <div className="usage-switch" role="group" aria-label="图表类型">
        <button aria-label="折线图" title="折线图" aria-pressed={!stacked} onClick={() => setStacked(false)}><LineChartOutlined /></button>
        <button aria-label="堆叠柱状图" title="堆叠柱状图" aria-pressed={stacked} onClick={() => setStacked(true)}><BarChartOutlined /></button>
      </div>
      {controls}
    </header>
    {points.some(p => "step" in p && p.step.auxiliary) && <div className="usage-aux-key">◆ 辅助调用</div>}
    {!points.some(p => "step" in p || sum(p) || p.cache_read_tokens || p.cache_write_tokens)
      ? <div className="usage-empty">暂无 Token 用量</div>
      : <div className="usage-plot" role="slider" tabIndex={0} aria-label={title}
        aria-valuemin={1} aria-valuemax={points.length} aria-valuenow={current + 1}
        aria-valuetext={point.detail + " " + breakdown(point)}
        onPointerMove={track} onPointerDown={track}
        onPointerLeave={e => { if (e.pointerType === "mouse") select(null); }}
        onFocus={() => select(i => i ?? last)} onBlur={() => select(null)} onKeyDown={navigate}
        onClick={onTurn ? () => onTurn(current) : undefined}>
        {chart}
        {points.map((p, i) => "step" in p && p.step.auxiliary && <span key={p.step.id} className="usage-aux"
          style={{ left: (i + .5) / points.length * 100 + "%" }}>◆</span>)}
        {index != null && <>
          <span className="usage-cross" style={{ left: pos + "%" }} />
          <div className="usage-tip" style={{ [pos <= 50 ? "left" : "right"]: `min(${Math.min(pos, 100 - pos)}% + 28px, 100% - 232px)` }}>
            <PointDetail point={point} />
          </div>
        </>}
      </div>}
  </section>;
}
