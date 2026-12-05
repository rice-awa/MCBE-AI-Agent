import type { RequestDetail } from "../api";
import { prettyJson, prettyValue } from "../format";

function asRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function PartView({ part }: { part: unknown }) {
  const record = asRecord(part);
  if (!record) {
    return <pre className="code-block">{prettyJson(part)}</pre>;
  }

  const type = typeof record.type === "string" ? record.type : "part";
  if (type === "text") {
    const text =
      typeof record.content === "string" ? record.content : prettyValue(record.content);
    return <p className="msg-text">{text}</p>;
  }

  const name = typeof record.name === "string" ? record.name : "";
  const label =
    type === "tool_call"
      ? `tool_call · ${name}`
      : type === "tool_call_response"
        ? `tool_result · ${name}`
        : type;
  const value =
    type === "tool_call"
      ? record.arguments
      : record.result !== undefined
        ? record.result
        : record;

  return (
    <div className="part">
      <div className="part-label">{label}</div>
      <pre className="code-block">{prettyValue(value)}</pre>
    </div>
  );
}

function MessageCard({ message }: { message: unknown }) {
  const record = asRecord(message);
  if (!record) {
    return <pre className="code-block">{prettyJson(message)}</pre>;
  }

  const role = typeof record.role === "string" ? record.role : "unknown";
  const roleClass = role.replace(/[^a-z0-9_-]/gi, "") || "unknown";
  const parts = Array.isArray(record.parts) ? record.parts : [];

  return (
    <div className="msg-card">
      <div className={`msg-role role-${roleClass}`}>{role}</div>
      <div className="msg-body">
        {parts.length ? (
          parts.map((part, index) => <PartView key={index} part={part} />)
        ) : (
          <pre className="code-block">{prettyJson(record)}</pre>
        )}
      </div>
    </div>
  );
}

export function MessagesTab({ detail }: { detail: RequestDetail }) {
  const messages = detail.messages;

  return (
    <div className="tab-section">
      <div className="section-heading">对话消息（{messages.length}）</div>
      {!messages.length ? (
        <div className="hint-box">
          没有采集到消息正文。请开启日志内容采集（审计模式默认开启；若手动配置
          Logfire，请设置 logfire.capture_content=true）。
        </div>
      ) : (
        <div className="msg-list">
          {messages.map((message, index) => (
            <MessageCard key={index} message={message} />
          ))}
        </div>
      )}
      {detail.request.output_text ? (
        <>
          <div className="section-heading">最终输出</div>
          <div className="output-card">
            <p className="msg-text">{detail.request.output_text}</p>
          </div>
        </>
      ) : null}
    </div>
  );
}
