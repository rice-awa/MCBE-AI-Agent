/**
 * harness 入口：时间概览条（TimelineStrip）。
 *
 * 覆盖：三种投影切换 / hover tooltip / 单击定位 / 拖选 / 右键清除 / 追加 120s 超时轮
 * （验证轮内空闲压缩与斜纹带）/ 让第二轮进入运行中（验证不画假进度）。
 * 假数据用 dev/fixtures.ts 的 cloneTurns()，不够用的在本地补。
 */
import { useEffect, useState } from "react";
import { mount } from "./harness";
import { cloneTurns, FIXTURE_BASE } from "./fixtures";
import { TimelineStrip, type StripRange } from "../src/components/strip/TimelineStrip";
import type { StripMode, TrajectoryStep, TrajectoryTurn } from "../src/types";

/** 追加一轮 120s 超时轮：真实活动只有 ~1.7s，中间夹着一段 100s+ 的空闲等待。 */
function timeoutTurn(base: number): TrajectoryTurn {
  const steps: TrajectoryStep[] = [
    {
      id: "req-4:user:0", n: 0, turn: 4, kind: "user", status: "ok",
      t0: base, t1: base, text: "把整个世界的方块都数一遍",
    },
    {
      id: "req-4:model:chat-t1", n: 0, turn: 4, kind: "model", status: "ok",
      t0: base + 0.05, t1: base + 0.71, model: "deepseek-v4-flash", provider: "main", ttft: 0.36,
      tokens: { in: 420, out: 39, reasoning: 0 }, cost: 0.00018, finish: "tool_calls",
      response_id: "chat-t1", tool_names: ["get_player_snapshot"],
    },
    {
      id: "req-4:tool:call-t1", n: 0, turn: 4, kind: "tool", status: "ok",
      t0: base + 0.72, t1: base + 0.741, tool: "get_player_snapshot", channel: "server",
      call_id: "call-t1", args: {}, result: { status: "ok" },
    },
    {
      id: "req-4:sub:sub-t1", n: 0, turn: 4, kind: "sub", status: "ok",
      t0: base + 0.72, t1: base + 0.736, tool: "get_player_snapshot", channel: "http",
      call_id: "call-t1", parent_span_id: "span-t1",
    },
    {
      id: "req-4:model:chat-t2", n: 0, turn: 4, kind: "model", status: "ok",
      t0: base + 0.75, t1: base + 1.69, model: "deepseek-v4-flash", provider: "main", ttft: 0.41,
      tokens: { in: 660, out: 214, reasoning: 0 }, cost: 0.00058, finish: "stop",
      response_id: "chat-t2", tool_names: [],
    },
    {
      id: "req-4:answer:0", n: 0, turn: 4, kind: "answer", status: "ok",
      t0: base + 1.69, t1: base + 1.69, text: "开始数了……",
    },
    {
      id: "req-4:error:0", n: 0, turn: 4, kind: "error", status: "error",
      t0: base + 120.1, t1: base + 120.1, code: "TIMEOUT", message: "Agent 运行超过 120s",
    },
  ];
  const started = base;
  const ended = base + 120.1;
  return {
    request_id: "req-4",
    trace_id: "01a24a83f568a13cd0a7e6f69e0fee04",
    status: "error",
    started_at: started,
    ended_at: ended,
    duration_ms: Math.round((ended - started) * 1000),
    error_code: "TIMEOUT",
    error_message: "Agent 运行超过 120s",
    input_tokens: 1080,
    output_tokens: 253,
    steps,
  };
}

/** 把第 2 轮整轮改成运行中：最后一步 t1 置空、状态置 running。 */
function makeRunning(turns: TrajectoryTurn[]): TrajectoryTurn[] {
  const next = turns.map((t) => ({ ...t, steps: t.steps.map((s) => ({ ...s })) }));
  const t2 = next[1];
  if (!t2) return next;
  t2.status = "running";
  t2.ended_at = null;
  t2.duration_ms = null;
  for (const s of t2.steps) {
    if (s.kind === "tool" || s.id.endsWith("chat-live-02")) {
      s.status = "running";
      s.t1 = null;
      s.result = undefined;
      s.ttft = null;
      s.tokens = null;
      s.cost = null;
      s.finish = null;
      s.response_id = null;
    }
  }
  return next;
}

/** 把第 2 轮补完成：填上 t1 与终态字段。 */
function makeComplete(turns: TrajectoryTurn[]): TrajectoryTurn[] {
  const next = turns.map((t) => ({ ...t, steps: t.steps.map((s) => ({ ...s })) }));
  const t2 = next[1];
  if (!t2) return next;
  for (const s of t2.steps) {
    if (s.kind === "tool") {
      s.status = "ok";
      s.t1 = s.t0 + 0.06;
      s.result = { status: "ok", data: { moved: 3 } };
    }
    if (s.id.endsWith("chat-live-02")) {
      s.status = "ok";
      s.t1 = s.t0 + 1.12;
      s.ttft = 0.52;
      s.tokens = { in: 640, out: 128, reasoning: 0 };
      s.cost = 0.0004;
      s.finish = "stop";
      s.response_id = "chat-live-02";
    }
  }
  const started = Math.min(...t2.steps.map((s) => s.t0));
  const ended = Math.max(...t2.steps.map((s) => s.t1 ?? s.t0));
  t2.status = "ok";
  t2.ended_at = ended;
  t2.duration_ms = Math.round((ended - started) * 1000);
  return next;
}

function renumber(turns: TrajectoryTurn[]): TrajectoryTurn[] {
  let n = 0;
  for (const t of turns) for (const s of t.steps) s.n = ++n;
  return turns;
}

function Harness() {
  const [turns, setTurns] = useState<TrajectoryTurn[]>(() => cloneTurns());
  const [mode, setMode] = useState<StripMode>("equal");
  const [selected, setSelected] = useState<string | null>(null);
  const [range, setRange] = useState<StripRange | null>(null);
  const [withTimeout, setWithTimeout] = useState(false);
  const [secondRunning, setSecondRunning] = useState(true);
  const [log, setLog] = useState<string[]>([]);

  const push = (line: string) => setLog((prev) => [line, ...prev].slice(0, 6));

  useEffect(() => {
    let next = cloneTurns();
    if (withTimeout) next = renumber([...next, timeoutTurn(FIXTURE_BASE + 420)]);
    next = secondRunning ? makeRunning(next) : makeComplete(next);
    setTurns(next);
  }, [withTimeout, secondRunning]);

  return (
    <div style={{ padding: 24, display: "grid", gap: 16, maxWidth: 1180 }}>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
        <label style={{ display: "inline-flex", gap: 6, alignItems: "center", fontSize: 12 }}>
          <input
            type="checkbox"
            checked={withTimeout}
            onChange={(e) => setWithTimeout(e.target.checked)}
          />
          追加 120s 超时轮
        </label>
        <label style={{ display: "inline-flex", gap: 6, alignItems: "center", fontSize: 12 }}>
          <input
            type="checkbox"
            checked={secondRunning}
            onChange={(e) => setSecondRunning(e.target.checked)}
          />
          让第二轮进入运行中
        </label>
        <span className="audit-mono" style={{ fontSize: 11, color: "var(--text-3)" }}>
          mode={mode} range={range ? `${range.a.toFixed(3)}–${range.b.toFixed(3)} (${range.stepIds.length} 步)` : "null"}
        </span>
      </div>

      <div style={{ border: "1px solid var(--border)", borderRadius: 8, overflow: "hidden" }}>
        <TimelineStrip
          turns={turns}
          mode={mode}
          onModeChange={(m) => {
            setMode(m);
            push(`mode → ${m}`);
          }}
          selectedStepId={selected}
          onSelectStep={(id) => {
            setSelected(id);
            push(`select → ${id}`);
          }}
          range={range}
          onRangeChange={(r) => {
            setRange(r);
            push(r ? `range ${r.a.toFixed(3)}–${r.b.toFixed(3)} · ${r.stepIds.length} 步` : "range → null");
          }}
        />
      </div>

      <div
        style={{
          fontSize: 11.5,
          color: "var(--text-2)",
          border: "1px solid var(--border)",
          borderRadius: 8,
          padding: "10px 12px",
          background: "var(--surface)",
        }}
      >
        <div style={{ fontWeight: 600, marginBottom: 6 }}>按区间过滤后的步骤（模拟账本）</div>
        {range ? (
          <ol className="audit-mono" style={{ margin: 0, paddingLeft: 20 }}>
            {turns
              .flatMap((t) => t.steps)
              .filter((s) => range.stepIds.includes(s.id))
              .map((s) => (
                <li key={s.id}>
                  #{s.n} {s.kind} {s.tool ?? s.model ?? s.code ?? ""}
                </li>
              ))}
          </ol>
        ) : (
          <div style={{ color: "var(--text-3)" }}>未过滤（拖选概览条上的区间来过滤）</div>
        )}
      </div>

      <pre className="audit-json" style={{ margin: 0 }}>
        {log.join("\n") || "（事件日志）"}
      </pre>
    </div>
  );
}

mount(<Harness />);
