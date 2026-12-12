import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { stepSearchText } from "../../format";
import type { SessionSummary, TrajectoryStep, TrajectoryTurn } from "../../types";
import { LedgerRow } from "./LedgerRow";
import { TurnHeader } from "./TurnHeader";
import "../../styles/ledger.css";

export interface LedgerProps {
  turns: TrajectoryTurn[];
  session: SessionSummary;
  selectedStepId: string | null;
  onSelectStep: (stepId: string) => void;
  /** 受控折叠，key 是 turn.request_id */
  collapsedTurnIds: ReadonlySet<string>;
  onToggleTurn: (requestId: string) => void;
  /** 来自概览条拖选或搜索；null = 不过滤 */
  visibleStepIds: ReadonlySet<string> | null;
  query: string;
  /** 可见行顺序变化时上报，供 App 做 ↑↓ 键盘导航 */
  onVisibleStepsChange?: (stepIds: string[]) => void;
  /**
   * 最近一次选中是谁触发的。`keyboard`（↑↓）时行底色瞬时切换，
   * `pointer`（点击 / Enter）时走 --dur-fast 的颜色过渡——见 styles/ledger.css。
   */
  selectBy?: "pointer" | "keyboard";
  className?: string;
}

/** 与 ledger.css 里 `.audit-row--fresh::after` 的 `audit-fade-out` 时长一致。 */
const FRESH_MS = 1600;

function sessionKeyOf(session: SessionSummary): string {
  return `${session.player}\u0000${session.conversation}`;
}

interface TurnView {
  turn: TrajectoryTurn;
  /** 顶层行：sub 子行已经摘出去，挂在父行下面。 */
  rows: TrajectoryStep[];
  /** 父行 `step.id` → 挂在它下面的 sub 行（保持时间顺序）。过滤时为空。 */
  childrenByParent: Map<string, TrajectoryStep[]>;
  turnNo: number;
}

/**
 * 账本：轮次头 + 行。
 *
 * - **不建滚动容器**：滚动容器与跟随尾部由 App 拥有，轮次头 `position: sticky` 相对它。
 * - `sub` 行按 `parent_span_id` 嵌套到 `tool` / `model` 父行下（默认折叠）；解析不到父行的
 *   sub（如 MCP 握手汇总行）照常平铺。
 * - 过滤（`visibleStepIds` 非 null 或 `query` 非空）时隐藏不匹配的行与空轮次，并**忽略折叠**；
 *   此时命中的行（含 sub）平铺显示，不因为嵌套被藏起来。
 * - 新行进入动效由内部记账：首次挂载 / 换会话不动画，之后新出现的 step id 才动画。
 */
export function Ledger({
  turns,
  session,
  selectedStepId,
  onSelectStep,
  collapsedTurnIds,
  onToggleTurn,
  visibleStepIds,
  query,
  onVisibleStepsChange,
  selectBy = "pointer",
  className,
}: LedgerProps) {
  const [expandedThinkIds, setExpandedThinkIds] = useState<ReadonlySet<string>>(() => new Set());
  const [expandedChildIds, setExpandedChildIds] = useState<ReadonlySet<string>>(() => new Set());
  const [freshIds, setFreshIds] = useState<ReadonlySet<string>>(() => new Set());
  /** 已见过的 step id；null = 还没建立基线（首次挂载）。 */
  const seenRef = useRef<Set<string> | null>(null);
  const sessionKeyRef = useRef<string | null>(null);
  const freshTimersRef = useRef<Map<string, number>>(new Map());

  const trimmedQuery = query.trim();
  const needle = trimmedQuery.toLowerCase();
  const filtering = visibleStepIds !== null || needle.length > 0;
  const key = sessionKeyOf(session);

  // ── 新行进入：只给「之后新出现」的 id 加 fresh ──────────────────────────
  useEffect(() => {
    const ids: string[] = [];
    for (const turn of turns) for (const step of turn.steps) ids.push(step.id);

    if (seenRef.current === null || sessionKeyRef.current !== key) {
      // 首次挂载或换了会话：整批视为已知，不做进入动画
      seenRef.current = new Set(ids);
      sessionKeyRef.current = key;
      for (const timer of freshTimersRef.current.values()) window.clearTimeout(timer);
      freshTimersRef.current.clear();
      setFreshIds((prev) => (prev.size === 0 ? prev : new Set()));
      return;
    }

    const seen = seenRef.current;
    const fresh: string[] = [];
    for (const id of ids) {
      if (!seen.has(id)) {
        seen.add(id);
        fresh.push(id);
      }
    }
    if (fresh.length === 0) return;

    setFreshIds((prev) => {
      const next = new Set(prev);
      for (const id of fresh) next.add(id);
      return next;
    });
    for (const id of fresh) {
      const timer = window.setTimeout(() => {
        freshTimersRef.current.delete(id);
        setFreshIds((prev) => {
          if (!prev.has(id)) return prev;
          const next = new Set(prev);
          next.delete(id);
          return next;
        });
      }, FRESH_MS);
      freshTimersRef.current.set(id, timer);
    }
  }, [turns, key]);

  useEffect(() => {
    const timers = freshTimersRef.current;
    return () => {
      for (const timer of timers.values()) window.clearTimeout(timer);
      timers.clear();
    };
  }, []);

  // ── 过滤 / 分组 / 嵌套 ──────────────────────────────────────────────────
  const turnViews = useMemo<TurnView[]>(() => {
    const out: TurnView[] = [];
    turns.forEach((turn, index) => {
      const childrenByParent = new Map<string, TrajectoryStep[]>();
      let rows: TrajectoryStep[];
      if (filtering) {
        // 过滤时平铺：命中的 sub 与父行各自成行，命中行不因为嵌套被藏起来。
        rows = turn.steps.filter(
          (step) =>
            (visibleStepIds === null || visibleStepIds.has(step.id)) &&
            (needle === "" || stepSearchText(step).includes(needle)),
        );
      } else {
        // 非过滤：sub 行按 parent_span_id 挂到本轮 tool / model 行下，从顶层行里摘掉。
        const stepIdBySpan = new Map<string, string>();
        for (const step of turn.steps) {
          if ((step.kind === "tool" || step.kind === "model") && step.span_id) {
            stepIdBySpan.set(step.span_id, step.id);
          }
        }
        const childIds = new Set<string>();
        for (const step of turn.steps) {
          if (step.kind !== "sub" || !step.parent_span_id) continue;
          const parentStepId = stepIdBySpan.get(step.parent_span_id);
          if (parentStepId === undefined) continue;
          const siblings = childrenByParent.get(parentStepId);
          if (siblings) siblings.push(step);
          else childrenByParent.set(parentStepId, [step]);
          childIds.add(step.id);
        }
        rows = childIds.size === 0 ? turn.steps : turn.steps.filter((step) => !childIds.has(step.id));
      }
      if (filtering && rows.length === 0) return;
      out.push({ turn, rows, childrenByParent, turnNo: turn.steps[0]?.turn ?? index + 1 });
    });
    return out;
  }, [turns, filtering, visibleStepIds, needle]);

  /** 实际渲染出来的行（折叠的轮次、折叠的子行都不计入，↑↓ 不该跳进看不见的行）。 */
  const visibleIds = useMemo(() => {
    const out: string[] = [];
    for (const view of turnViews) {
      if (!filtering && collapsedTurnIds.has(view.turn.request_id)) continue;
      for (const step of view.rows) {
        out.push(step.id);
        if (!expandedChildIds.has(step.id)) continue;
        const children = view.childrenByParent.get(step.id);
        if (children) for (const child of children) out.push(child.id);
      }
    }
    return out;
  }, [turnViews, filtering, collapsedTurnIds, expandedChildIds]);

  const visibleKey = visibleIds.join("\u0000");
  const callbackRef = useRef(onVisibleStepsChange);
  const lastVisibleKeyRef = useRef<string | null>(null);

  useEffect(() => {
    callbackRef.current = onVisibleStepsChange;
  }, [onVisibleStepsChange]);

  useEffect(() => {
    if (lastVisibleKeyRef.current === visibleKey) return;
    lastVisibleKeyRef.current = visibleKey;
    callbackRef.current?.(visibleIds);
  }, [visibleKey, visibleIds]);

  const toggleThink = useCallback((stepId: string) => {
    setExpandedThinkIds((prev) => {
      const next = new Set(prev);
      if (next.has(stepId)) next.delete(stepId);
      else next.add(stepId);
      return next;
    });
  }, []);

  const toggleChildren = useCallback((stepId: string) => {
    setExpandedChildIds((prev) => {
      const next = new Set(prev);
      if (next.has(stepId)) next.delete(stepId);
      else next.add(stepId);
      return next;
    });
  }, []);

  const activate = useCallback(
    (step: TrajectoryStep) => {
      onSelectStep(step.id);
      if (step.kind === "think") toggleThink(step.id);
    },
    [onSelectStep, toggleThink],
  );

  const shown = visibleIds.length;

  return (
    <div
      className={["audit-ledger", className ?? ""].filter(Boolean).join(" ")}
      data-select-by={selectBy}
    >
      {filtering ? (
        <div className="audit-ledger__hint">
          已过滤：显示 {shown} 步
          {trimmedQuery ? ` · 搜索「${trimmedQuery}」` : ""}
          {visibleStepIds !== null ? " · 时间区间" : ""}
        </div>
      ) : null}
      {filtering && shown === 0 ? (
        <div className="audit-ledger__empty">
          没有匹配的步骤{trimmedQuery ? `（搜索：${trimmedQuery}）` : ""}
        </div>
      ) : null}

      {turnViews.map((view) => {
        const folded = !filtering && collapsedTurnIds.has(view.turn.request_id);
        return (
          <section
            key={view.turn.request_id}
            id={`turn-${view.turn.request_id}`}
            className={["audit-turn", folded ? "audit-turn--folded" : ""].filter(Boolean).join(" ")}
          >
            <TurnHeader
              turn={view.turn}
              turnNo={view.turnNo}
              stepCount={view.rows.length}
              collapsed={folded}
              onToggle={() => onToggleTurn(view.turn.request_id)}
            />
            {/* 折叠用手风琴：内容始终挂载，靠 grid-template-rows 0fr → 1fr 过渡。
                收起时加 inert，0 高度的行既不可点也不进 tab 顺序。 */}
            <div className="audit-turn__wrap">
              <div className="audit-turn__body" inert={folded}>
                {view.rows.map((step) => {
                  const children = view.childrenByParent.get(step.id);
                  const childrenOpen = children !== undefined && expandedChildIds.has(step.id);
                  return (
                    <Fragment key={step.id}>
                      <LedgerRow
                        step={step}
                        selected={step.id === selectedStepId}
                        fresh={freshIds.has(step.id)}
                        thinkOpen={expandedThinkIds.has(step.id)}
                        onActivate={activate}
                        childCount={children?.length}
                        childrenOpen={childrenOpen}
                        onToggleChildren={children ? () => toggleChildren(step.id) : undefined}
                      />
                      {childrenOpen
                        ? children.map((child) => (
                            <LedgerRow
                              key={child.id}
                              step={child}
                              selected={child.id === selectedStepId}
                              fresh={freshIds.has(child.id)}
                              thinkOpen={false}
                              onActivate={activate}
                              nested
                            />
                          ))
                        : null}
                    </Fragment>
                  );
                })}
              </div>
            </div>
          </section>
        );
      })}
    </div>
  );
}
