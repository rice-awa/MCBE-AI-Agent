/**
 * ledger 组件的 harness 入口（仅本地验证，不进生产构建）。
 *
 * 外面套一个固定高度的滚动容器，模拟 App 拥有的那个容器；并提供
 * 折叠 / 选中 / 过滤（visibleStepIds + query）/「重播流式」四组交互。
 *
 * fixtures 里没有 think / sub 行，这里按 types.ts 的契约本地补几行（不改 fixtures.ts）。
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { Ledger } from "../src/components/ledger/Ledger";
import type { SessionSummary, TrajectoryStep, TrajectoryTurn } from "../src/types";
import { FIXTURE_SESSION, cloneTurns } from "./fixtures";
import { mount } from "./harness";

function extraSteps(turnNo: number, requestId: string, base: number): TrajectoryStep[] {
  // base 是第一个轮次的 started_at，fixture 的 t0/t1 都是绝对 epoch 秒
  const mk = (key: string, init: Omit<TrajectoryStep, "id" | "n" | "turn">): TrajectoryStep => ({
    ...init,
    id: `${requestId}:${init.kind}:${key}`,
    n: 0,
    turn: turnNo,
  });
  return [
    mk("think-1", {
      kind: "think",
      status: "ok",
      t0: base + 0.02,
      t1: null, // 后端没有 block 级时钟
      text: "玩家要位置和周围环境。\n先拿玩家快照（坐标 / 维度 / 生命值），再拿准星方块，\n最后按半径找实体。\n三个都是只读工具，可以并行……不过这个 provider 不支持并行调用，那就顺序来。",
    }),
    mk("sub-1", {
      kind: "sub",
      status: "ok",
      t0: base + 0.781,
      t1: base + 0.787,
      tool: "get_player_snapshot",
      channel: "http",
      call_id: "call_00_rMndbTDNJ1SYkREroB1x9404",
      args: {},
      result: { status: "ok", data: { pos: [12.5, 64, -3.2] } },
    }),
  ];
}

function withExtras(): TrajectoryTurn[] {
  const turns = cloneTurns();
  const first = turns[0];
  if (!first) return turns;
  const extra = extraSteps(1, first.request_id, first.started_at);
  // think 插在 user 之后、第一个 model 之前；sub 插在第一个 tool 之后
  const userIdx = first.steps.findIndex((s) => s.kind === "user");
  first.steps.splice(userIdx + 1, 0, extra[0]!);
  const toolIdx = first.steps.findIndex((s) => s.kind === "tool");
  first.steps.splice(toolIdx + 1, 0, extra[1]!);
  let n = 0;
  for (const turn of turns) for (const step of turn.steps) step.n = ++n;
  return turns;
}

const SESSION: SessionSummary = { ...FIXTURE_SESSION };

const btn = {
  height: 26,
  padding: "0 10px",
  border: "1px solid var(--border)",
  borderRadius: "var(--radius-md)",
  background: "var(--surface)",
  color: "var(--text-2)",
  fontSize: 12,
} as const;

function Harness() {
  const [turns, setTurns] = useState<TrajectoryTurn[]>(withExtras);
  const [selectedStepId, setSelectedStepId] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(() => new Set());
  const [visibleStepIds, setVisibleStepIds] = useState<ReadonlySet<string> | null>(null);
  const [query, setQuery] = useState("");
  const [replaying, setReplaying] = useState(false);
  const timers = useRef<number[]>([]);
  const visibleRef = useRef<string[]>([]);
  const [visibleCount, setVisibleCount] = useState(0);
  const scroller = useRef<HTMLDivElement>(null);

  useEffect(() => () => timers.current.forEach((t) => window.clearTimeout(t)), []);

  const toggleTurn = useCallback((requestId: string) => {
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(requestId)) next.delete(requestId);
      else next.add(requestId);
      return next;
    });
  }, []);

  const onVisibleStepsChange = useCallback((ids: string[]) => {
    visibleRef.current = ids;
    setVisibleCount(ids.length);
    // eslint-disable-next-line no-console
    console.info("[harness] visible steps:", ids.length);
  }, []);

  /** 模拟 App 的 ↑↓ 键盘导航：按 Ledger 上报的可见行顺序往后选。 */
  const selectNext = useCallback(() => {
    const ids = visibleRef.current;
    if (ids.length === 0) return;
    const index = selectedStepId === null ? -1 : ids.indexOf(selectedStepId);
    setSelectedStepId(ids[(index + 1) % ids.length]!);
  }, [selectedStepId]);

  /** 往运行中的轮次追加步骤，并把 t1 从 null 改成有值。 */
  const replay = useCallback(() => {
    if (replaying) return;
    setReplaying(true);
    const at = (ms: number, fn: () => void) => {
      timers.current.push(window.setTimeout(fn, ms));
    };

    at(300, () => {
      setTurns((prev) => {
        const next = JSON.parse(JSON.stringify(prev)) as TrajectoryTurn[];
        const turn = next[1];
        if (!turn) return prev;
        const tool = turn.steps.find((s) => s.kind === "tool" && s.t1 === null);
        if (tool) {
          tool.status = "ok";
          tool.t1 = tool.t0 + 1.42;
          tool.result = { status: "ok", data: { result: "Teleported 3 entities" } };
        }
        const model = turn.steps[turn.steps.length - 1];
        if (model && model.kind === "model") {
          model.status = "ok";
          model.t1 = model.t0 + 0.66;
          model.ttft = 0.4;
          model.tokens = { in: 498, out: 41, reasoning: 0 };
          model.finish = "tool_calls";
          model.tool_names = ["find_entities"];
        }
        return next;
      });
    });

    at(900, () => {
      setTurns((prev) => {
        const next = JSON.parse(JSON.stringify(prev)) as TrajectoryTurn[];
        const turn = next[1];
        if (!turn) return prev;
        const last = turn.steps[turn.steps.length - 1];
        const base = last ? (last.t1 ?? last.t0) : turn.started_at;
        const mk = (key: string, init: Omit<TrajectoryStep, "id" | "n" | "turn">): TrajectoryStep => ({
          ...init,
          id: `${turn.request_id}:${init.kind}:${key}`,
          n: 0,
          turn: 2,
        });
        turn.steps.push(
          mk("call_00_live0000000000000002", {
            kind: "tool",
            status: "ok",
            t0: base + 0.02,
            t1: base + 0.05,
            tool: "find_entities",
            channel: "server",
            call_id: "call_00_live0000000000000002",
            args: { radius: 16, type: "minecraft:cow" },
            result: { status: "ok", data: { count: 3 } },
          }),
        );
        turn.steps.push(
          mk("chat-live-03", {
            kind: "model",
            status: "running",
            t0: base + 0.06,
            t1: null,
            model: "deepseek-v4-flash",
            provider: "main",
            ttft: null,
            tokens: null,
            tool_names: [],
          }),
        );
        let n = 0;
        for (const t of next) for (const s of t.steps) s.n = ++n;
        return next;
      });
    });

    at(2100, () => {
      setTurns((prev) => {
        const next = JSON.parse(JSON.stringify(prev)) as TrajectoryTurn[];
        const turn = next[1];
        if (!turn) return prev;
        const model = turn.steps[turn.steps.length - 1];
        if (model && model.kind === "model") {
          model.status = "ok";
          model.t1 = model.t0 + 1.62;
          model.ttft = 0.48;
          model.tokens = { in: 730, out: 96, reasoning: 0 };
          model.finish = "stop";
        }
        turn.status = "ok";
        turn.ended_at = turn.steps[turn.steps.length - 1]?.t1 ?? null;
        turn.duration_ms = turn.ended_at == null ? null : Math.round((turn.ended_at - turn.started_at) * 1000);
        return next;
      });
      setReplaying(false);
    });
  }, [replaying]);

  const rangeFilter = useCallback(() => {
    setVisibleStepIds((prev) => {
      if (prev) return null;
      // 假装概览条拖选了「第一个轮次的前半段」
      const first = turns[0];
      if (!first) return null;
      return new Set(first.steps.slice(0, 5).map((s) => s.id));
    });
  }, [turns]);

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", background: "var(--bg)" }}>
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          gap: 8,
          padding: "8px 12px",
          background: "var(--surface)",
          borderBottom: "1px solid var(--border)",
        }}
      >
        <button type="button" style={btn} onClick={() => toggleTurn("req-1")}>
          折叠 / 展开 Turn 1
        </button>
        <button type="button" style={btn} onClick={rangeFilter}>
          {visibleStepIds ? "清除区间" : "时间区间过滤"}
        </button>
        <button type="button" style={btn} onClick={selectNext}>
          选中下一步
        </button>
        <button type="button" style={btn} onClick={replay} disabled={replaying}>
          重播流式
        </button>
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="搜索步骤…"
          aria-label="搜索步骤"
          style={{
            height: 26,
            padding: "0 8px",
            border: "1px solid var(--border)",
            borderRadius: "var(--radius-md)",
            background: "var(--surface-2)",
            color: "var(--text)",
            fontSize: 12,
            minWidth: 140,
          }}
        />
        <span style={{ marginLeft: "auto", color: "var(--text-3)", fontSize: 11.5 }}>
          可见 {visibleCount} 步 · 选中：{selectedStepId ?? "—"}
        </span>
      </div>

      {/* App 拥有的滚动容器；Ledger 只把轮次头 sticky 到它上面 */}
      <div
        ref={scroller}
        style={{ flex: 1, minHeight: 0, overflow: "auto", background: "var(--surface)" }}
      >
        <Ledger
          turns={turns}
          session={SESSION}
          selectedStepId={selectedStepId}
          onSelectStep={setSelectedStepId}
          collapsedTurnIds={collapsed}
          onToggleTurn={toggleTurn}
          visibleStepIds={visibleStepIds}
          query={query}
          onVisibleStepsChange={onVisibleStepsChange}
        />
      </div>
    </div>
  );
}

mount(<Harness />);
