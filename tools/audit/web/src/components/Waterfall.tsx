import { useState } from "react";
import type { SpanRecord } from "../api";
import {
  fmtDuration,
  OP_LABEL,
  prettyJson,
  waterfallClass,
  type WaterfallClass,
} from "../format";

interface WaterfallRow {
  span: SpanRecord;
  depth: number;
}

const LEGEND: Array<{ klass: WaterfallClass; label: string }> = [
  { klass: "invoke", label: "Agent run" },
  { klass: "chat", label: "模型调用" },
  { klass: "tool", label: "工具" },
  { klass: "other", label: "其他" },
];

function buildRows(spans: SpanRecord[]): WaterfallRow[] {
  const byId = new Map(spans.map((span) => [span.span_id, span]));
  const children = new Map<string, SpanRecord[]>();
  const roots: SpanRecord[] = [];

  for (const span of spans) {
    const parent =
      span.parent_id && byId.has(span.parent_id) ? span.parent_id : null;
    if (parent === null) {
      roots.push(span);
      continue;
    }
    const bucket = children.get(parent);
    if (bucket) bucket.push(span);
    else children.set(parent, [span]);
  }

  for (const list of children.values()) {
    list.sort((a, b) => a.start_ns - b.start_ns);
  }

  const rows: WaterfallRow[] = [];
  const walk = (span: SpanRecord, depth: number) => {
    rows.push({ span, depth });
    for (const child of children.get(span.span_id) ?? []) {
      walk(child, depth + 1);
    }
  };
  for (const root of roots) walk(root, 0);
  return rows;
}

export function Waterfall({ spans }: { spans: SpanRecord[] }) {
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());

  const ordered = [...spans].sort(
    (a, b) =>
      a.start_ns - b.start_ns ||
      String(a.span_id).localeCompare(String(b.span_id)),
  );

  if (!ordered.length) {
    return <div className="hint-box">这次运行没有采集到 span。</div>;
  }

  const min = Math.min(...ordered.map((span) => span.start_ns));
  const max = Math.max(...ordered.map((span) => span.end_ns ?? span.start_ns));
  const total = Math.max(1, max - min);
  const rows = buildRows(ordered);

  const toggle = (spanId: string) => {
    setExpanded((previous) => {
      const next = new Set(previous);
      if (next.has(spanId)) next.delete(spanId);
      else next.add(spanId);
      return next;
    });
  };

  return (
    <div className="waterfall-wrap">
      <div className="wf-legend">
        {LEGEND.map((item) => (
          <span key={item.klass}>
            <i className={`swatch ${item.klass}`} />
            {item.label}
          </span>
        ))}
      </div>
      <div className="waterfall">
        {rows.map(({ span, depth }) => {
          const klass = waterfallClass(span);
          const durationNs = (span.end_ns ?? span.start_ns) - span.start_ns;
          const offset = ((span.start_ns - min) / total) * 100;
          const width = (durationNs / total) * 100;
          const open = expanded.has(span.span_id);
          return (
            <div key={span.span_id} className={`wf-item${open ? " is-open" : ""}`}>
              <div
                className="wf-row"
                role="button"
                tabIndex={0}
                onClick={() => toggle(span.span_id)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    toggle(span.span_id);
                  }
                }}
              >
                <div
                  className="wf-left"
                  style={{ paddingLeft: `${Math.min(depth, 8) * 12}px` }}
                >
                  <i className={`swatch ${klass}`} />
                  <span className="wf-name" title={span.name}>
                    {span.name || "(unnamed)"}
                  </span>
                  {span.operation ? (
                    <span className={`wf-op op-${klass}`}>
                      {OP_LABEL[span.operation] ?? span.operation}
                    </span>
                  ) : null}
                  {span.status === "ERROR" ? (
                    <span className="wf-op op-error">ERROR</span>
                  ) : null}
                </div>
                <div className="wf-track">
                  <span
                    className={`wf-bar ${klass}`}
                    style={{
                      left: `${Math.max(0, Math.min(99.5, offset))}%`,
                      width: `${Math.max(0.5, Math.min(100 - offset, width))}%`,
                    }}
                  />
                </div>
                <div className="wf-dur">{fmtDuration(durationNs / 1e6)}</div>
              </div>
              {open ? (
                <div className="wf-detail">
                  <pre className="code-block">
                    {prettyJson({
                      span_id: span.span_id,
                      parent_id: span.parent_id,
                      scope: span.scope,
                      operation: span.operation,
                      status: span.status,
                      attributes: span.attributes,
                      events: span.events,
                    })}
                  </pre>
                </div>
              ) : null}
            </div>
          );
        })}
      </div>
    </div>
  );
}
