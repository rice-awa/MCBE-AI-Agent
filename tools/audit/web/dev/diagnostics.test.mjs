import assert from "node:assert/strict";
import test from "node:test";
import { failureTargets, hiddenPartLabel, nextRequest, nextTarget, requestInput } from "../src/diagnostics.ts";

const step = (id, kind, status = "error") => ({ id, kind, status });
const turns = [
  { status: "ok", steps: [step("小屋", "answer", "ok")] },
  { status: "error", steps: [step("中断", "tool"), step("TIMEOUT", "error")] },
  { status: "ok", steps: [step("继续", "user", "ok"), { ...step("压缩", "model"), auxiliary: true }, step("首次", "model", "ok"),
    step("HTTP", "sub"), step("拒绝", "tool"), step("完成", "model", "ok")] },
];

test("失败轮次与失败工具独立循环，成功轮内拒绝可定位，HTTP 不重复计数", () => {
  const { errors, tools } = failureTargets(turns);
  assert.deepEqual(errors, ["TIMEOUT"]);
  assert.deepEqual(tools, ["中断", "拒绝"]);
  assert.equal(nextTarget(tools, null), "中断");
  assert.equal(nextTarget(tools, "中断"), "拒绝");
  assert.equal(nextTarget(tools, "拒绝"), "中断");
  assert.equal(nextTarget(errors, "TIMEOUT"), "TIMEOUT");
});

test("仅定位紧邻轮的首次请求，不用更晚的请求补缺", () => {
  assert.equal(nextRequest(turns, turns[1]).id, "首次");
  assert.match(nextRequest(turns, turns[0]).note, /未记录模型请求/);
  assert.match(nextRequest(turns, turns[2]).note, /尚无下一轮/);
});

test("尾部玩家输入与多条提醒一起展开，不把工具结果或历史问题当成提问", () => {
  const player = { role: "user", parts: [{ type: "text", content: "继续" }] };
  const reminder = { role: "system", parts: [{ type: "text", content: "提醒" }] };
  const result = { role: "user", parts: [{ type: "tool_call_response" }] };
  const history = [player, { role: "assistant", parts: [] }];
  assert.deepEqual(requestInput([...history, player, reminder, reminder]), {
    recent: [player, reminder, reminder], history, note: null,
  });
  assert.deepEqual(requestInput([...history, result, reminder]).recent, [reminder]);
  assert.deepEqual(requestInput([...history, reminder]).recent, [reminder]);
  assert.deepEqual(requestInput([...history, result]).recent, [result]);
  assert.deepEqual(requestInput([player]).recent, [player]);
});

test("未记录、空数组与截断分别提示，截断前的历史保持折叠", () => {
  assert.match(requestInput(undefined).note, /未记录/);
  assert.match(requestInput([]).note, /为空/);
  assert.match(requestInput({ __truncated__: true, preview: "abc" }).note, /截断/);
  const history = [{ role: "user", parts: [{ type: "text", content: "旧问题" }] }];
  const view = requestInput([...history, { __truncated__: true, omitted: 6 }]);
  assert.deepEqual(view.history, history);
  assert.deepEqual(view.recent, []);
  assert.match(view.note, /截断.*6 条/);
});

test("实录中的旧提醒明确标注本次模型不可见，不改变原始 part", () => {
  const old = Object.freeze({ type: "text", content: "旧提醒", visible: false });
  const current = { type: "text", content: "当前提醒" };
  const message = { role: "system", parts: [old, current, { ...current, visible: true }] };
  const { recent } = requestInput([message]);
  assert.deepEqual(recent[0].parts.map(hiddenPartLabel), ["历史记录 · 本次模型不可见", null, null]);
  assert.equal(recent[0].parts[0], old);
});
