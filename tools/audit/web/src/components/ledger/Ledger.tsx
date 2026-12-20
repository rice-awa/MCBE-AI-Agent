import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { stepSearchText } from "../../format";
import type { SessionSummary, TrajectoryStep, TrajectoryTurn } from "../../types";
import { toolSummary } from "../../summary";
import { expandPath, groupSteps, visibleRows, type Row } from "./groups";
import { LedgerRow } from "./LedgerRow";
import { TurnHeader } from "./TurnHeader";
import "../../styles/ledger.css";

export interface LedgerProps {
  turns: TrajectoryTurn[];
  session: SessionSummary;
  selectedStepId: string | null;
  /** 每次定位都是一个新对象，即使重复点击同一条。 */
  revealStep?: { id: string } | null;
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

/** needle 已去首尾空白并转为小写。原始内容和行内生成的摘要都可检索。 */
export function matchesSearch(step: TrajectoryStep, needle: string): boolean {
  return !needle || stepSearchText(step).includes(needle) ||
    (step.kind === "tool" && toolSummary(step).toLowerCase().includes(needle));
}

interface TurnView {
  turn: TrajectoryTurn;
  rows: Row[];
  turnNo: number;
}

/**
 * 账本：轮次头 + 行。
 *
 * - **不建滚动容器**：滚动容器与跟随尾部由 App 拥有，轮次头 `position: sticky` 相对它。
 * - 以模型请求分组思考与工具，工具下可再挂子调用。无确定关系的步骤保持平铺。
 * - 过滤（`visibleStepIds` 非 null 或 `query` 非空）时隐藏不匹配的行与空轮次，并**忽略折叠**；
 *   此时命中的行（含 sub）平铺显示，不因为嵌套被藏起来。
 * - 新行进入动效由内部记账：首次挂载 / 换会话不动画，之后新出现的 step id 才动画。
 */
export function Ledger({
  turns,
  session,
  selectedStepId,
  revealStep = null,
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
  const [collapsedGroups, setCollapsedGroups] = useState<ReadonlySet<string>>(() => new Set());
  const [lastReveal, setLastReveal] = useState(revealStep);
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
  const grouped = useMemo<TurnView[]>(() => {
    const out: TurnView[] = [];
    turns.forEach((turn, index) => {
      const steps = filtering ? turn.steps.filter(step =>
        (visibleStepIds === null || visibleStepIds.has(step.id)) && matchesSearch(step, needle),
      ) : turn.steps;
      if (filtering && !steps.length) return;
      const rows = filtering
        ? steps.map(step => ({ step, depth: 0, children: [] }))
        : groupSteps(steps);
      out.push({ turn, rows, turnNo: turn.steps[0]?.turn ?? index + 1 });
    });
    return out;
  }, [turns, filtering, visibleStepIds, needle]);

  // 在提交 DOM 前展开祖先，使 App 测量定位时目标已经可见。用户之后仍能手动折叠。
  if (revealStep !== lastReveal) {
    setLastReveal(revealStep);
    if (revealStep && collapsedGroups.size) {
      const next = new Set(collapsedGroups);
      // 搜索时行是平铺的，仍需展开原始层级，否则清除搜索后选中行又会消失。
      const target = grouped.find(view => view.turn.steps.some(step => step.id === revealStep.id));
      if (target) expandPath(filtering ? groupSteps(target.turn.steps) : target.rows, revealStep.id, next);
      if (next.size !== collapsedGroups.size) setCollapsedGroups(next);
    }
  }

  const turnViews = useMemo(() => grouped.map(view => {
    const folded = !filtering && collapsedTurnIds.has(view.turn.request_id);
    return { ...view, folded, rows: folded ? [] : visibleRows(view.rows, collapsedGroups) };
  }), [grouped, filtering, collapsedTurnIds, collapsedGroups]);
  const visibleIds = useMemo(() => turnViews.flatMap(view =>
    view.rows.map(row => row.step.id)), [turnViews]);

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
    setCollapsedGroups((prev) => {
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
        const { folded } = view;
        return (
          <section
            key={view.turn.request_id}
            id={`turn-${view.turn.request_id}`}
            className={["audit-turn", folded ? "audit-turn--folded" : ""].filter(Boolean).join(" ")}
          >
            <TurnHeader
              turn={view.turn}
              turnNo={view.turnNo}
              collapsed={folded}
              onToggle={() => onToggleTurn(view.turn.request_id)}
            />
            {!folded && (
              <div className="audit-turn__body">
                {view.rows.map(({ step, children, depth }) => (
                  <LedgerRow
                    key={step.id}
                    step={step}
                    selected={step.id === selectedStepId}
                    fresh={freshIds.has(step.id)}
                    thinkOpen={expandedThinkIds.has(step.id)}
                    onActivate={activate}
                    childCount={children.length}
                    childrenOpen={!collapsedGroups.has(step.id)}
                    onToggleChildren={toggleChildren}
                    depth={depth}
                  />
                ))}
              </div>
            )}
          </section>
        );
      })}
    </div>
  );
}
