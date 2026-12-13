import { useEffect, useMemo, useState } from "react";
import { Inspector } from "../src/components/inspector/Inspector";
import "../src/styles/app.css";
import { KindTag } from "../src/components/atoms";
import { fmtClock } from "../src/format";
import type { TrajectoryStep, TrajectoryTurn } from "../src/types";
import { FIXTURE_BASE, FIXTURE_SESSION, cloneTurns } from "./fixtures";
import { mount } from "./harness";

/**
 * inspector 的 harness 入口。
 * fixtures 里没有 think / sub / addon 通道 / 失败工具，这里在本地补上（不改共享 fixtures）。
 */
function withExtras(): TrajectoryTurn[] {
  const turns = cloneTurns();
  const B = FIXTURE_BASE;
  const first = turns[0];
  if (!first) return turns;
  const s = first.steps;

  const think: TrajectoryStep = {
    id: "req-1:think:0",
    n: 0,
    turn: 1,
    kind: "think",
    status: "ok",
    t0: B + 0.02,
    t1: B + 0.05,
    text: "先确认玩家位置和准星指向的方块，\n再决定要不要查实体。\n两次工具调用应该够了。",
  };

  const sub: TrajectoryStep = {
    id: "req-1:sub:http-0",
    n: 0,
    turn: 1,
    kind: "sub",
    status: "ok",
    t0: B + 0.772,
    t1: B + 0.786,
    tool: "GET /v2/player_snapshot",
    channel: "http",
    call_id: "call_00_rMndbTDNJ1SYkREroB1x9404",
    args: { url: "http://127.0.0.1:8765/v2/player_snapshot", timeout: 3 },
    result: { status: 200, bytes: 412 },
    parent_span_id: "span-execute-tool-01",
    span_id: "span-httpx-01",
  };

  const addonTool: TrajectoryStep = {
    id: "req-1:tool:call_00_addon00000000001",
    n: 0,
    turn: 1,
    kind: "tool",
    status: "error",
    t0: B + 1.472,
    t1: B + 4.6,
    tool: "run_command",
    channel: "addon",
    call_id: "call_00_addon00000000001",
    args: { command: "summon minecraft:cow ~ ~ ~" },
    result: { ok: false, status: "unknown", message: "脚本通道超时（3s）" },
    call_outcome: "success",
    business_status: "unknown",
    timings_ms: { announce: 9, dispatch: 2, lock_wait: 10, intent: 55, command_setup: 1,
      gateway: 3000, tool_return: 1, receipt: 40, notify: 9, finish: 1 },
  };

  first.steps = [
    s[0]!,
    think,
    s[1]!,
    s[2]!,
    sub,
    s[3]!,
    s[4]!,
    s[5]!,
    addonTool,
    s[6]!,
    s[7]!,
  ];

  let n = 0;
  for (const turn of turns) for (const step of turn.steps) step.n = ++n;
  return turns;
}

const TURNS = withExtras();
const ALL_STEPS: TrajectoryStep[] = TURNS.flatMap((t) => t.steps);

function labelOf(step: TrajectoryStep): string {
  switch (step.kind) {
    case "tool":
    case "sub":
      return step.tool ?? "—";
    case "model":
      return step.model ?? "—";
    case "error":
      return step.code ?? "—";
    default:
      return (step.text ?? "").slice(0, 22);
  }
}

const CSS = `
  .h-root { display: flex; flex-direction: column; height: 100%; }
  .h-bar { display: flex; align-items: center; gap: 8px; height: var(--topbar-h); padding: 0 12px;
           border-bottom: 1px solid var(--border); background: var(--surface); flex: none; }
  .h-bar b { font-size: 12px; }
  .h-btn { height: 26px; padding: 0 10px; border-radius: var(--radius-md); border: 1px solid var(--border);
           background: var(--surface); color: var(--text-2); font-size: 12px; }
  .h-btn[aria-pressed="true"] { color: var(--brand); border-color: var(--brand-soft); background: var(--brand-soft); }
  .h-main { flex: 1; min-height: 0; display: flex; }
  .h-list { flex: 1; min-width: 0; overflow: auto; padding: 8px 0 24px; }
  /* 抽屉是 fixed 覆盖层，不占布局：列表独占整宽，和真机一样。 */
  .h-turn { padding: 8px 14px 4px; font: 600 11px var(--mono); color: var(--text-3); }
  .h-row { display: flex; align-items: center; gap: 8px; width: 100%; height: var(--row-h);
           padding: 0 14px; text-align: left; font-size: 12px; color: var(--text-2); }
  .h-row[aria-current="true"] { background: var(--brand-soft); color: var(--text); }
  .h-row .n { width: 22px; font-family: var(--mono); color: var(--text-3); }
  .h-row .t { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .h-row .c { font-family: var(--mono); font-size: 11px; color: var(--text-3); }
`;

function Harness() {
  const [stepId, setStepId] = useState<string | null>(ALL_STEPS[0]?.id ?? null);
  const [scrim, setScrim] = useState(false);
  const [width, setWidth] = useState(480);
  const [theme, setTheme] = useState<"light" | "dark">("light");

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);

  // 宿主（App）负责的键盘：↑ ↓ 选行、Esc 关闭。面板内的 keydown 会冒泡到 window。
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setStepId(null);
        return;
      }
      if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
      const i = ALL_STEPS.findIndex((s) => s.id === stepId);
      const next = e.key === "ArrowDown" ? i + 1 : i - 1;
      const target = ALL_STEPS[next];
      if (target) {
        e.preventDefault();
        setStepId(target.id);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [stepId]);

  const { step, turn } = useMemo(() => {
    for (const t of TURNS) {
      const found = t.steps.find((s) => s.id === stepId);
      if (found) return { step: found, turn: t };
    }
    return { step: null, turn: null };
  }, [stepId]);

  return (
    <div className="h-root">
      <style>{CSS}</style>
      <div className="h-bar">
        <b>inspector harness</b>
        <button
          type="button"
          className="h-btn"
          aria-pressed={scrim}
          onClick={() => setScrim((v) => !v)}
        >
          scrim {scrim ? "on" : "off"}
        </button>
        <button
          type="button"
          className="h-btn"
          onClick={() => setTheme((t) => (t === "light" ? "dark" : "light"))}
        >
          {theme === "light" ? "深色" : "浅色"}
        </button>
        <button type="button" className="h-btn" onClick={() => setStepId(null)}>
          关闭
        </button>
      </div>
      <div className="h-main">
        <div className="h-list">
          {TURNS.map((t) => (
            <div key={t.request_id}>
              <div className="h-turn">
                Turn {t.steps[0]?.turn} · {t.request_id} · {t.status}
              </div>
              {t.steps.map((s) => (
                <button
                  key={s.id}
                  type="button"
                  className="h-row"
                  aria-current={s.id === stepId}
                  onClick={() => setStepId(s.id)}
                >
                  <span className="n">{s.n}</span>
                  <KindTag kind={s.kind} pulsing={s.status === "running"} />
                  <span className="t">{labelOf(s)}</span>
                  <span className="c">{fmtClock(s.t0, true)}</span>
                </button>
              ))}
            </div>
          ))}
        </div>
      </div>
      <Inspector
        step={step}
        turn={turn}
        session={FIXTURE_SESSION}
        scrim={scrim}
        onClose={() => setStepId(null)}
        resize={{
          value: width,
          min: 320,
          max: 720,
          defaultValue: 480,
          onChange: setWidth,
          onCommit: () => undefined,
        }}
      />
    </div>
  );
}

mount(<Harness />);
