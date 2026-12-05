import { CopyOutlined } from "@ant-design/icons";
import { App as AntdApp, Button } from "antd";
import type { RequestDetail } from "../api";
import { prettyJson } from "../format";

export function RawTab({ detail }: { detail: RequestDetail }) {
  const { message } = AntdApp.useApp();

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(prettyJson(detail));
      message.success("已复制到剪贴板");
    } catch {
      message.error("浏览器拒绝访问剪贴板");
    }
  };

  return (
    <div className="tab-section">
      <div className="raw-actions">
        <Button icon={<CopyOutlined />} onClick={() => void copy()}>
          复制 JSON
        </Button>
      </div>
      <pre className="code-block raw-pre">{prettyJson(detail)}</pre>
    </div>
  );
}
