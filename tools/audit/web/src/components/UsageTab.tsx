import { Statistic, Table, type TableColumnsType } from "antd";
import type { ChatView, RequestDetail } from "../api";
import { fmtDuration, fmtNumber } from "../format";

const columns: TableColumnsType<ChatView> = [
  {
    title: "模型",
    dataIndex: "model",
    width: 180,
    ellipsis: true,
    render: (value: string | null) => <span className="mono">{value || "—"}</span>,
  },
  {
    title: "Provider",
    dataIndex: "provider",
    width: 120,
    ellipsis: true,
    render: (value: string | null) => value || "—",
  },
  {
    title: "输入",
    dataIndex: "input_tokens",
    width: 88,
    align: "right",
    render: (value: number) => fmtNumber(value),
  },
  {
    title: "输出",
    dataIndex: "output_tokens",
    width: 88,
    align: "right",
    render: (value: number) => fmtNumber(value),
  },
  {
    title: "耗时",
    dataIndex: "duration_ms",
    width: 92,
    align: "right",
    render: (value: number) => fmtDuration(value),
  },
  {
    title: "状态",
    dataIndex: "status",
    width: 90,
    render: (value: string | null) => value || "—",
  },
];

export function UsageTab({ detail }: { detail: RequestDetail }) {
  const request = detail.request;
  const chats = detail.chats;
  const total = Number(request.input_tokens || 0) + Number(request.output_tokens || 0);

  return (
    <div className="tab-section">
      <div className="section-heading">Token 用量</div>
      <div className="usage-grid">
        <div className="usage-card">
          <Statistic title="输入 tokens" value={fmtNumber(request.input_tokens)} />
        </div>
        <div className="usage-card">
          <Statistic title="输出 tokens" value={fmtNumber(request.output_tokens)} />
        </div>
        <div className="usage-card">
          <Statistic title="合计" value={fmtNumber(total)} />
        </div>
        <div className="usage-card">
          <Statistic title="模型调用" value={chats.length} />
        </div>
      </div>

      <div className="section-heading">模型调用明细</div>
      {!chats.length ? (
        <div className="hint-box">没有单独的 model span。</div>
      ) : (
        <Table<ChatView>
          columns={columns}
          dataSource={chats}
          rowKey={(record, index) => record.span_id ?? String(index)}
          pagination={false}
          size="small"
          scroll={{ x: 660 }}
        />
      )}
    </div>
  );
}
