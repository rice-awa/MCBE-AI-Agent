import assert from "node:assert/strict";
import { test } from "node:test";
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { api } from "../src/api.ts";

import { useAuditStore } from "../src/store.ts";

// 只挂载 hook，不渲染 DOM。让真实的 effect 负责视图切换、取消和 SSE 订阅。
async function mount(t, search = "?view=requests") {
  const reads = {};
  for (const name of ["stats", "sessions", "requests", "session", "trajectory"]) {
    reads[name] = [];
    t.mock.method(api, name, (...args) => {
      const pending = Promise.withResolvers();
      reads[name].push({ ...pending, params: args[0], signal: args.at(-1) });
      return pending.promise; // 刻意让 abort 后的成功或错误仍然到达
    });
  }
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let stream, store;
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  globalThis.EventSource = class {
    constructor() { stream = this; }
    close() {}
  };
  globalThis.window = { HTMLIFrameElement: class {}, location: { pathname: "/", search }, history: { replaceState() {} }, setTimeout, clearTimeout };
  const root = createRoot(Object.assign(new EventTarget(), {
    nodeType: 1, tagName: "DIV", ownerDocument: new EventTarget(),
  }));
  function Probe() {
    store = useAuditStore();
    return null;
  }
  t.after(async () => {
    await act(async () => root.unmount());
    delete globalThis.EventSource;
    delete globalThis.window;
    delete globalThis.IS_REACT_ACT_ENVIRONMENT;
  });
  await act(async () => root.render(createElement(Probe)));
  await act(async () => stream.onopen());
  return {
    ...reads, stream, get state() { return store.state; }, actions: store.actions,
    emit: (event, payload) => stream.onmessage({ data: JSON.stringify({ event, created_at: 10, ...payload }) }),
    tick: ms => t.mock.timers.tick(ms),
  };
}

const page = (items, total = items.length) => ({ items, total });
const alice = { id: "a", player: "甲", conversation: "1", status: "running" };
const bob = { ...alice, id: "b", player: "乙" };

test("隐藏期间甲结束、乙开始，切回自动重读，左栏和全局计数跟随事件", async t => {
  const s = await mount(t);
  await act(async () => {
    s.requests[0].resolve(page([alice], 221));
    s.tick(200);
    s.sessions[0].resolve(page([alice]));
    s.stats[0].resolve({ running: 1 });
  });
  assert.equal(s.state.requestsTotal, 221);
  await act(async () => s.actions.setView("usage"));
  const done = { ...alice, status: "ok" };
  await act(async () => {
    s.emit("request.finished", { request: done });
    s.emit("request.started", { request: bob });
    s.tick(300);
    s.sessions.at(-1).resolve(page([{ ...done, running_count: 0 }, { ...bob, running_count: 1 }]));
    s.stats.at(-1).resolve({ running: 1 });
  });
  const before = s.requests.length;
  await act(async () => s.actions.setView("requests"));
  assert.equal(s.requests.length, before + 1);
  assert.equal(before, 1);
  assert.deepEqual(s.state.requests, []);
  await act(async () => s.requests[1].resolve(page([done, bob], 225)));
  assert.equal(s.state.requestsTotal, 225);
  assert.deepEqual(s.state.requests, [done, bob]);
  assert.deepEqual(s.state.sessions.map(row => row.running_count), [0, 1]);
  assert.equal(s.state.runningTotal, 1);
});

test("带词深链、快速换词与切回只认当前查询，旧页、迟到成功和失败都失效", async t => {
  const s = await mount(t, "?view=requests&q=甲");
  assert.equal(s.requests.length, 1);
  assert.equal(s.requests[0].params.q, "甲");
  await act(async () => {
    s.stats[0].resolve({ running: 2 });
    s.requests[0].resolve(page([alice], 221));
    s.sessions[0].resolve(page(Array(50).fill(alice), 80));
  });
  await act(async () => s.actions.loadMoreSessions());
  assert.equal(s.sessions[1].params.offset, 50);
  await act(async () => s.actions.setQuery("中间词"));
  assert.equal(s.state.requestsTotal, 0);
  assert.deepEqual(s.state.requests, []);
  assert.deepEqual(s.state.sessions, []);
  assert.ok(s.sessions[1].signal.aborted);
  await act(async () => s.actions.setQuery("乙"));
  assert.deepEqual(s.sessions[3].params, { limit: 50, offset: 0, q: "乙" });
  await act(async () => s.actions.setView("sessions"));
  assert.ok(s.requests[2].signal.aborted);
  await act(async () => s.actions.setView("requests"));
  assert.equal(s.requests[3].params.q, "乙");
  await act(async () => {
    s.requests[3].resolve(page([bob]));
    s.sessions[3].resolve(page([bob]));
  });
  await act(async () => {
    s.sessions[1].resolve(page([alice], 80));
    s.sessions[2].reject(Error("旧搜索"));
    s.requests[1].resolve(page([alice]));
    s.requests[2].reject(Error("旧视图"));
  });
  assert.deepEqual(s.state.requests, [bob]);
  assert.deepEqual(s.state.sessions, [bob]);
  assert.equal(s.state.sessionsTotal, 1);
  assert.equal(s.state.requestsStatus, "ready");
  assert.equal(s.state.sessionsStatus, "ready");
  assert.equal(s.state.runningTotal, 2);
  assert.equal(s.stats.length, 1);
});

test("刷新抢占旧 offset，并按服务端页上限重读已展开范围", async t => {
  const s = await mount(t, "");
  const rows = Array.from({ length: 300 }, (_, i) => ({ ...alice, conversation: String(i) }));
  for (let i = 0; i < 5; i++) {
    await act(async () => s.sessions[i].resolve(page(rows.slice(i * 50, i * 50 + 50), 300)));
    await act(async () => s.actions.loadMoreSessions());
  }
  await act(async () => {
    s.emit("request.failed", { request: alice });
    s.tick(300);
  });
  assert.ok(s.sessions[5].signal.aborted);
  assert.equal(s.sessions[6].params.limit, 250);
  await act(async () => s.sessions[6].resolve({ ...page([bob, ...rows.slice(0, 199)], 301), limit: 200 }));
  assert.equal(s.sessions[7].params.offset, 200);
  await act(async () => {
    s.sessions[7].resolve(page(rows.slice(199, 249), 301));
    s.sessions[5].resolve(page(rows.slice(250), 300));
  });
  assert.deepEqual(s.state.sessions, [bob, ...rows.slice(0, 249)]);
  assert.equal(s.state.sessionsTotal, 301);
  assert.equal(s.requests.length, 0);
});

test("每 100 ms 到达事件，慢读取不被取消，完成后合并补拉并追平最后的失败", async t => {
  const s = await mount(t);
  const burst = () => {
    for (let i = 0; i < 6; i++) {
      s.emit("request.started", { request: alice });
      s.tick(100);
    }
  };
  await act(async () => {
    burst();
    for (const reads of [s.stats, s.sessions, s.requests]) {
      assert.equal(reads.length, 1);
      assert.equal(reads[0].signal.aborted, false);
    }
    s.stats[0].resolve({ running: 2 });
    s.sessions[0].resolve(page([bob]));
    s.requests[0].resolve(page([alice, bob]));
  });
  assert.equal(s.state.runningTotal, 2);
  assert.deepEqual(s.state.requests, [alice, bob]);
  assert.equal(s.requests.length, 2);
  await act(async () => {
    burst();
    s.emit("request.failed", { request: bob });
    s.tick(300);
    s.stats[1].resolve({ running: 2 });
    s.requests[1].resolve(page([alice, bob]));
    s.sessions[1].resolve(page([bob]));
  });
  const failed = { ...bob, status: "error" };
  await act(async () => {
    s.requests[2].resolve(page([alice, failed]));
    s.sessions[2].resolve(page([alice, failed]));
    s.stats[2].resolve({ running: 1 });
    s.tick(600);
  });
  assert.equal(s.requests.length, 3);
  assert.deepEqual(s.state.requests, [alice, failed]);
  assert.equal(s.state.runningTotal, 1);
});

test("独立区分正在加载、错误与成功空集，重试不刷新其他资源", async t => {
  const s = await mount(t);
  assert.equal(s.state.requestsStatus, "loading");
  await act(async () => s.requests[0].reject(Error("503")));
  await act(async () => s.sessions[0].resolve(page([])));
  assert.equal(s.state.requestsStatus, "error");
  assert.match(s.state.requestsError, /503/);
  await act(async () => s.actions.retryRequests());
  assert.equal(s.state.requestsStatus, "loading");
  assert.equal(s.state.requestsError, null);
  await act(async () => s.requests[1].resolve(page([])));
  assert.equal(s.state.requestsStatus, "ready");
  assert.equal(s.state.requestsTotal, 0);
  assert.equal(s.sessions.length, 1);
});

const detail = turns => ({ turns, session: { player: "甲", conversation: "1" }, server_time: 12 });
const trajectory = (...steps) => ({ steps, server_time: 12 });
const running = { ...alice, id: "a2" };

test("切换后先读到问答预览，旧轨迹晚到不能替换新对话", async t => {
  const s = await mount(t, "?p=甲&c=1");
  const first = { ...alice, input_preview: "甲的问题", output_preview: "甲的回答" };
  await act(async () => s.session[0].resolve(detail([first])));
  assert.deepEqual(s.state.previews, [first]);
  assert.equal(s.state.turnsStatus, "loading");
  await act(async () => s.actions.selectSession("乙", "1"));
  assert.deepEqual(s.state.previews, []);
  await act(async () => s.session[1].resolve({ ...detail([bob]), session: bob }));
  await act(async () => s.trajectory[0].resolve(trajectory()));
  assert.deepEqual(s.state.previews, [bob]);
  await act(async () => s.trajectory[1].resolve(trajectory()));
  assert.deepEqual(s.state.previews, []);
  assert.deepEqual(s.state.turns.map(turn => turn.request_id), [bob.id]);
});

test("重连立即补齐断线终态，保留同一会话运行轮次的实时步骤，旧响应不能再触发补拉", async t => {
  const s = await mount(t, "?view=requests&p=甲&c=1");
  await act(async () => s.session[0].resolve(detail([alice, running])));
  await act(async () => s.trajectory.forEach(r => r.resolve(trajectory())));
  await act(async () => {
    s.emit("text.delta", { delta: { request_id: running.id, delta: "未落盘" } });
    s.emit("request.started", { request: bob });
    s.tick(300);
    s.stream.onerror();
  });
  assert.equal(s.state.live, "retry");
  await act(async () => s.stream.onopen());
  const done = { ...alice, status: "ok" };
  await act(async () => {
    for (const reads of [s.requests, s.sessions, s.stats]) assert.ok(reads[0].signal.aborted);
    s.stats[1].resolve({ running: 1 });
    s.sessions[1].resolve(page([done]));
    s.requests[1].resolve(page([done, running]));
    s.session[1].resolve(detail([done, running]));
  });
  await act(async () => {
    s.trajectory.slice(2).forEach(r => r.resolve(trajectory()));
    s.requests[0].reject(Error("断线前"));
    s.stats[0].resolve({ running: 9 });
    s.sessions[0].resolve(page([bob]));
  });
  assert.equal(s.state.live, "live");
  assert.equal(s.state.runningTotal, 1);
  assert.deepEqual(s.state.requests, [done, running]);
  assert.deepEqual(s.state.sessions, [done]);
  assert.equal(s.state.turns.find(t => t.request_id === alice.id).status, "ok");
  assert.equal(s.state.turns.find(t => t.request_id === running.id).steps[0].text, "未落盘");
  assert.equal(s.requests.length, 2);
});

test("轨迹失败保留账目，补拉成功清除缺失；旧会话快照不覆盖单轮结果", async t => {
  const s = await mount(t, "?p=甲&c=1");
  const record = { ...alice, input_tokens: 10 };
  const done = { ...record, status: "ok", input_tokens: 42 };
  const model = { kind: "model", id: "m", tokens: { in: 42 } };
  await act(async () => s.session[0].resolve(detail([record])));
  await act(async () => s.trajectory[0].reject(Error("缺失")));
  assert.equal(s.state.turns[0].trajectoryMissing, true);
  assert.equal(s.state.turns[0].input_tokens, 10);
  await act(async () => s.actions.refresh());
  await act(async () => s.session[1].resolve(detail([record])));
  await act(async () => s.emit("request.finished", { request: done }));
  await act(async () => s.trajectory[2].resolve(trajectory(model)));
  await act(async () => s.trajectory[1].reject(Error("旧读取")));
  assert.ok(!s.state.turns[0].trajectoryMissing);
  assert.equal(s.state.turns[0].input_tokens, 42);
  assert.equal(s.state.turns[0].status, "ok");
  assert.deepEqual(s.state.turns[0].steps.map(step => step.id), ["m"]);
  await act(async () => s.actions.refresh());
  await act(async () => s.session[2].resolve(detail([done])));
  await act(async () => s.trajectory[3].reject(Error("重读失败")));
  assert.equal(s.state.turns[0].trajectoryMissing, true);
  assert.equal(s.state.turns[0].steps[0].tokens.in, 42);
  await act(async () => s.emit("request.finished", { request: done }));
  await act(async () => s.trajectory[4].resolve(trajectory()));
  assert.ok(!s.state.turns[0].trajectoryMissing);
  assert.deepEqual(s.state.turns[0].steps, []);
});

test("会话只列出新增或变化的系统指令，保留同文事件、原始定位和连续编号", async t => {
  const s = await mount(t, "?p=甲&c=1");
  const records = [1, 2, 3, 4].map(i => ({ ...alice, id: `r${i}`, started_at: i, status: "ok" }));
  const chat = (span_id, t0, path, source = "cwd") => [
    { kind: "remind", span_id, t0, n: 1, id: `${span_id}:skills`, text: "目录",
      injection: { label: "技能目录", source: "运行时指令", instruction_index: t0 } },
    { kind: "remind", span_id, t0, n: 2, id: `${span_id}:cwd`, text: path,
      injection: { label: "工作目录", source, instruction_index: 0 } },
    { kind: "remind", span_id, t0, n: 3, id: `${span_id}:warning`, text: "预算不足",
      injection: { label: "预算提醒", source: "RunBudget", message: 1, part: 0 } },
    { kind: "model", span_id, t0, id: span_id },
  ];
  const change = chat("c2b", 3, "B");
  await act(async () => s.session[0].resolve(detail(records)));
  await act(async () => {
    s.trajectory[3].resolve(trajectory(...chat("c4", 5, "A", "other")));
    s.trajectory[2].resolve(trajectory(...chat("c3", 4, "B")));
    s.trajectory[1].resolve(trajectory(...chat("c2", 2, "A"), change[1], change[3]));
    s.trajectory[0].resolve(trajectory(...chat("c1", 1, "A")));
  });
  const steps = s.state.turns.flatMap(turn => turn.steps);
  assert.deepEqual(steps.map(step => step.id), [
    "c1:skills", "c1:cwd", "c1:warning", "c1", "c2:warning", "c2", "c2b:cwd", "c2b",
    "c3:warning", "c3", "c4:cwd", "c4:warning", "c4",
  ]);
  assert.deepEqual(steps.map(step => step.n), steps.map((_, i) => i + 1));
  assert.equal(steps[6].injection.instruction_index, 0);

  // 前一轮迟到的更正使原本重复的 A 变成一次变化，不能丢掉第二轮原始行。
  await act(async () => s.emit("request.finished", { request: records[0] }));
  await act(async () => s.trajectory[4].resolve(trajectory(...chat("c1", 1, "B"))));
  assert.deepEqual(s.state.turns[1].steps.map(step => step.id), ["c2:cwd", "c2:warning", "c2", "c2b:cwd", "c2b"]);

  await act(async () => s.actions.selectSession("乙", "1"));
  await act(async () => s.session[1].resolve({ ...detail([bob]), session: bob }));
  await act(async () => s.trajectory[5].resolve(trajectory(...chat("b", 1, "A", "other"))));
  assert.deepEqual(s.state.turns[0].steps.map(step => step.id), ["b:skills", "b:cwd", "b:warning", "b"]);
});

test("相同指令只列出多出的份数，移除后再出现仍可见", async t => {
  const s = await mount(t, "?p=甲&c=1");
  const counts = [1, 2, 2, 0, 1];
  const records = counts.map((_, i) => ({ ...alice, id: `r${i}`, started_at: i }));
  await act(async () => s.session[0].resolve(detail(records)));
  await act(async () => s.trajectory.forEach((read, i) => {
    const span_id = `c${i}`;
    const instructions = Array.from({ length: counts[i] }, (_, index) => ({
      kind: "remind", id: `${span_id}:${index}`, span_id, t0: i, n: index + 1, text: "A",
      injection: { label: "工作目录", source: "cwd", instruction_index: index },
    }));
    read.resolve(trajectory(...instructions, { kind: "model", id: span_id, span_id, t0: i }));
  }));
  const shown = s.state.turns.flatMap(turn => turn.steps.filter(step => step.kind === "remind"));
  assert.deepEqual(shown.map(step => step.id), ["c0:0", "c1:1", "c4:0"]);
});
