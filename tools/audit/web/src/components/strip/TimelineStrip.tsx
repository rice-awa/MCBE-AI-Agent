/**
 * 时间概览条：三条泳道（user / model / tool）+ 三种投影 + 单击定位 / 拖选过滤。
 *
 * - 投影：`equal`（默认，每轮等宽）/ `duration`（轮宽 ∝ 耗时）/ `actual`（真实时间轴）。
 *   `equal` 与 `duration` 会把轮内超过 1s 的空档压成固定宽度并画斜纹带，
 *   否则一个 120s 超时轮会把轮内 1.7s 的真实活动压成几个像素。
 * - 运行中的步骤只画起始标记 + 虚线渐隐，**不画假进度**。
 * - hover 指示线 / 拖选选区 / 投影切换都不做动画；只有 tooltip 的出现与消失
 *   走 `opacity` + `transform`（transition，见 styles/strip.css）。
 */
import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent,
} from "react";
import { createPortal } from "react-dom";
import { Duration, KindTag } from "../atoms";
import { useFadeOnChange } from "../../hooks/useFadeOnChange";
import { fmtClock, fmtSeconds } from "../../format";
import type { StripMode, TrajectoryStep, TrajectoryTurn } from "../../types";
import "../../styles/strip.css";

/** 拖选区间。a/b ∈ [0,1]；stepIds 是与区间相交的步骤（含边界）。 */
export interface StripRange {
  a: number;
  b: number;
  stepIds: string[];
}

export interface TimelineStripProps {
  turns: TrajectoryTurn[];
  mode: StripMode;
  onModeChange: (mode: StripMode) => void;
  selectedStepId: string | null;
  onSelectStep: (stepId: string) => void;
  range: StripRange | null;
  onRangeChange: (range: StripRange | null) => void;
  /**
   * 服务端「此刻」，epoch 秒。运行中步骤在 `actual` 投影下按它画真实右端，
   * 轮内空档也能据此判断是不是空闲等待。拿不到时退回不压缩、不标带。
   */
  now?: number | null;
  className?: string;
}

type Lane = "user" | "model" | "tool";
/** 条的配色变体：泳道名 / sub（更淡）/ err（独立错误色）。 */
type MarkVariant = "user" | "model" | "tool" | "sub" | "err";

interface StripMark {
  step: TrajectoryStep;
  lane: Lane;
  variant: MarkVariant;
  /** 画布内的归一化位置，0..1。 */
  a: number;
  b: number;
  /** 运行中（t1 为 null 或 status === "running"）：只画起始标记 + 虚线渐隐。 */
  open: boolean;
  /** TTFT 段占比（0..1）；拿不到 ttft 时为 null，整条同色。 */
  ttftFrac: number | null;
}

interface StripWait {
  a: number;
  b: number;
  sec: number;
  turn: TrajectoryTurn;
}

interface StripLayout {
  marks: StripMark[];
  seps: number[];
  waits: StripWait[];
}

/* ── 布局常量 ──────────────────────────────────────────────────────────── */

/** 轮内空档超过这个秒数就压缩成固定宽度并标斜纹带。 */
const GAP_MAX = 1.0;
/** 压缩后的固定显示宽度（秒量级）。 */
const GAP_VIS = 0.12;
/** 单轮可见宽度的下限，避免整轮被压成 0。 */
const MIN_TURN_VIS = 0.05;
/** equal 投影的轮间间隙（归一化）。 */
const EQUAL_GAP = 0.02;
/** duration 投影的轮间间隙（秒量级，随总宽归一化）。 */
const DURATION_GAP = 0.4;

/** 运行中条的固定显示宽度（px）。是标记宽度，不是进度。 */
const OPEN_W = 44;
/** 零宽步骤（user 圆点 / 瞬时工具）命中与渲染的最小宽度（px）。 */
const MIN_HIT = 6;
const HIT_PAD = 2;
/** 按屏幕像素而非时间比例判断手势，窄屏和宽屏有相同的点击容差。 */
const DRAG_PX = 3;
const EPS = 1e-6;

/** 泳道纵向位置（px），必须与 styles/strip.css 的 `.strip-lane[data-lane]` 一致。 */
const LANE_TOP: Record<Lane, number> = { user: 4, model: 19, tool: 34 };
const LANE_H = 12;
const LANES: readonly Lane[] = ["user", "model", "tool"];

const MODES: readonly StripMode[] = ["equal", "duration", "actual"];
const MODE_LABEL: Record<StripMode, string> = { equal: "等宽", duration: "按耗时", actual: "实际时间" };
const MODE_HINT: Record<StripMode, string> = {
  equal: "每轮等宽，轮内按真实比例",
  duration: "每轮宽度与其耗时成正比",
  actual: "真实时间轴，轮间空闲会留白",
};

const clamp01 = (v: number) => (v < 0 ? 0 : v > 1 ? 1 : v);

function laneAt(y: number): Lane | null {
  for (const lane of LANES) {
    const top = LANE_TOP[lane];
    if (y >= top && y < top + LANE_H) return lane;
  }
  return null;
}

/* ── 布局 ──────────────────────────────────────────────────────────────── */

function turnT0(turn: TrajectoryTurn): number {
  if (!turn.steps.length) return turn.started_at;
  let min = Infinity;
  for (const s of turn.steps) if (s.t0 < min) min = s.t0;
  return Number.isFinite(min) ? min : turn.started_at;
}

function turnT1(turn: TrajectoryTurn, now: number | null): number {
  if (!turn.steps.length) return turn.ended_at ?? turn.started_at;
  let max = -Infinity;
  for (const s of turn.steps) {
    if (s.kind === "remind") continue;
    // 运行中的步骤右端是「此刻」——真实流逝的时间，不是假进度。
    const end = s.t1 ?? now ?? s.t0;
    if (end > max) max = end;
  }
  return Number.isFinite(max) ? max : turnT0(turn);
}

/** 泳道归属。think / answer 没有可画的时长，不进概览条。 */
function laneOf(step: TrajectoryStep): Lane | null {
  switch (step.kind) {
    case "user":
      return "user";
    case "model":
      return "model";
    case "script":
      return step.status === "error" ? "tool" : "model";
    case "tool":
    case "sub":
      return "tool";
    case "error":
      // error 步骤画在它所属的泳道：有 tool 字段 → tool 泳道，否则 model 泳道
      return step.tool ? "tool" : "model";
    default:
      return null;
  }
}

function variantOf(step: TrajectoryStep, lane: Lane): MarkVariant {
  if (step.status === "error") return "err";
  if (step.kind === "sub") return "sub";
  return lane;
}

interface TurnVis {
  /** step → 轮内可见时间轴上的 [a, b]（秒量级）。 */
  spans: Map<TrajectoryStep, { a: number; b: number }>;
  total: number;
  waits: { a: number; b: number; sec: number }[];
}

/**
 * 轮内投影：把超过 GAP_MAX 的空档压成 GAP_VIS，其余按真实比例。
 * 返回的是「可见秒数」而不是真实秒数——压缩后的轮宽用同一把尺子。
 */
function turnVis(turn: TrajectoryTurn, now: number | null): TurnVis {
  const steps = [...turn.steps].sort((x, y) => x.t0 - y.t0);
  const spans = new Map<TrajectoryStep, { a: number; b: number }>();
  const waits: { a: number; b: number; sec: number }[] = [];
  let prevEnd = turnT0(turn);
  let prevOpen = false;
  let vis = 0;
  for (const st of steps) {
    if (st.kind === "remind") continue;
    const gap = st.t0 - prevEnd;
    if (prevOpen) {
      // 上一步还没结束（t1 为 null）：这里不是「空闲等待」，只是结束时间未知，
      // 既不压缩成斜纹带，也不占宽度——否则会谎报一段不存在的等待。
    } else if (gap > GAP_MAX) {
      waits.push({ a: vis, b: vis + GAP_VIS, sec: gap });
      vis += GAP_VIS;
    } else {
      vis += Math.max(0, gap);
    }
    const end = st.t1 ?? now ?? st.t0;
    const d = Math.max(0, end - st.t0);
    spans.set(st, { a: vis, b: vis + d });
    vis += d;
    prevEnd = Math.max(prevEnd, end);
    prevOpen = st.t1 == null;
  }
  return { spans, total: Math.max(MIN_TURN_VIS, vis), waits };
}

function computeLayout(turns: TrajectoryTurn[], mode: StripMode, now: number | null): StripLayout {
  const marks: StripMark[] = [];
  const seps: number[] = [];
  const waits: StripWait[] = [];
  if (!turns.length) return { marks, seps, waits };

  const push = (step: TrajectoryStep, a: number, b: number) => {
    const lane = laneOf(step);
    if (!lane) return;
    const open = step.t1 == null || step.status === "running";
    const dur = (step.t1 ?? now ?? step.t0) - step.t0;
    marks.push({
      step,
      lane,
      variant: variantOf(step, lane),
      a,
      b,
      open,
      ttftFrac:
        !open && step.kind === "model" && step.ttft != null && step.ttft > 0 && dur > 0
          ? Math.min(1, step.ttft / dur)
          : null,
    });
  };

  if (mode === "actual") {
    const base = turnT0(turns[0]);
    let end = base;
    for (const t of turns) end = Math.max(end, turnT1(t, now));
    const total = Math.max(1, end - base);
    for (const t of turns) {
      seps.push(clamp01((turnT0(t) - base) / total));
      for (const st of t.steps) {
        push(
          st,
          clamp01((st.t0 - base) / total),
          clamp01(((st.t1 ?? now ?? st.t0) - base) / total),
        );
      }
    }
    return { marks, seps, waits };
  }

  const vis = turns.map((turn) => turnVis(turn, now));
  const boxes: { o: number; w: number }[] = [];
  if (mode === "equal") {
    const n = turns.length;
    // 间隙不能超过总宽的一半，否则 ≥51 轮时 w 会变成 0 / 负数。
    const gap = Math.min(EQUAL_GAP, 0.5 / n);
    const w = (1 - gap * (n - 1)) / n;
    for (let i = 0; i < n; i += 1) boxes.push({ o: i * (w + gap), w });
  } else {
    let acc = 0;
    const raw: { o: number; w: number }[] = [];
    for (const v of vis) {
      raw.push({ o: acc, w: v.total });
      acc += v.total + DURATION_GAP;
    }
    const total = Math.max(EPS, acc - DURATION_GAP);
    for (const b of raw) boxes.push({ o: b.o / total, w: b.w / total });
  }

  turns.forEach((turn, i) => {
    const v = vis[i];
    const box = boxes[i];
    seps.push(clamp01(box.o));
    for (const st of turn.steps) {
      const p = v.spans.get(st);
      if (!p) continue;
      push(st, box.o + (p.a / v.total) * box.w, box.o + (p.b / v.total) * box.w);
    }
    for (const wt of v.waits) {
      waits.push({
        a: box.o + (wt.a / v.total) * box.w,
        b: box.o + (wt.b / v.total) * box.w,
        sec: wt.sec,
        turn,
      });
    }
  });

  return { marks, seps, waits };
}

/* ── tooltip 内容 ─────────────────────────────────────────────────────── */

type TipTarget = { kind: "step"; step: TrajectoryStep } | { kind: "wait"; sec: number };

function StepTip({ step }: { step: TrajectoryStep }) {
  const ms = step.t1 != null ? (step.t1 - step.t0) * 1000 : null;
  const name = step.tool || step.model || step.code || (step.kind === "user" ? "玩家消息" : "");
  return (
    <>
      <div className="strip-tip-head">
        <KindTag kind={step.kind} />
        {name ? <span className="strip-tip-name">{name}</span> : null}
      </div>
      <dl className="strip-tip-rows">
        <dt>开始</dt>
        <dd>{fmtClock(step.t0, true)}</dd>
        <dt>结束</dt>
        <dd>{step.t1 != null ? fmtClock(step.t1, true) : "运行中"}</dd>
        <dt>耗时</dt>
        <dd>
          <Duration ms={ms} />
        </dd>
        {step.kind === "model" && step.ttft != null ? (
          <>
            <dt>TTFT</dt>
            <dd>{fmtSeconds(step.ttft)}</dd>
          </>
        ) : null}
      </dl>
    </>
  );
}

function WaitTip({ sec }: { sec: number }) {
  return (
    <>
      <div className="strip-tip-head">
        <span className="strip-tip-name">空闲等待</span>
      </div>
      <dl className="strip-tip-rows">
        <dt>时长</dt>
        <dd>{sec.toFixed(1)}s（已压缩显示）</dd>
      </dl>
    </>
  );
}

/* ── 组件 ─────────────────────────────────────────────────────────────── */

export function TimelineStrip({
  turns,
  mode,
  onModeChange,
  selectedStepId,
  onSelectStep,
  range,
  onRangeChange,
  now = null,
  className,
}: TimelineStripProps) {
  const layout = useMemo(() => computeLayout(turns, mode, now), [turns, mode, now]);

  const lineRef = useRef<HTMLDivElement>(null);
  const draftRef = useRef<HTMLDivElement>(null);
  const tipRef = useRef<HTMLDivElement>(null);
  const dragRef = useRef<{
    pointerId: number;
    startX: number;
    a: number;
    stepId: string | null;
  } | null>(null);
  const anchorRef = useRef<{ x: number; y: number; bottom: number } | null>(null);
  const tipKeyRef = useRef("");

  const [tip, setTip] = useState<{ open: boolean; target: TipTarget | null }>({ open: false, target: null });

  // 投影切换：画布整体交叉淡入，不去动画每根条的几何（那会让人读错时间轴）。
  const canvasFade = useFadeOnChange(mode);

  /** tooltip 用固定定位 + transform 摆位，不参与布局，也不做位移动画。 */
  const place = () => {
    const el = tipRef.current;
    const anchor = anchorRef.current;
    if (!el || !anchor) return;
    const tw = el.offsetWidth;
    const th = el.offsetHeight;
    const left = Math.min(window.innerWidth - tw - 8, Math.max(8, anchor.x + 12));
    const below = anchor.bottom + 6;
    const top = below + th > window.innerHeight ? Math.max(8, anchor.y - th - 10) : below;
    el.style.transform = `translate3d(${Math.round(left)}px, ${Math.round(top)}px, 0)`;
  };

  const hideTip = () => {
    tipKeyRef.current = "";
    setTip((prev) => (prev.open ? { open: false, target: prev.target } : prev));
    const line = lineRef.current;
    if (line) line.style.display = "none";
  };

  // tooltip 内容换了之后尺寸才准，渲染完再摆一次位置
  useLayoutEffect(place, [tip]);

  // 投影切换后旧 hover 结果不再对应同一批步骤，直接收起
  useEffect(() => {
    hideTip();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode]);

  /** 点击和悬停先取实际绘制在最上层的色块，再为极窄标记提供同泳道的命中容差。 */
  const findAt = (e: PointerEvent<HTMLDivElement>, rect: DOMRect, x: number): TipTarget | null => {
    const id = (e.target as HTMLElement).closest<HTMLElement>("[data-step-id]")?.dataset.stepId;
    const direct = id && layout.marks.find((m) => m.step.id === id);
    if (direct) return { kind: "step", step: direct.step };
    const wait = layout.waits.find((w) => x >= w.a && x <= w.b);
    if (wait) return { kind: "wait", sec: wait.sec };
    const lane = laneAt(e.clientY - rect.top);
    if (!lane) return null;
    let best: StripMark | null = null;
    let distance = HIT_PAD / rect.width;
    for (const m of layout.marks) {
      if (m.lane !== lane) continue;
      const [a, b] = markBounds(m, rect.width);
      const delta = Math.max(a - x, x - b, 0);
      if (delta <= distance) {
        best = m;
        distance = delta;
      }
    }
    return best ? { kind: "step", step: best.step } : null;
  };

  const onCanvasMove = (e: PointerEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    const x = clamp01((e.clientX - rect.left) / rect.width);
    const drag = dragRef.current;
    if (drag) {
      const draft = draftRef.current;
      if (!draft || drag.pointerId !== e.pointerId) return;
      draft.style.display = Math.abs(e.clientX - drag.startX) < DRAG_PX ? "none" : "block";
      draft.style.left = `${Math.min(drag.a, x) * 100}%`;
      draft.style.width = `${Math.abs(drag.a - x) * 100}%`;
      return;
    }
    if (e.pointerType === "touch") return;
    const line = lineRef.current;
    if (line) {
      line.style.display = "block";
      line.style.left = `${(x * 100).toFixed(3)}%`;
    }
    anchorRef.current = { x: e.clientX, y: e.clientY, bottom: rect.bottom };
    const hit = findAt(e, rect, x);
    const key = hit ? (hit.kind === "step" ? hit.step.id : `wait:${hit.sec.toFixed(3)}`) : "";
    if (key !== tipKeyRef.current) {
      tipKeyRef.current = key;
      setTip((prev) => ({ open: hit !== null, target: hit ?? prev.target }));
    }
    place();
  };

  const onCanvasDown = (e: PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0 || dragRef.current) return;
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    const a = clamp01((e.clientX - rect.left) / rect.width);
    const hit = findAt(e, rect, a);
    // 保留浏览器的默认失焦行为，搜索后点时间轴可立即用 Esc 和方向键。
    e.currentTarget.setPointerCapture(e.pointerId);
    dragRef.current = {
      pointerId: e.pointerId,
      startX: e.clientX,
      a,
      stepId: hit?.kind === "step" ? hit.step.id : null,
    };
    hideTip();
  };

  const cancelDrag = (e: PointerEvent<HTMLDivElement>) => {
    if (dragRef.current?.pointerId !== e.pointerId) return;
    dragRef.current = null;
    if (draftRef.current) draftRef.current.style.display = "none";
  };

  const onCanvasUp = (e: PointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== e.pointerId) return;
    cancelDrag(e);
    if (Math.abs(e.clientX - drag.startX) < DRAG_PX) {
      onRangeChange(null);
      if (drag.stepId) onSelectStep(drag.stepId);
      return;
    }
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    const x = clamp01((e.clientX - rect.left) / rect.width);
    const a = Math.min(drag.a, x);
    const b = Math.max(drag.a, x);
    const stepIds = layout.marks
      .filter((m) => {
        const [start, end] = markBounds(m, rect.width);
        return end >= a - EPS && start <= b + EPS;
      })
      .map((m) => m.step.id);
    onRangeChange({ a, b, stepIds });
  };

  const changeMode = (next: StripMode) => {
    if (next === mode) return;
    onModeChange(next);
    // 投影变了，旧区间在新的时间轴上不再对应同一批步骤
    onRangeChange(null);
  };

  const rootClass = ["strip-root", className ?? ""].filter(Boolean).join(" ");

  return (
    <div className={rootClass}>
      <div className="strip-bar">
        <div className="strip-seg" role="group" aria-label="时间投影">
          {MODES.map((m) => (
            <button
              key={m}
              type="button"
              aria-pressed={m === mode}
              title={MODE_HINT[m]}
              onClick={() => changeMode(m)}
            >
              {MODE_LABEL[m]}
            </button>
          ))}
        </div>
        <span className="strip-legend" aria-hidden="true">
          <span>
            <i className="strip-swatch strip-swatch--user" />
            玩家
          </span>
          <span>
            <i className="strip-swatch strip-swatch--model" />
            模型
          </span>
          <span>
            <i className="strip-swatch strip-swatch--tool" />
            工具
          </span>
          <span>
            <i className="strip-swatch strip-swatch--err" />
            失败
          </span>
        </span>
        {range ? (
          <span className="strip-filter-chip">
            已按时间过滤
            <button
              type="button"
              className="strip-filter-clear"
              aria-label="清除时间过滤"
              title="清除时间过滤"
              onClick={() => onRangeChange(null)}
            >
              ×
            </button>
          </span>
        ) : null}
      </div>

      {turns.length ? (
        <div className="strip">
          <div className="strip-labels" aria-hidden="true">
            {LANES.map((lane) => (
              <div key={lane} className="strip-lane-label" data-lane={lane}>
                {lane}
              </div>
            ))}
          </div>
          <div
            className={`strip-canvas${canvasFade}`}
            role="img"
            aria-label={`时间概览条：${turns.length} 轮，${layout.marks.length} 个可画步骤。单击步骤定位，拖选区间过滤。`}
            onPointerMove={onCanvasMove}
            onPointerLeave={hideTip}
            onPointerDown={onCanvasDown}
            onPointerUp={onCanvasUp}
            onPointerCancel={cancelDrag}
            onLostPointerCapture={cancelDrag}
            onContextMenu={(e) => {
              e.preventDefault();
              onRangeChange(null);
            }}
          >
            {LANES.map((lane) => (
              <div key={lane} className="strip-lane" data-lane={lane}>
                {layout.marks
                  .filter((m) => m.lane === lane)
                  .map((m) => (
                    <Mark key={m.step.id} mark={m} selected={m.step.id === selectedStepId} />
                  ))}
              </div>
            ))}
            {layout.seps.map((p, i) => (
              <i key={`sep-${i}`} className="strip-sep" style={{ left: `${(p * 100).toFixed(3)}%` }} />
            ))}
            {layout.waits.map((w, i) => (
              <i
                key={`wait-${i}`}
                className="strip-wait"
                data-sec={w.sec.toFixed(1)}
                style={{
                  left: `${(w.a * 100).toFixed(3)}%`,
                  width: `${((w.b - w.a) * 100).toFixed(3)}%`,
                }}
              />
            ))}
            {range ? (
              <i
                className="strip-sel"
                style={{
                  left: `${(range.a * 100).toFixed(3)}%`,
                  width: `${((range.b - range.a) * 100).toFixed(3)}%`,
                }}
              />
            ) : null}
            <i className="strip-sel strip-sel--draft" ref={draftRef} style={{ display: "none" }} />
            <i className="strip-hoverline" ref={lineRef} />
          </div>
        </div>
      ) : (
        <div className="strip-empty">暂无轨迹</div>
      )}

      {/* 浮层挂到 body：概览条在 .audit-view 里，那一层的 transform（淡入动画）
          会把 position:fixed 变成相对它定位，tooltip 就会漂走。 */}
      {createPortal(
        <div className="strip-tip" ref={tipRef} aria-hidden="true">
          <div className={`strip-tip-body${tip.open ? " is-open" : ""}`}>
            {tip.target?.kind === "step" ? (
              <StepTip step={tip.target.step} />
            ) : tip.target?.kind === "wait" ? (
              <WaitTip sec={tip.target.sec} />
            ) : null}
          </div>
        </div>,
        document.body,
      )}
    </div>
  );
}

/** 落在时间轴最右端的零宽条（常见：最后一轮的 error / user 步骤）改成右对齐，
 *  否则会被画布的 overflow:hidden 整个裁掉——错误色是关键信号，不能看不见。 */
const TAIL_EDGE = 0.005;
/** 运行中条的起始标记宽度（px），必须与 strip.css 的 `.strip-mark--open::before` 一致。 */
const OPEN_MARK_W = 3;

/** 与 Mark 的右端贴边规则一致，避免时间轴最右侧的瞬时错误无法框选。 */
function markBounds(mark: StripMark, width: number): [number, number] {
  const atEnd = mark.a > 1 - TAIL_EDGE;
  if (mark.open) {
    return atEnd ? [1 - OPEN_MARK_W / width, 1] : [mark.a, mark.a + OPEN_W / width];
  }
  const span = Math.max(mark.b - mark.a, MIN_HIT / width);
  return atEnd ? [1 - span, 1] : [mark.a, mark.a + span];
}

function Mark({ mark, selected }: { mark: StripMark; selected: boolean }) {
  const atEnd = mark.a > 1 - TAIL_EDGE;
  const classes = [
    "strip-mark",
    `strip-mark--${mark.variant}`,
    mark.open ? "strip-mark--open" : "",
    selected ? "is-selected" : "",
    atEnd ? "strip-mark--tail" : "",
  ]
    .filter(Boolean)
    .join(" ");
  const left = `${(mark.a * 100).toFixed(3)}%`;
  const width = `${(Math.max(0, mark.b - mark.a) * 100).toFixed(3)}%`;
  // 运行中的条宽度由 CSS 固定（标记宽度，不是进度），不随布局宽度变化；
  // 贴到右端时只保留起始标记，虚线被画布裁掉。
  const style = mark.open
    ? { left: atEnd ? `calc(100% - ${OPEN_MARK_W}px)` : left }
    : atEnd
      ? { right: 0, width }
      : { left, width };
  return (
    <i className={classes} data-step-id={mark.step.id} style={style}>
      {mark.ttftFrac != null ? (
        <i className="strip-ttft" style={{ width: `${(mark.ttftFrac * 100).toFixed(1)}%` }} />
      ) : null}
    </i>
  );
}
