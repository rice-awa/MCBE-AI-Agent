import { fmtClock, fmtDuration } from "../format";
import type { LoadStatus } from "../store";
import type { RequestRecord } from "../types";
import { StatusDot } from "./atoms";

interface RequestTableProps {
  requests: RequestRecord[];
  total: number;
  status: LoadStatus;
  error: string | null;
  onRetry: () => void;
  onOpen: (row: RequestRecord) => void;
}

/** 次级视图「全部请求」：无 player 的请求不会进会话聚合，只能在这里看到。 */
export function RequestTable({ requests, total, status, error, onRetry, onOpen }: RequestTableProps) {
  const loading = status === "loading" || status === "idle";
  return (
    <div className="audit-table-wrap">
      <div className="audit-sess-head">
        <div className="audit-sess-head__main">
          <h2>全部请求</h2>
          <div className="audit-chips">
            {status === "ready" || requests.length > 0 ? <span className="audit-chip mono">{total} 条</span> : null}
            {loading && requests.length > 0 ? <span role="status">正在更新…</span> : null}
          </div>
        </div>
      </div>
      {status === "error" ? (
        <div className="audit-empty" role="alert">
          <span title={error ?? undefined}>{requests.length ? "更新失败，当前显示上次结果" : "请求列表加载失败"}</span>{" "}
          <button type="button" className="audit-btn" onClick={onRetry}>重试</button>
        </div>
      ) : null}
      {requests.length === 0 && status !== "error" ? (
        <div className="audit-empty" role="status">{loading ? "正在载入请求…" : "没有匹配的请求"}</div>
      ) : null}
      {requests.length > 0 ? (
        <table className="audit-table">
          <thead>
            <tr>
              <th>状态</th>
              <th>玩家</th>
              <th>会话</th>
              <th>模型</th>
              <th>输入</th>
              <th>输出</th>
              <th>时间</th>
              <th className="num">耗时</th>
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
                <td title={row.model ?? undefined}>{row.model ?? "—"}</td>
                <td className="clip">{row.input_preview ?? "—"}</td>
                <td className="clip dim">{row.output_text ?? "—"}</td>
                <td className="mono">{fmtClock(row.started_at)}</td>
                <td className="num">{fmtDuration(row.duration_ms)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </div>
  );
}
