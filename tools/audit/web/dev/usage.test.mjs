// node --experimental-strip-types --test dev/usage.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { mainContext } from "../src/context.ts";
import { breakdown, dollars, windowFor, timeline, total, cacheStats, callPoints, fmtRate } from "../src/usage.ts";
import { sessionStats } from "../src/stats.ts";

test("按浏览器偏移对齐午夜，空桶补零，全部时间只展示有记录的桶", () => {
  const now = new Date("2026-12-20T03:44:00Z");
  now.getTimezoneOffset = () => -480;
  const range = windowFor(7, "day", now);
  assert.equal(range.start, Date.parse("2026-12-14T00:00:00+08:00") / 1000);
  const data = [{ time: range.end - 86400, input_tokens: 100, output_tokens: 40 }];
  const days = timeline(data, range);
  assert.equal(days.length, 7);
  assert.equal(total(days[0]), 0);
  assert.equal(days[6].label, "12/20");
  assert.equal(total(days[6]), 140);
  assert.equal(timeline(data, windowFor(0, "day", now)).length, 1);
  assert.equal(timeline(data, windowFor(1, "hour", now)).length, 24);
});

test("会话以轮次计量，不叠加模型输入输出或推理；缺失不当成零", () => {
  const turn = { input_tokens: 100, output_tokens: 40, steps: [] };
  assert.equal(sessionStats([turn]).reasoningTokens, null);
  const step = { kind: "model", tokens: { in: 100, out: 40, reasoning: 0 } };
  turn.steps.push(step);
  assert.equal(sessionStats([turn]).reasoningTokens, 0);
  turn.steps.push({ ...step, tokens: { reasoning: 8 }, cost: 0.032 });
  const stats = sessionStats([turn]);
  assert.equal(stats.inputTokens + stats.outputTokens, 140);
  assert.equal(stats.reasoningTokens, 8);
  assert.equal(stats.cost, 0.032);
});

test("只汇总模型回执中的缓存读写，缺失和零不同，缓存不重复计费", () => {
  const turn = { input_tokens: 100, output_tokens: 20, steps: [] };
  assert.equal(sessionStats([turn]).cache.cache_read_tokens, null);
  turn.steps.push({ kind: "model", tokens: { cache_read_tokens: 32, cache_write_tokens: 0 } });
  turn.steps.push({ kind: "tool", tokens: { cache_read_tokens: 100 } });
  const stats = sessionStats([turn, turn]);
  assert.deepEqual(stats.cache, { cache_read_tokens: 64, cache_write_tokens: 0 });
  assert.equal(stats.inputTokens + stats.outputTokens, 240);
});


test("命中率按全部输入加权；缺失缓存按零计，无输入不画命中率", () => {
  const turn = { input_tokens: 300, output_tokens: 100, steps: [] };
  assert.deepEqual(cacheStats(turn), { read: 0, write: 0, miss: 300, rate: 0 });
  assert.equal(fmtRate(cacheStats({ ...turn, cache_read_tokens: null }).rate), "0%");
  assert.equal(fmtRate(cacheStats({ ...turn, input_tokens: 0 }).rate), "—");
  assert.equal(cacheStats({ ...turn, cache_read_tokens: 301 }).rate, null);
  const stats = sessionStats([turn, { ...turn, input_tokens: 100, steps: [
    { kind: "model", tokens: { cache_read_tokens: 80, cache_write_tokens: 10 } },
  ] }]);
  const row = { input_tokens: stats.inputTokens, output_tokens: stats.outputTokens, ...stats.cache };
  assert.deepEqual(cacheStats(row), { read: 80, write: 10, miss: 320, rate: 20 });
});

test("跨天按小时的刻度能区分日期，空桶不显示零命中", () => {
  const points = timeline([], windowFor(7, "hour"));
  assert.notEqual(points[1].label, points[25].label);
  assert.equal(cacheStats(points[1]).rate, null);
});


test("按调用看实际输入，保留轮次归属；工具、未报告的调用不补零", () => {
  const model = (input, read) => ({ kind: "model", tokens: { in: input, out: 10, cache_read_tokens: read } });
  const turns = [
    { steps: [model(42000, 40000), { kind: "tool" }, model(42725, 42256)], input_tokens: 84725 },
    { steps: [{ kind: "model" }, model(1200, 0)], input_tokens: 1200 },
  ];
  const points = callPoints(turns);
  assert.deepEqual(points.map(p => [p.label, p.turnIndex, p.input_tokens]),
    [["#1.1", 0, 42000], ["#1.2", 0, 42725], ["#2.1", 1, null], ["#2.2", 1, 1200]]);
  assert.equal(cacheStats(points[1]).miss, 469);
  assert.equal(sessionStats(turns).inputTokens, 85925);
});

test("附录全部 64 笔与审计回执对账，按调用定位仍指向所属请求", () => {
  // .trellis/review/2027-01-01-multiplayer-audit.md 附录；倒数第二列为对应 chat span 的 operation.cost。
  const rows = JSON.parse(readFileSync(new URL("./usage-sample.json", import.meta.url), "utf8"));
  const turns = [[186787, 1894], [178169, 3413], [388345, 3082], [1084243, 9845]].map(
    ([input_tokens, output_tokens], i) => ({ request_id: `req-${i + 1}`, input_tokens, output_tokens, steps: [] }),
  );
  for (const [id, time, , read, input, output, cost] of rows) {
    turns[Number(id[1]) - 1].steps.push({
      id, kind: "model", status: "ok", t1: Date.parse(`2027-01-01T${time}+08:00`) / 1000,
      tokens: { in: input, out: output, cache_read_tokens: read, cache_write_tokens: 0 }, input_reported: true, cost,
    });
  }
  const stats = sessionStats(turns);
  assert.deepEqual(turns.map(t => sessionStats([t]).modelCalls), [12, 8, 14, 30]);
  assert.equal(stats.modelCalls, 64);
  assert.equal(stats.inputTokens, 1837544);
  assert.equal(stats.outputTokens, 18234);
  assert.equal(stats.cache.cache_read_tokens, 1790302);
  const totals = { input_tokens: stats.inputTokens, output_tokens: stats.outputTokens, ...stats.cache };
  assert.equal(total(totals), 1855778);
  assert.equal(fmtRate(cacheStats(totals).rate), "97.43%");
  assert.equal(dollars(stats.cost), "$1.8234168");
  assert.equal(rows.reduce((n, row) => n + row[7], 0).toFixed(6), "1.823421");
  const points = callPoints(turns);
  assert.equal(points.length, 64);
  points.forEach((p, i) => {
    assert.equal(p.label, rows[i][0]);
    assert.equal(cacheStats(p).miss, rows[i][2]);
    assert.equal(p.requestId, `req-${p.label[1]}`);
  });
  const last = mainContext(turns, points).latest;
  assert.equal(last.label, "#4.30");
  assert.equal(last.requestId, "req-4");
  assert.equal(points.filter(p => p.requestId === last.requestId).reduce((n, p) => n + p.input_tokens, 0), 1084243);
  assert.equal(last.input_tokens, 42725);
  assert.equal(last.output_tokens, 411);
  assert.equal(last.cache_read_tokens, 42256);
  assert.equal(cacheStats(last).miss, 469);
  assert.deepEqual(sessionStats(turns), stats);
});

test("缺轨迹保留请求账目；同一步只计终态，缺缓存与费用不推算", () => {
  const turn = { request_id: "a", input_tokens: 77, output_tokens: 6, steps: [] };
  const noCalls = { ...turn, input_tokens: 0, output_tokens: 0 };
  assert.equal(sessionStats([noCalls]).trajectoryMissing, false);
  assert.equal(sessionStats([turn]).trajectoryMissing, true);
  assert.equal(mainContext([turn]).trend[0].call, undefined);
  const missing = { ...turn, trajectoryMissing: true };
  assert.equal(sessionStats([missing]).trajectoryMissing, true);
  const steps = [{ id: "m", kind: "model", cost: 0.5 }, { kind: "sub" }, { kind: "compact" },
    { id: "m", kind: "model", auxiliary: true, tokens: { in: 5, out: 1 } }];
  const turns = [missing, { request_id: "b", input_tokens: 5, output_tokens: 1, steps }];
  const stats = sessionStats(turns);
  assert.equal(stats.inputTokens, 82);
  assert.equal(stats.outputTokens, 7);
  assert.equal(stats.modelCalls, 1);
  assert.equal(stats.cost, null);
  const [call] = callPoints(turns);
  assert.equal(call.label, "#2.1");
  assert.equal(call.requestId, "b");
  assert.match(call.detail, /辅助/);
  assert.match(breakdown(call), /未命中输入 未记录 · 费用 未报告/);
  assert.equal(mainContext(turns).latest, undefined);
});
