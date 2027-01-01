import test from "node:test";
import assert from "node:assert/strict";
import { mainContext, groupParts, instructionTitle, invalidatesContext, outputState, partLabel, selectModel, stepTarget } from "../src/context.ts";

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

test("只用同一提供方和模型的主请求计算峰值，压缩、切模、选中旧请求不重写最新输入", () => {
  const call = (id, provider, name, input, auxiliary = false) => ({
    ...model(id, auxiliary), id, provider, model: name, tokens: { in: input, out: 1 }, t1: 100 + id,
  });
  const steps = [call(1, "old", "m", 800), call(2, "p", "old", 600), call(3, "p", "m", 300),
    { kind: "compact", status: "ok" }, call(4, "p", "summary", 900, true), call(5, "p", "m", 100),
    call(6, "p", "summary", 1200, true)];
  const turns = [{ request_id: "a", steps }];
  const { trend, peak, latest } = mainContext(turns);
  assert.deepEqual(trend.map(p => p.call.label), ["#1.1", "#1.2", "#1.3", "#1.5"]);
  assert.deepEqual(trend.map(p => p.switched), [false, true, true, false]);
  assert.equal(trend.at(-1).call.compressed, true);
  assert.equal(peak, 300);
  assert.equal(latest.input_tokens, 100);
  assert.equal(selectModel(turns, { request: "a", span: 1 }).model, steps[0]);
  assert.equal(mainContext(turns).latest.step.t1, 105);
});

test("新回执尚未到达时保留原时间，结束缺输入和缺轨迹不回退，真实零值可恢复", () => {
  const old = { ...a, id: "old", t1: 15, tokens: { in: 90, out: 5 } };
  const running = { ...b, id: "next", status: "running", t1: null };
  const rounds = [{ request_id: "old", steps: [old] }, { request_id: "new", status: "running", steps: [] }];
  assert.equal(mainContext(rounds).pending, true);
  rounds[1].steps.push(running);
  assert.equal(mainContext(rounds).latest.step.t1, 15);
  assert.equal(mainContext(rounds).trend.at(-1).call.input_tokens, null);
  rounds[1].status = "ok";
  const done = { ...running, status: "ok", t1: 25, input_reported: false, tokens: { in: 0, out: 3 } };
  rounds[1].steps.push(done);
  assert.equal(mainContext(rounds).pending, false);
  assert.equal(mainContext(rounds).latest.input_tokens, null);
  done.input_reported = true;
  const live = mainContext(rounds);
  assert.equal(live.latest.input_tokens, 0);
  rounds[1].steps = [done];
  assert.deepEqual(mainContext(rounds), live);
  rounds.push({ request_id: "missing", steps: [], trajectoryMissing: true });
  assert.equal(mainContext(rounds).latest, undefined);
  assert.equal(mainContext(rounds).trend.at(-1).call, undefined);
  rounds.at(-1).steps = [old]; // 重读失败时仍有缓存步骤。
  assert.equal(mainContext(rounds).latest, undefined);
  rounds.push({ request_id: "recovered", steps: [done] });
  assert.equal(mainContext(rounds).latest.requestId, "recovered");
});
