import { Tag } from "antd";
import type { RequestDetail } from "../api";
import { fmtDuration, prettyValue } from "../format";

export function ToolsTab({ detail }: { detail: RequestDetail }) {
  const tools = detail.tools;

  return (
    <div className="tab-section">
      <div className="section-heading">工具调用（{tools.length}）</div>
      {!tools.length ? (
        <div className="hint-box">这次运行没有调用工具。</div>
      ) : (
        <div className="tool-list">
          {tools.map((tool, index) => (
            <div key={tool.span_id ?? `${tool.name}-${index}`} className="tool-card">
              <div className="tool-head">
                <span className="mono strong">{tool.name || "tool"}</span>
                <Tag color={tool.status === "ERROR" ? "error" : "success"}>
                  {tool.status === "ERROR" ? "失败" : "成功"}
                </Tag>
                <span className="muted">耗时 {fmtDuration(tool.duration_ms)}</span>
                {tool.call_id !== null && tool.call_id !== undefined ? (
                  <span className="muted mono">call {String(tool.call_id)}</span>
                ) : null}
              </div>
              <div className="tool-body">
                <div className="tool-field">
                  <div className="field-label">arguments</div>
                  <pre className="code-block">{prettyValue(tool.arguments)}</pre>
                </div>
                <div className="tool-field">
                  <div className="field-label">result</div>
                  <pre className="code-block">{prettyValue(tool.result)}</pre>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
