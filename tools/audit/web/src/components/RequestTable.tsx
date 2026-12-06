import { fmtClock, fmtDuration, fmtTokens } from "../format";
import type { LoadStatus } from "../store";
import type { RequestRecord } from "../types";
import { StatusDot } from "./atoms";

interface RequestTableProps {
  requests: RequestRecord[];
  total: number;
  status: LoadStatus;
  onOpen: (row: RequestRecord) => void;
}

/** 次级视图「全部请求」：无 player 的请求不会进会话聚合，只能在这里看到。 */
export function RequestTable({ requests, total, status, onOpen }: RequestTableProps) {
  return (
    <div className="audit-table-wrap">
      <div className="audit-sess-head">
        <div className="audit-sess-head__main">
          <h2>全部请求</h2>
          <div className="audit-chips">
            <span className="audit-chip mono">{total} 条</span>
            <span className="audit-chip">按开始时间倒序 · 点击进入该会话的轨迹</span>
          </div>
        </div>
      </div>
      {requests.length === 0 ? (
        <div className="audit-empty">{status === "loading" ? "正在载入请求…" : "没有匹配的请求"}</div>
      ) : (
        <table className="audit-table">
          <thead>
            <tr>
              <th>状态</th>
              <th>玩家</th>
              <th>会话</th>
              <th>输入</th>
              <th>输出</th>
              <th>时间</th>
              <th className="num">耗时</th>
              <th className="num">Tokens</th>
            </tr>
          </thead>
          <tbody>
            {requests.map((row) => (
              <tr key={row.id} onClick={() => onOpen(row)} tabIndex={0} onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), onOpen(row))}>
                <td>
                  <span className={`audit-st audit-st--${row.status}`}>
                    <StatusDot status={row.status} />
                    {row.status.toUpperCase()}
                  </span>
                </td>
                <td>{row.player ?? "—"}</td>
                <td className="mono">{row.conversation ?? "—"}</td>
                <td className="clip">{row.input_preview ?? "—"}</td>
                <td className="clip dim">{row.output_text ?? "—"}</td>
                <td className="mono">{fmtClock(row.started_at)}</td>
                <td className="num">{fmtDuration(row.duration_ms)}</td>
                <td className="num">{fmtTokens(row.input_tokens + row.output_tokens)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
