import { Descriptions, type DescriptionsProps } from "antd";
import type { RequestDetail } from "../api";
import { fmtDateTime, fmtDuration, fmtNumber } from "../format";
import { Waterfall } from "./Waterfall";

export function OverviewTab({ detail }: { detail: RequestDetail }) {
  const request = detail.request;
  const items: DescriptionsProps["items"] = [
    { key: "player", label: "玩家", children: request.player || "—" },
    {
      key: "conversation",
      label: "会话",
      children: <span className="mono break-all">{request.conversation || "—"}</span>,
    },
    { key: "provider", label: "Provider", children: request.provider || "—" },
    { key: "model", label: "模型", children: request.model || "—" },
    {
      key: "request_id",
      label: "请求 ID",
      children: <span className="mono break-all">{request.id}</span>,
    },
    {
      key: "trace_id",
      label: "Trace ID",
      children: <span className="mono break-all">{request.trace_id || "—"}</span>,
    },
    { key: "duration", label: "耗时", children: fmtDuration(request.duration_ms) },
    {
      key: "tokens",
      label: "Token",
      children: `${fmtNumber(request.input_tokens)} in / ${fmtNumber(request.output_tokens)} out`,
    },
    { key: "spans", label: "Span", children: String(request.span_count || 0) },
    { key: "tools", label: "工具调用", children: String(request.tool_call_count || 0) },
    { key: "started", label: "开始时间", children: fmtDateTime(request.started_at) },
    { key: "ended", label: "结束时间", children: fmtDateTime(request.ended_at) },
  ];

  return (
    <div className="tab-section">
      <div className="section-heading">请求概览</div>
      <Descriptions
        items={items}
        column={{ xs: 1, sm: 2, lg: 3 }}
        size="small"
        bordered
      />
      <div className="section-heading">Trace 瀑布图</div>
      <Waterfall spans={detail.spans} />
    </div>
  );
}
