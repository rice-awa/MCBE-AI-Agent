import { ArrowLeftOutlined } from "@ant-design/icons";
import { Alert, Badge, Button, Spin, Tabs, Tag, type TabsProps } from "antd";
import type { RequestDetail } from "../api";
import {
  fmtDateTime,
  fmtDuration,
  fmtRelative,
  statusBadge,
  statusColor,
  statusLabel,
} from "../format";
import { MessagesTab } from "./MessagesTab";
import { OverviewTab } from "./OverviewTab";
import { RawTab } from "./RawTab";
import { ToolsTab } from "./ToolsTab";
import { UsageTab } from "./UsageTab";

export type DetailTab = "overview" | "messages" | "tools" | "usage" | "raw";

interface RequestDetailPaneProps {
  detail: RequestDetail | null;
  fromSession: boolean;
  tab: DetailTab;
  onTabChange: (tab: DetailTab) => void;
  onBack: () => void;
}

export function RequestDetailPane({
  detail,
  fromSession,
  tab,
  onTabChange,
  onBack,
}: RequestDetailPaneProps) {
  if (!detail) {
    return (
      <div className="detail-loading">
        <Spin size="large" />
        <span>正在加载请求详情…</span>
      </div>
    );
  }

  const request = detail.request;
  const subtitle = [
    request.conversation || "default",
    request.provider
      ? `${request.provider} / ${request.model || "—"}`
      : request.model || "未知模型",
    fmtDateTime(request.started_at),
    fmtRelative(request.started_at),
  ]
    .filter(Boolean)
    .join(" · ");

  const tabItems: TabsProps["items"] = [
    { key: "overview", label: "Overview", children: <OverviewTab detail={detail} /> },
    { key: "messages", label: "Messages", children: <MessagesTab detail={detail} /> },
    { key: "tools", label: "Tools", children: <ToolsTab detail={detail} /> },
    { key: "usage", label: "Usage", children: <UsageTab detail={detail} /> },
    { key: "raw", label: "Raw JSON", children: <RawTab detail={detail} /> },
  ];

  return (
    <div className="detail-pane">
      {fromSession ? (
        <Button
          className="back-button"
          icon={<ArrowLeftOutlined />}
          onClick={onBack}
        >
          返回会话
        </Button>
      ) : null}

      <div className="detail-head">
        <div className="detail-head-main">
          <div className="detail-title">
            <Badge status={statusBadge(request.status)} />
            <span>{request.player || "未知玩家"}</span>
            <Tag color={statusColor(request.status)}>
              {statusLabel(request.status)}
            </Tag>
          </div>
          <div className="detail-sub">{subtitle}</div>
        </div>
        <div className="detail-right">
          <span className="detail-duration">{fmtDuration(request.duration_ms)}</span>
        </div>
      </div>

      {request.status === "error" || request.error_message ? (
        <Alert
          className="error-banner"
          type="error"
          showIcon
          message={request.error_code || "ERROR"}
          description={request.error_message || "运行失败"}
        />
      ) : null}

      <Tabs
        activeKey={tab}
        onChange={(key) => onTabChange(key as DetailTab)}
        items={tabItems}
      />
    </div>
  );
}
