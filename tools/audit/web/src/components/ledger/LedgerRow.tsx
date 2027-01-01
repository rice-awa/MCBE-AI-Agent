import { memo, type KeyboardEvent, type ReactNode } from "react";
import { compactJson, fmtClock, locatedInjection, missingModelResult, scriptDelivery, stepStatus } from "../../format";
import { injectionSummary, instructionPreview } from "../../reminder";
import { toolSummary } from "../../summary";
import type { TrajectoryStep } from "../../types";
import { Duration, KindTag, LiveDuration } from "../atoms";
import { ThinkBlock } from "./ThinkBlock";

interface LedgerRowProps {
  step: TrajectoryStep;
  selected: boolean;
  /** 新进入的行：底色淡出 + 进入动画（由 Ledger 记账并在动画结束后撤销）。 */
  fresh: boolean;
  /** 仅 think 行有意义：正文是否展开（Ledger 内部管理）。 */
  thinkOpen: boolean;
  onActivate: (step: TrajectoryStep) => void;
  childCount: number;
  /** 子行是否展开（Ledger 内部管理）。 */
  childrenOpen?: boolean;
  onToggleChildren: (id: string) => void;
  /** 作为父行的子行渲染：层级由缩进表达，sub 标签不再重复 host。 */
  depth: number;
}

/**
 * 运行中的行：`status === "running"`，或没有结束时刻。
 *
 * think 与其它行一样有 block 级时钟（`step.think_started` / `step.think_finished`）；
 * 只有没收到完成事件时 `t1` 才为 null。
 */
function isRunning(step: TrajectoryStep): boolean {
  if (step.status === "running") return true;
  return step.t1 === null;
}

function resultNode(step: TrajectoryStep, running: boolean): ReactNode {
  const result = step.kind === "tool" ? step.model_result : step.result;
  if (result === undefined || result === null) {
    return <span className="audit-row__dim">{running ? "运行中…" : step.kind === "tool" ? missingModelResult(step, "ledger") : "—"}</span>;
  }
  if (typeof result === "string") {
    return <span className={step.status === "error" ? "audit-row__err" : "audit-row__res"}>{result}</span>;
  }
  // 失败时优先给人类可读的 message，没有再退回紧凑 JSON
  if (step.status === "error" && typeof result === "object") {
    const message = (result as { message?: unknown }).message;
    if (typeof message === "string" && message.length > 0) {
      return <span className="audit-row__err">{message}</span>;
    }
  }
  return (
    <span className={step.status === "error" ? "audit-row__err" : "audit-row__res"}>
      {compactJson(result)}
    </span>
  );
}

/**
 * httpx 子调用的 span 名只有 GET / POST。
 * 平铺时补上 host，行首才看得出打的是谁；挂在父行下时父行已经表明了工具，只留方法。
 */
function subLabel(step: TrajectoryStep, nested: boolean): string {
  const method = step.tool ?? "—";
  if (nested) return method;
  const url = (step.args as { "http.url"?: unknown } | null | undefined)?.["http.url"];
  if (typeof url !== "string") return method;
  try {
    return `${method} ${new URL(url).host}`;
  } catch {
    return method;
  }
}

function rowContent(
  step: TrajectoryStep,
  running: boolean,
  thinkOpen: boolean,
  nested: boolean,
): ReactNode {
  switch (step.kind) {
    case "user":
    case "answer":
      return <span className="audit-row__text">{step.text ?? ""}</span>;

    case "remind": {
      const meta = locatedInjection(step);
      if (!meta) return <span className="audit-row__dim">提醒未定位 · {step.text}</span>;
      const summary = "instruction_index" in meta ? instructionPreview(meta.label, step.text ?? "")
        : injectionSummary(meta.label, [step.text ?? ""]).replace(/^- +/, "");
      return <><strong>{meta.label}</strong><span className="audit-row__dim"> · {summary}</span></>;
    }

    case "think": {
      const text = step.text ?? "";
      return (
        <span className="audit-row__dim">
          {thinkOpen ? "▾" : "▸"} 思考过程 · {text.length} 字
        </span>
      );
    }

    case "compact": {
      const parts = [
        step.status === "error" ? "压缩失败" : "上下文压缩",
        step.from_turns != null && step.kept_turns != null
          ? `${step.from_turns} 轮 → 保留 ${step.kept_turns} 轮原文` : "",
        step.summary_chars != null ? `摘要 ${step.summary_chars} 字` : "",
        step.fallback === "emergency_trim" ? "已紧急裁剪" : "",
        step.message,
      ];
      return <span>{parts.filter(Boolean).join(" · ")}</span>;
    }

    case "model": {
      const tools = step.tool_names ?? [];
      const summary =
        tools.length > 0 ? `→ ${tools.join(", ")}` : step.finish === "stop" ? "生成最终回答" : null;
      return (
        <>
          <span className="audit-row__name">{step.model ?? "—"}</span>
          {summary ? <span className="audit-row__dim audit-row__gap">{summary}</span> : null}
        </>
      );
    }

    case "tool":
    case "sub": {
      const statusCode = (step.result as { status_code?: unknown } | null)?.status_code;
      const summary = step.kind === "tool" ? toolSummary(step) :
        typeof statusCode === "number" ? `HTTP ${statusCode}` : "";
      const args = summary ? "" : compactJson(step.args ?? {});
      return (
        <>
          <span className="audit-row__name">
            {step.kind === "sub" ? subLabel(step, nested) : (step.tool ?? "—")}
          </span>
          {summary ? (
            <span className={step.status === "error" ? "audit-row__err audit-row__gap" : "audit-row__detail"}>
              {summary}
            </span>
          ) : (
            <>
              {args !== "{}" && <span className="audit-row__args"> {args}</span>}
              <span className="audit-row__arrow">→</span>
              {resultNode(step, running)}
            </>
          )}
        </>
      );
    }

    case "script": {
      const script = step.script;
      const title = step.status === "error" ? step.code || "运行错误" : "故障提醒";
      return (
        <>
          <span className="audit-row__name">{title}</span>
          <span className="audit-row__dim"> · {scriptDelivery(step)}</span>
          {script?.deployment_id && <span> · {script.deployment_id}</span>}
          {script?.version != null && <span> v{script.version}</span>}
          {script?.location && <span className="audit-row__args"> · {script.location}</span>}
          {script?.occurrences != null && <span> ×{script.occurrences}</span>}
        </>
      );
    }

    case "error":
      return (
        <>
          <span className="audit-row__err">{step.code ?? "ERROR"}</span>
          {step.message ? <span className="audit-row__dim"> {step.message}</span> : null}
        </>
      );

    default:
      return null;
  }
}

function rowMetrics(step: TrajectoryStep, running: boolean): ReactNode {
  switch (step.kind) {
    case "user":
    case "answer":
    case "remind":
    case "script":
    case "error":
      return fmtClock(step.t0);

    case "think":
      return (
        <LiveDuration
          ms={running || step.t1 == null ? null : (step.t1 - step.t0) * 1000}
        />
      );

    case "model":
    case "compact":
    case "tool":
    case "sub": {
      return (
        <>
          <span className={step.status === "error" ? "audit-row__err" : "audit-row__state"}>{running ? "运行中" : stepStatus(step)}</span>
          <Duration ms={running || step.t1 == null ? null : (step.t1 - step.t0) * 1000} />
        </>
      );
    }

    default:
      return null;
  }
}

/**
 * 账本行：序号 · kind 标签 · 单行截断内容 · 尾部指标。
 * hover / 选行 / 展开都**不做动画**；只有 `.audit-row--fresh` 带进入动效。
 */
function LedgerRowImpl({
  step,
  selected,
  fresh,
  thinkOpen,
  onActivate,
  childCount,
  childrenOpen = false,
  onToggleChildren,
  depth,
}: LedgerRowProps) {
  const running = isRunning(step);
  const thinkId = `think-${step.id}`;
  const hasChildren = childCount > 0;
  const nested = depth > 0;

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      onActivate(step);
    }
  };

  const classes = [
    "audit-row",
    `audit-row--${step.kind}`,
    depth === 2 ? "audit-row--deep" : "",
    nested ? "audit-row--nested" : "",
    step.status === "error" ? "audit-row--error" : "",
    running ? "audit-row--running" : "",
    selected ? "audit-row--on" : "",
    fresh ? "audit-row--fresh" : "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <>
      <div
        className={classes}
        role="button"
        tabIndex={0}
        data-id={step.id}
        aria-current={selected ? "true" : undefined}
        aria-expanded={step.kind === "think" ? thinkOpen : undefined}
        aria-controls={step.kind === "think" ? thinkId : undefined}
        onClick={() => onActivate(step)}
        onKeyDown={onKeyDown}
      >
        <span className="audit-row__idx">{step.n}</span>
        <span className="audit-row__kind">
          <KindTag kind={step.kind} pulsing={running} unlocated={step.kind === "remind" && !locatedInjection(step)} />
        </span>
        <span className="audit-row__content">
          <span className="audit-row__content-main">{rowContent(step, running, thinkOpen, nested)}</span>
          {hasChildren ? (
            <button
              type="button"
              className="audit-row__badge"
              aria-expanded={childrenOpen}
              aria-label={`${childrenOpen ? "收起" : "展开"} ${childCount} 个子步骤`}
              onClick={(event) => {
                // 徽标只切子行，不改变整行的选中
                event.stopPropagation();
                onToggleChildren(step.id);
              }}
              onKeyDown={(event) => event.stopPropagation()}
            >
              {childrenOpen ? "▾" : "▸"} {childCount}
            </button>
          ) : null}
        </span>
        <span className="audit-row__metrics">{rowMetrics(step, running)}</span>
      </div>
      {step.kind === "think" && thinkOpen ? <ThinkBlock id={thinkId} text={step.text ?? ""} /> : null}
    </>
  );
}

/**
 * memo 是 store 结构共享的兑现点：reducer 保证没变的 step 是同一个对象引用，
 * `selected` / `fresh` / `thinkOpen` 是原始值，`onActivate` 由 Ledger 用 useCallback 固定。
 * 没有 memo 的话每帧 SSE 都会重渲染全部行（大轮次 115 行）。
 */
export const LedgerRow = memo(LedgerRowImpl);
