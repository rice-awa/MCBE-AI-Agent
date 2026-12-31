// node --experimental-strip-types --test dev/usage.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { windowFor, timeline, total, cacheStats, fmtRate } from "../src/usage.ts";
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
