import test from "node:test";
import assert from "node:assert/strict";
import { groupParts, instructionTitle, invalidatesContext, outputState, partLabel, selectModel, stepTarget } from "../src/context.ts";

const model = (span_id, auxiliary = false) => ({ kind: "model", span_id, auxiliary, status: "ok" });
const a = model("first");
const b = model("last");
const aux = model("compact", true);
const first = { request_id: "1", steps: [model("older")] };
const last = { request_id: "2", steps: [a, aux, b, model("more", true)] };
const turns = [first, last];

test("默认最新轮的末次主请求，比较仅取前一主请求，显式目标不跨轮补位", () => {
  assert.equal(selectModel(turns, {}).model, b);
  assert.equal(selectModel(turns, {}).previous, "first");
  for (const item of [a, aux]) {
    const target = selectModel(turns, stepTarget(last, item));
    assert.equal(target.model, item);
    assert.equal(target.previous, undefined);
  }
  assert.equal(selectModel(turns, { request: "1" }).model, first.steps[0]);
  assert.equal(selectModel(turns, { request: "1", span: "last" }).model, undefined);
  assert.equal(selectModel(turns, { request: "3" }).turn, undefined);
  assert.equal(selectModel([{ steps: [aux] }], {}).model, aux);
  assert.equal(selectModel([...turns, { request_id: "3", steps: [] }], {}).model, undefined);
});

test("注入及工具定位到对应请求，手选旧请求在新帧到达时不切走", () => {
  const injection = { message: 3, part: 2, label: "预算提醒" };
  const target = stepTarget(last, { kind: "remind", injection, span_id: "first" });
  assert.deepEqual(target, { request: "2", span: "first", injection });
  const updated = { ...last, steps: [...last.steps, model("next")] };
  assert.equal(selectModel([updated, { request_id: "3", steps: [model("new")] }], target).model, a);
  const tool = { kind: "tool", span_id: "execute", model_source: "chat", model_spans: ["first", "last"], call_id: "id" };
  assert.deepEqual(stepTarget(last, tool), { request: "2", span: "first", call: "id" });
  assert.equal(stepTarget(last, tool, "last").span, "last");
  assert.equal(stepTarget(last, { ...tool, model_source: "ambiguous" }).span, undefined);
});

test("系统指令按可信来源或原始序号命名，不通过正文或动态标志猜测", () => {
  const directory = { kind: "capability", id: "announce_working_directory" };
  assert.deepEqual([{ source: { kind: "agent" } }, { dynamic: true }, { source: directory, dynamic: true },
    { name: "技能目录", source: null }, null].map(instructionTitle),
    ["Agent 基础指令", "系统指令 2", "工作目录", "技能目录", "系统指令 5"]);
});

test("区分生成、缺失、截断、失败和中断，工具调用不生成回答", () => {
  const running = { ...b, status: "running" };
  assert.equal(outputState(running, { status: "running" }, "未记录"), "生成中…");
  assert.equal(outputState(running, { status: "incomplete" }), "已中断");
  assert.equal(outputState(b, last, "未记录"), "未记录");
  assert.equal(outputState(b, last, "已截断"), "已截断");
  assert.equal(outputState({ ...b, status: "error" }, last), "请求失败");
  assert.equal(outputState({ ...b, status: "error" }, { error_code: "CANCELLED" }), "已中断");
  const output = ["thinking", "tool_call"].map(type => ({ role: "assistant", value: { type } }));
  assert.deepEqual(groupParts(output).map(g => partLabel(g)), ["思考", "工具调用"]);
  assert.equal(partLabel(groupParts([{ role: "assistant", value: { type: "text" } }])[0]), "回答");
});

test("同一 chat 结束、终态及脚本回执触发实录刷新，增量和其他 span 不触发", () => {
  const frame = { event: "request.updated", span: { span_id: "last", operation: "chat", end_ns: null } };
  assert.equal(invalidatesContext(frame), false);
  assert.equal(invalidatesContext({ ...frame, span: { ...frame.span, end_ns: 123 } }), true);
  assert.equal(invalidatesContext({ ...frame, span: { operation: "execute_tool", end_ns: 123 } }), false);
  for (const event of ["request.finished", "request.failed", "step.script_feedback", "step.reminder"]) {
    assert.equal(invalidatesContext({ event }), true);
  }
  assert.equal(invalidatesContext({ event: "step.text" }), false);
});
