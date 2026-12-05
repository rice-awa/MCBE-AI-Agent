import { Skeleton, Table, Tag, type TableColumnsType } from "antd";
import type { RequestRecord } from "../api";
import { fmtDuration, fmtNumber, fmtTime, statusColor, statusLabel } from "../format";
import { HintBox } from "./EmptyState";

const columns: TableColumnsType<RequestRecord> = [
  {
    title: "状态",
    dataIndex: "status",
    width: 82,
    render: (status: string) => (
      <Tag color={statusColor(status)} className="status-tag">
        {statusLabel(status)}
      </Tag>
    ),
  },
  {
    title: "玩家",
    dataIndex: "player",
    width: 104,
    ellipsis: true,
    render: (player: string | null) => player || "未知玩家",
  },
  {
    title: "预览",
    dataIndex: "input_preview",
    width: 210,
    render: (_value: unknown, record: RequestRecord) => (
      <div className="cell-preview">
        {record.input_preview || record.output_text || "(无预览)"}
      </div>
    ),
  },
  {
    title: "时间",
    dataIndex: "started_at",
    width: 88,
    render: (value: number | null) => fmtTime(value),
  },
  {
    title: "耗时",
    dataIndex: "duration_ms",
    width: 82,
    render: (value: number | null) => fmtDuration(value),
  },
  {
    title: "Tokens",
    dataIndex: "input_tokens",
    width: 104,
    render: (_value: number, record: RequestRecord) =>
      `${fmtNumber(record.input_tokens)} / ${fmtNumber(record.output_tokens)}`,
  },
];

interface RequestListProps {
  items: RequestRecord[];
  loading: boolean;
  selectedId: string | null;
  newIds: Set<string>;
  onSelect: (id: string) => void;
}

export function RequestList({
  items,
  loading,
  selectedId,
  newIds,
  onSelect,
}: RequestListProps) {
  return (
    <Table<RequestRecord>
      className="request-table"
      columns={columns}
      dataSource={items}
      rowKey="id"
      size="small"
      pagination={false}
      loading={loading}
      scroll={{ x: 670 }}
      tableLayout="fixed"
      locale={{
        emptyText: loading ? (
          <Skeleton active paragraph={{ rows: 5 }} />
        ) : (
          <HintBox>
            暂无请求。运行 <code>python cli.py serve</code>{" "}
            后，真实请求会实时出现在这里。
          </HintBox>
        ),
      }}
      rowClassName={(record) =>
        [
          record.id === selectedId ? "row-active" : "",
          newIds.has(record.id) ? "row-new" : "",
        ]
          .filter(Boolean)
          .join(" ")
      }
      onRow={(record) => ({
        onClick: () => onSelect(record.id),
        onKeyDown: (event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            onSelect(record.id);
          }
        },
        tabIndex: 0,
        "aria-selected": record.id === selectedId,
        "aria-label": `查看请求 ${record.input_preview || record.id}`,
        style: { cursor: "pointer" },
      })}
    />
  );
}
