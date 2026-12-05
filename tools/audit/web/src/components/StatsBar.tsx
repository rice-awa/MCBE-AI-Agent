import { Statistic } from "antd";
import type { AuditStats } from "../api";
import { fmtDuration, fmtNumber } from "../format";

const ZERO_STATS: AuditStats = {
  total: 0,
  ok: 0,
  error: 0,
  running: 0,
  incomplete: 0,
  avg_duration_ms: null,
  p95_duration_ms: null,
  latest_started_at: null,
  input_tokens: 0,
  output_tokens: 0,
};

interface Tile {
  label: string;
  value: string;
  tone?: string;
}

export function StatsBar({ stats }: { stats: AuditStats | null }) {
  const s = stats ?? ZERO_STATS;
  const tiles: Tile[] = [
    { label: "请求总数", value: fmtNumber(s.total) },
    { label: "成功", value: fmtNumber(s.ok), tone: "is-ok" },
    { label: "失败", value: fmtNumber(s.error), tone: "is-error" },
    { label: "运行中", value: fmtNumber(s.running), tone: "is-running" },
    { label: "平均耗时", value: fmtDuration(s.avg_duration_ms) },
    { label: "P95 耗时", value: fmtDuration(s.p95_duration_ms) },
    { label: "输入 tokens", value: fmtNumber(s.input_tokens) },
    { label: "输出 tokens", value: fmtNumber(s.output_tokens) },
  ];

  return (
    <div className="stats-bar" aria-label="审计统计">
      {tiles.map((tile) => (
        <div key={tile.label} className={`stat-tile${tile.tone ? ` ${tile.tone}` : ""}`}>
          <Statistic title={tile.label} value={tile.value} />
        </div>
      ))}
    </div>
  );
}
