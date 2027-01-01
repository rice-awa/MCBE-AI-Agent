import { useState, type ReactNode } from "react";
import type { ContextPart } from "../api";
import { completeRange, instructionTitle, partLabel, partValue, position, type PartGroup } from "../context";
import { injectionSummary } from "../reminder";
import { truncated } from "../diagnostics";
import { JsonBlock } from "./atoms";

/** 折叠时不为工具、历史消息或原始记录构建 JSON 节点。 */
export function Fold({ title, children, expanded = false, target }: {
  title: ReactNode; children: ReactNode; expanded?: boolean; target?: boolean;
}) {
  const [open, setOpen] = useState(expanded || !!target);
  return <details className={target ? "audit-fold audit-part--target" : "audit-fold"} open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>{title}</summary>
    {open && children}
  </details>;
}

export function Definition({ row, index, tool = false, target }: { row: ContextPart; index?: number; tool?: boolean; target?: boolean }) {
  const { value, instruction } = row;
  const { name, content } = partValue(value);
  const body = typeof value === "string" ? value : content;
  const title = tool ? (typeof name === "string" && name || "工具定义") : instructionTitle(instruction, index);
  const source = instruction?.source;
  const size = typeof body === "string" ? `${Array.from(body).length} 字符` : null;
  return <Fold target={target} title={<>{title}{instruction?.dynamic && <span className="audit-dynamic">动态</span>}
    <small>{truncated(value) || truncated(body) ? "已截断" : size}</small></>}>
    {source && <div className="audit-origin">来源 · {[source.kind, source.id].filter(Boolean).join(" / ")}</div>}
    {typeof body === "string" && !tool ? <>
      <div className="audit-prose">{body}</div>
      <Fold title="原始记录"><JsonBlock value={row} maxHeight={440} /></Fold>
    </> : <JsonBlock value={value} maxHeight={440} />}
  </Fold>;
}

function PartBody({ row }: { row: ContextPart }) {
  const { type, content, visible } = partValue(row.value);
  if (truncated(row.value)) return <div className="audit-origin">记录已截断{row.value.preview && ` · ${row.value.preview}`}</div>;
  if (truncated(content)) return <div className="audit-prose">正文已截断 · {content.preview}</div>;
  if (visible !== false && (type === "text" || type === "thinking" || type === "compaction") && typeof content === "string") {
    return <div className="audit-prose">{content}</div>;
  }
  return <JsonBlock value={row.value} maxHeight={440} />;
}

export function Part({ group, target, legacyAbort }: {
  group: PartGroup; target?: boolean; legacyAbort?: boolean;
}) {
  const { parts, injection } = group;
  const row = parts[0];
  const { type, name, id, visible } = partValue(row.value);
  const label = partLabel(group, legacyAbort);
  const folded = visible === false || label === "框架说明" || type === "thinking" || type === "tool_call" || type === "tool_call_response";
  const location = row.message != null && row.part != null
    ? position({ message: row.message, part: row.part, end_part: parts.at(-1)?.part }) : null;
  const title = <>
    <strong>{label}</strong>
    {injection ? <span className="audit-part-sub">{injection.label}{injection.nature && ` · ${injection.nature}`}</span>
      : typeof name === "string" && <span className="audit-part-sub mono">{name}</span>}
    {folded && <small>{location}</small>}
  </>;
  const raw = [row.role, type].filter(Boolean).join(" / ");
  let summary: string | null = null;
  if (injection) {
    const texts = parts.map(part => partValue(part.value).content);
    if (!completeRange(group)) summary = "仅包含部分片段，详见原始记录";
    else if (texts.every(t => typeof t === "string")) summary = injectionSummary(injection.label, texts);
    else if (texts.some(truncated)) summary = "正文已截断，详见原始记录";
  }
  const body = <>
    {summary ? <div className="audit-prose">{summary}</div> : parts.map((part, i) => <PartBody key={i} row={part} />)}
    {folded && label !== "框架说明" ? <div className="audit-origin">{raw}{typeof id === "string" && ` · 调用 ID ${id}`}</div> :
      <Fold title={<>原始记录<small>{location}</small></>}>
        <div className="audit-origin">{[raw, injection?.source, injection?.scope].filter(Boolean).join(" · ")}</div>
        <JsonBlock value={parts.length === 1 ? row : parts} maxHeight={440} />
      </Fold>}
  </>;
  return <div className={`audit-part${target ? " audit-part--target" : ""}`} data-role={label}>
    {folded ? <Fold title={title} expanded={target}>{body}</Fold> : <><div className="audit-part-head">{title}</div>{body}</>}
  </div>;
}
