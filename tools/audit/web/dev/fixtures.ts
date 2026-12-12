/**
 * harness 用的假数据，形状与后端 `/api/requests/{id}/trajectory` 完全一致（见 src/types.ts）。
 * 固定基准时间，截图可复现。改契约时这里要一起改。
 */
import type { SessionSummary, TrajectoryStep, TrajectoryTurn, TurnStatus } from "../src/types";

export const FIXTURE_BASE = 1796000000;

type StepInit = Omit<TrajectoryStep, "id" | "n" | "turn"> & { key: string };

function buildTurn(
  requestId: string,
  turnNo: number,
  status: TurnStatus,
  steps: StepInit[],
  error?: { code: string; message: string },
): TrajectoryTurn {
  const built: TrajectoryStep[] = steps.map((init) => {
    const { key, ...rest } = init;
    return { ...rest, id: `${requestId}:${rest.kind}:${key}`, n: 0, turn: turnNo };
  });
  const t0s = built.map((s) => s.t0);
  const t1s = built.map((s) => s.t1).filter((v): v is number => v != null);
  const started = Math.min(...t0s);
  const ended = t1s.length === built.length ? Math.max(...t1s) : null;
  return {
    request_id: requestId,
    trace_id: `01a24a83f568a13cd0a7e6f69e0fee0${turnNo}`,
    status,
    started_at: started,
    ended_at: ended,
    duration_ms: ended == null ? null : Math.round((ended - started) * 1000),
    error_code: error?.code ?? null,
    error_message: error?.message ?? null,
    input_tokens: built.reduce((a, s) => a + (s.tokens?.in ?? 0), 0),
    output_tokens: built.reduce((a, s) => a + (s.tokens?.out ?? 0), 0),
    steps: built,
  };
}

const B = FIXTURE_BASE;

const TURNS: TrajectoryTurn[] = [
  buildTurn("req-1", 1, "ok", [
    { key: "0", kind: "user", status: "ok", t0: B, t1: B, text: "帮我看看我在哪，然后告诉我附近有什么" },
    {
      key: "chat-9f1c2b", kind: "model", status: "ok", t0: B + 0.05, t1: B + 0.76,
      model: "deepseek-v4-flash", provider: "main", ttft: 0.38,
      tokens: { in: 512, out: 48, reasoning: 0 }, cost: 0.00034, finish: "tool_calls",
      response_id: "chat-9f1c2b", tool_names: ["get_player_snapshot", "get_look_block"],
    },
    {
      key: "call_00_rMndbTDNJ1SYkREroB1x9404", kind: "tool", status: "ok", t0: B + 0.77, t1: B + 0.788,
      tool: "get_player_snapshot", channel: "server", call_id: "call_00_rMndbTDNJ1SYkREroB1x9404",
      args: {},
      result: { status: "ok", data: { pos: [12.5, 64, -3.2], dimension: "minecraft:overworld", health: 18, gamemode: "survival" } },
    },
    {
      key: "call_00_8kPz1sQvYb3nLmTf2dR7wXa", kind: "tool", status: "ok", t0: B + 0.79, t1: B + 0.802,
      tool: "get_look_block", channel: "server", call_id: "call_00_8kPz1sQvYb3nLmTf2dR7wXa",
      args: { max_distance: 8 },
      result: { status: "ok", data: { block: "minecraft:oak_planks", pos: [12, 64, -5] } },
    },
    {
      key: "chat-9f1c2c", kind: "model", status: "ok", t0: B + 0.81, t1: B + 1.43,
      model: "deepseek-v4-flash", provider: "main", ttft: 0.44,
      tokens: { in: 640, out: 36, reasoning: 0 }, cost: 0.00029, finish: "tool_calls",
      response_id: "chat-9f1c2c", tool_names: ["find_entities"],
    },
    {
      key: "call_00_Vc7Hm2eQ8sLp4Tz1nYb6rKd", kind: "tool", status: "ok", t0: B + 1.44, t1: B + 1.471,
      tool: "find_entities", channel: "server", call_id: "call_00_Vc7Hm2eQ8sLp4Tz1nYb6rKd",
      args: { radius: 16, type: "minecraft:cow" },
      result: { status: "ok", data: { count: 3, entities: [{ type: "minecraft:cow", pos: [15.2, 64, -1.8] }] } },
    },
    {
      key: "chat-9f1c2d", kind: "model", status: "ok", t0: B + 1.48, t1: B + 3.42,
      model: "deepseek-v4-flash", provider: "main", ttft: 0.52,
      tokens: { in: 812, out: 212, reasoning: 0 }, cost: 0.00061, finish: "stop",
      response_id: "chat-9f1c2d", tool_names: [],
    },
    {
      key: "0", kind: "answer", status: "ok", t0: B + 3.42, t1: B + 3.42,
      text: "你在主世界，坐标大约 (12, 64, -3)，生存模式，生命值 18/20。准星对着的是橡木木板。半径 16 格内有 3 头牛，最近的一头在 (15, 64, -2)。",
    },
  ]),
  buildTurn("req-2", 2, "running", [
    { key: "0", kind: "user", status: "ok", t0: B + 95, t1: B + 95, text: "把附近的牛都赶到我这儿来" },
    {
      key: "chat-live-01", kind: "model", status: "ok", t0: B + 95.05, t1: B + 95.71,
      model: "deepseek-v4-flash", provider: "main", ttft: 0.4,
      tokens: { in: 498, out: 41, reasoning: 0 }, cost: 0.00019, finish: "tool_calls",
      response_id: "chat-live-01", tool_names: ["run_command"],
    },
    {
      key: "call_00_live0000000000000001", kind: "tool", status: "running", t0: B + 95.72, t1: null,
      tool: "run_command", channel: "server", call_id: "call_00_live0000000000000001",
      args: { command: "execute at @e[type=minecraft:cow] run tp @s ~ ~ ~" },
    },
    {
      key: "chat-live-02", kind: "model", status: "running", t0: B + 97.15, t1: null,
      model: "deepseek-v4-flash", provider: "main", ttft: null,
      tokens: null, cost: null, finish: null, response_id: null, tool_names: [],
    },
  ]),
  buildTurn(
    "req-3", 3, "error",
    [
      { key: "0", kind: "user", status: "ok", t0: B + 177, t1: B + 177, text: "写一首关于红石的长诗" },
      {
        key: "chat-5b31", kind: "model", status: "ok", t0: B + 177.05, t1: B + 179.36,
        model: "deepseek-v4-flash", provider: "main", ttft: 0.45,
        tokens: { in: 98, out: 173, reasoning: 0 }, cost: 0.00021, finish: "stop",
        response_id: "chat-5b31", tool_names: [],
      },
      {
        key: "0", kind: "answer", status: "ok", t0: B + 179.36, t1: B + 179.36,
        text: "在红石的脉搏里，信号像潮水一样漫过石岸，\n比较器沉默地比较着两种强弱，",
      },
      {
        key: "0", kind: "error", status: "error", t0: B + 180.1, t1: B + 180.1,
        code: "CANCELLED", message: "玩家取消了本次运行（切换会话）",
        stack: "asyncio.CancelledError\n  at AgentApplication._run (services/agent/application.py:402)",
      },
    ],
    { code: "CANCELLED", message: "玩家取消了本次运行（切换会话）" },
  ),
  // MCP 工具 + 两条 HTTP 子调用：验证账本按 parent_span_id 嵌套、默认折叠。
  buildTurn("req-4", 4, "ok", [
    { key: "0", kind: "user", status: "ok", t0: B + 260, t1: B + 260, text: "帮我查一下 @minecraft/server 里 Player 的 teleport 方法" },
    {
      key: "setup", kind: "sub", status: "ok", t0: B + 260.02, t1: B + 260.31,
      tool: "MCP 会话", channel: "http",
      args: { host: "sapi.dogelake.cn", requests: 6 },
      result: null,
    },
    {
      key: "chat-4a", kind: "model", status: "ok", t0: B + 260.05, t1: B + 260.62,
      model: "deepseek-v4-flash", provider: "main", ttft: 0.36,
      tokens: { in: 486, out: 52, reasoning: 0 }, cost: 0.00018, finish: "tool_calls",
      response_id: "chat-4a", tool_names: ["mcp_search_docs"],
      span_id: "span-chat-4a",
    },
    {
      key: "call_00_mcp4a", kind: "tool", status: "ok", t0: B + 260.63, t1: B + 261.12,
      tool: "mcp_search_docs", channel: "mcp", call_id: "call_00_mcp4a",
      args: { query: "Player teleport", limit: 5 },
      result: { status: "ok", content: [{ type: "text", text: "Player.teleport(location, options?)" }] },
      span_id: "span-tool-4a",
    },
    {
      key: "http-1", kind: "sub", status: "ok", t0: B + 260.66, t1: B + 260.93,
      tool: "POST", channel: "http",
      args: { "http.method": "POST", "http.url": "https://sapi.dogelake.cn/mcp" },
      result: { status_code: 200 },
      span_id: "span-http-1", parent_span_id: "span-tool-4a",
    },
    {
      key: "http-2", kind: "sub", status: "ok", t0: B + 260.95, t1: B + 261.11,
      tool: "POST", channel: "http",
      args: { "http.method": "POST", "http.url": "https://sapi.dogelake.cn/mcp" },
      result: { status_code: 200 },
      span_id: "span-http-2", parent_span_id: "span-tool-4a",
    },
    {
      key: "chat-4b", kind: "model", status: "ok", t0: B + 261.13, t1: B + 262.4,
      model: "deepseek-v4-flash", provider: "main", ttft: 0.42,
      tokens: { in: 604, out: 168, reasoning: 0 }, cost: 0.00042, finish: "stop",
      response_id: "chat-4b", tool_names: [],
      span_id: "span-chat-4b",
    },
    {
      key: "0", kind: "answer", status: "ok", t0: B + 262.4, t1: B + 262.4,
      text: "Player.teleport(location, options?) 把玩家传送到 location；options 可以指定 dimension、facing 与 keepVelocity。",
    },
  ]),
];

// 会话内连续编号
{
  let n = 0;
  for (const turn of TURNS) for (const step of turn.steps) step.n = ++n;
}

export const FIXTURE_TURNS: TrajectoryTurn[] = TURNS;

export const FIXTURE_SESSION: SessionSummary = {
  player: "Steve",
  conversation: "default",
  title: "帮我看看我在哪，然后告诉我附近有什么",
  turn_count: TURNS.length,
  first_activity_at: TURNS[0].started_at,
  last_activity_at: TURNS[TURNS.length - 1].started_at,
  ok_count: TURNS.filter((t) => t.status === "ok").length,
  error_count: TURNS.filter((t) => t.status === "error").length,
  running_count: TURNS.filter((t) => t.status === "running").length,
  input_tokens: TURNS.reduce((a, t) => a + t.input_tokens, 0),
  output_tokens: TURNS.reduce((a, t) => a + t.output_tokens, 0),
};

/** 深拷贝，harness 里要改数据（模拟流式）时用，避免污染共享 fixture。 */
export function cloneTurns(): TrajectoryTurn[] {
  return JSON.parse(JSON.stringify(TURNS)) as TrajectoryTurn[];
}
