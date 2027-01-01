import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  __emitAfterEvent,
  __emitBeforeEvent,
  __flushRuns,
  __listenerCount,
  __resetMinecraftServerMock,
  __setMockPlayers,
  system,
  world,
} from "@minecraft/server";
import { V2RequestCancellation } from "../../../mcbe-ws-sdk/addon/scripts/bridge/capabilityRegistry";
import { utf8ByteLength } from "../../../mcbe-ws-sdk/addon/scripts/bridge/chunking";
import { encode } from "../../../mcbe-ws-sdk/addon/scripts/bridge/v2/codec";

import {
  activeExecutions,
  cleanupTurn,
  handleEvalCancel,
  handleEvalExecute,
  resetExecuteStateForTests,
} from "../../scripts/bridge/capabilities/eval/execute";
import { markWorldReady, resetLifecycleForTests } from "../../scripts/bridge/capabilities/eval/lifecycle";
import { resetProbeForTests } from "../../scripts/bridge/capabilities/eval/probe";
import { finalizeResult, MAX_RESULT_BYTES } from "../../scripts/bridge/capabilities/eval/runtime";
import { mapStack } from "../../scripts/bridge/capabilities/eval/stack";
import { resetTimersForTests, schedules, stopDeployment } from "../../scripts/bridge/capabilities/eval/timers";
import { resetSubscriptionsForTests } from "../../scripts/bridge/capabilities/eval/subscriptions";
import type { CapabilityContext } from "../../scripts/bridge/sdk";

function makeContext(request: ReturnType<typeof vi.fn> = vi.fn()): CapabilityContext {
  return {
    caller: { kind: "server" },
    requestVersion: 2,
    metadata: {},
    client: { request, notify: vi.fn(), stream: vi.fn() },
  } as unknown as CapabilityContext;
}

async function waitFor(check: () => void): Promise<void> {
  for (let attempt = 0; attempt < 200; attempt += 1) {
    try {
      check();
      return;
    } catch {
      await new Promise((resolve) => setTimeout(resolve, 1));
    }
  }
  check();
}

describe("eval_execute", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    resetLifecycleForTests();
    resetProbeForTests();
    resetExecuteStateForTests();
    resetTimersForTests();
    resetSubscriptionsForTests();
    __resetMinecraftServerMock();
    markWorldReady();
  });

  afterEach(() => {
    resetTimersForTests();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it.each([
    "for(let x=-17;x<=-5;x++){for(let z=29;z<=41;z++){seen.add(x+','+z);}}",
    "for(let i=0;i<13;i++){for(let j=0;j<13;j++){seen.add(i+','+j);}}",
  ])("visits 169 distinct points: %s", async (scan) => {
    const code = `const seen=new Set(); ${scan} return seen.size;`;
    expect(await handleEvalExecute({ code }, makeContext())).toMatchObject({ ok: true, value_preview: "169" });
  });

  it("counts 208 samples and rejects 272 expanded entries before execution", async () => {
    const code = `let n=0; for(let dy=-3;dy<=12;dy+=1){for(let dx=-6;dx<=6;dx+=1){n++}} return n;`;
    await expect(handleEvalExecute({code}, makeContext())).resolves.toMatchObject({ok:true,value_preview:"208"});
    await expect(handleEvalExecute({code:code.replace("dx<=6","dx<=9")}, makeContext())).resolves.toMatchObject({reason:"GUARD_REJECTED"});
  });

  it("keeps a listener-only workspace alive until a matching player starts and restarts a game", async () => {
    vi.useFakeTimers();
    const result = await handleEvalExecute({
      request_id: "pong", turn_id: "turn", deployment_id: "pong", player: "Alice",
      code: `const { world: w } = __mc;
        w.afterEvents.itemUse.subscribe(e => {
          if (e.source.name !== "Alice" || e.itemStack.typeId !== "minecraft:diamond") return;
          ctx.every("ball", 4, () => system.currentTick++);
        });
        world.afterEvents.playerLeave.subscribe(() => ctx.stop("ball"));`,
    }, makeContext());
    expect(result.ok).toBe(true);
    cleanupTurn("player:Alice", "turn");
    vi.advanceTimersByTime(200);
    const trigger = (name = "Alice", typeId = "minecraft:diamond") =>
      __emitAfterEvent("itemUse", { source: { name }, itemStack: { typeId } });
    trigger("Bob");
    trigger("Alice", "minecraft:stone");
    expect(vi.getTimerCount()).toBe(0);
    trigger();
    trigger();
    vi.advanceTimersByTime(20);
    expect(system.currentTick).toBe(5);
    expect(result.runtime).toMatchObject({ state: "waiting_event", listeners: 2, active_tasks: 0 });
    __emitAfterEvent("playerLeave", {});
    expect(vi.getTimerCount()).toBe(0);
    trigger();
    vi.advanceTimersByTime(4);
    expect(system.currentTick).toBe(6);
    expect(stopDeployment("Alice", "pong")).toBe(true);
    trigger();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("publishes only successful deployments and replaces the full previous generation", async () => {
    vi.useFakeTimers();
    const run = (request_id: string, code: string) => handleEvalExecute(
      { request_id, player: "Alice", deployment_id: "pong", turn_id: "turn", code }, makeContext()
    );
    const old = 'ctx.every("ball", 2, () => system.currentTick++); ctx.after(10, () => system.currentTick += 50)';
    const next = 'ctx.every("ball", 1, () => system.currentTick += 10);';
    system.currentTick = 0;
    expect(await run("v1", old)).toMatchObject({ ok: true, schedules: [{ status: "scheduled" }, { status: "scheduled" }] });
    vi.advanceTimersByTime(2);
    expect(schedules("Alice")[0]).toMatchObject({ last_success_tick: 1, completed: 1 });
    expect(schedules("Bob")).toEqual([]);
    expect(await run("failed", next + 'throw new Error("fail")')).toMatchObject({ ok: false });
    expect(await run("denied", next + 'ctx.repeat(20, () => ctx.log("x".repeat(200))); return {ok:false}'))
      .toMatchObject({ business_ok: false });
    vi.advanceTimersByTime(2);
    expect(system.currentTick).toBe(2);
    expect(await run("v2", next)).toMatchObject({ ok: true });
    expect(cleanupTurn("player:Alice", "turn")).toBe(0);
    expect(stopDeployment("Bob", "pong")).toBe(false);
    vi.advanceTimersByTime(8);
    expect(system.currentTick).toBe(82);
    expect(stopDeployment("Alice", "pong")).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("tracks job progress and clears every temporary request of one turn on cleanup", async () => {
    vi.useFakeTimers();
    const run = (request_id: string) => handleEvalExecute({
      request_id, player: "Alice", turn_id: "turn",
      code: 'ctx.batch("court", [1,2,3], () => {}); ctx.after(5, () => {});',
    }, makeContext());
    await run("req1");
    await run("req2");
    vi.advanceTimersByTime(1);
    expect(schedules("Alice")[0]).toMatchObject({ completed: 1, total: 3, status: "running" });
    expect(handleEvalCancel({ request_id: "req1" })).toEqual({ ok: true, cancelled: true });
    expect(cleanupTurn("player:Bob", "turn")).toBe(0);
    expect(cleanupTurn("player:Alice", "turn")).toBe(1);
    expect(await run("late")).toMatchObject({ ok: false, reason: "REQUEST_CLOSED" });
    expect(vi.getTimerCount()).toBe(0);
  });

  it("records completion and errors, prevents reentry, and releases native handles on reload", async () => {
    vi.useFakeTimers();
    system.currentTick = 0;
    await handleEvalExecute({
      player: "Alice", deployment_id: "pong",
      code: `ctx.every("waiting", 1, () => { system.currentTick++; return new Promise(() => {}); });
        ctx.batch("build", [1,2], () => {});
        ctx.every("broken", 1, () => { throw new Error("boom"); });
        ctx.after(1, () => {});`,
    }, makeContext());
    vi.advanceTimersByTime(5);
    expect(system.currentTick).toBe(1);
    expect(schedules("Alice")).toMatchObject([
      { status: "running", completed: 0 },
      { status: "completed", completed: 2 },
      { status: "failed", error: "Error: boom" },
      { status: "completed", completed: 1 },
    ]);
    markWorldReady();
    expect(schedules("Alice")).toEqual([]);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("runs beforeEvents native listeners through execute_js and cleans them on turn end", async () => {
    const result = await handleEvalExecute({
      player: "Alice",
      request_id: "before-exec",
      turn_id: "turn-before",
      code: `const { world: w } = __mc;
        const listener = (event) => {
          if (event.player && event.player.name === "Alice") event.cancel = true;
        };
        w.beforeEvents.playerBreakBlock.subscribe(listener);`,
    }, makeContext());
    expect(result).toMatchObject({ ok: true, runtime: { state: "waiting_event", listeners: 1 } });
    expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(1);

    const event = { player: { name: "Alice" }, cancel: false };
    __emitBeforeEvent("playerBreakBlock", event);
    expect(event.cancel).toBe(true);
    const other = { player: { name: "Bob" }, cancel: false };
    __emitBeforeEvent("playerBreakBlock", other);
    expect(other.cancel).toBe(false);

    expect(cleanupTurn("player:Alice", "turn-before")).toBeGreaterThanOrEqual(0);
    __flushRuns();
    expect(__listenerCount("world.beforeEvents.playerBreakBlock")).toBe(0);
  });

  it("keeps afterEvents native listeners working after the beforeEvents path", async () => {
    const result = await handleEvalExecute({
      player: "Alice",
      request_id: "after-exec",
      code: `const { world: w } = __mc;
        w.afterEvents.itemUse.subscribe((event) => {
          if (event.source && event.source.name === "Alice") w.setDynamicProperty("after:used", "yes");
        });`,
    }, makeContext());
    expect(result).toMatchObject({ ok: true, runtime: { state: "waiting_event", listeners: 1 } });
    __emitAfterEvent("itemUse", { source: { name: "Alice" } });
    expect(world.getDynamicProperty("after:used")).toBe("yes");
    cleanupTurn("player:Alice", "after-exec");
    __flushRuns();
    expect(__listenerCount("world.afterEvents.itemUse")).toBe(0);
  });

  it("reports execution timeout separately from queue time", async () => {
    vi.useFakeTimers();
    const pending = handleEvalExecute({
      player: "Alice", timeout_ms: 100, code: "await new Promise(() => {});",
    }, makeContext());
    await vi.advanceTimersByTimeAsync(105);
    expect(await pending).toMatchObject({
      ok: false, reason: "EXECUTION_TIMEOUT", execution_ms: expect.any(Number), queue_ms: expect.any(Number),
    });
  });

  it("runs a function body and returns its value", async () => {
    const result = await handleEvalExecute({ code: "return 1 + 1" }, makeContext());
    expect(result).toEqual({
      execution_ms: expect.any(Number),
      queue_ms: expect.any(Number),
      ok: true,
      phase: "completed",
      side_effects: "possible",
      value_preview: "2",
      value_type: "number",
      ticks: 0,
      logs: [],
      frames: [],
    });
  });

  it("preserves expression leading lines for fault locations", async () => {
    const result = await handleEvalExecute({ mode: "expr", code: "\n\n (() => { throw new Error('line') })()" }, makeContext());
    expect(result).toMatchObject({ ok: false, error: { message: expect.stringContaining("line") } });
    expect(mapStack("Error\n at anonymous (<input>:6:4)", 3, 8)).toEqual(["at <input>:3"]);
  });

  it("keeps runtime identity when oversized optional detail is trimmed", async () => {
    const result = await handleEvalExecute({ request_id: "fault-id", execution_id: "fault-id", player: "Alice",
      deployment_id: "pong", code: "ctx.after(1, () => {}); return '😀'.repeat(2000);" }, makeContext());
    expect(result).toMatchObject({ ok: true, runtime: { execution_id: "fault-id", target: "schedule" } });
    expect(utf8ByteLength(JSON.stringify(result))).toBeLessThanOrEqual(MAX_RESULT_BYTES);
  });

  it("evaluates expression mode", async () => {
    const result = await handleEvalExecute({ code: "40 + 2", mode: "expr" }, makeContext());
    expect(result).toMatchObject({ ok: true, value_preview: "42", value_type: "number" });
  });

  it("injects @minecraft/server-ui exports for UI code", async () => {
    const result = await handleEvalExecute(
      { code: "return typeof ActionFormData === 'function' && typeof CustomForm === 'function'" },
      makeContext()
    );
    expect(result).toMatchObject({ ok: true, value_preview: "true", value_type: "boolean" });
  });

  it("keeps server exports when server-ui shares an identifier", async () => {
    // server-ui mock 意外导出内部辅助名时不应污染执行上下文。
    const result = await handleEvalExecute({ code: "return typeof __resetDduiMock" }, makeContext());
    expect(result).toMatchObject({ ok: true, value_preview: '"undefined"' });
  });

  it("rejects return/await in expression mode", async () => {
    const result = await handleEvalExecute({ code: "return 1", mode: "expr" }, makeContext());
    expect(result).toMatchObject({ ok: false, reason: "SYNTAX_ERROR" });
  });

  it("serializes undefined, functions and circular values safely", async () => {
    await expect(handleEvalExecute({ code: "return undefined" }, makeContext())).resolves.toMatchObject({
      ok: true,
      value_preview: "undefined",
      value_type: "undefined",
    });
    await expect(handleEvalExecute({ code: "return () => 1" }, makeContext())).resolves.toMatchObject({
      ok: true,
      value_preview: "[function]",
      value_type: "function",
    });
    await expect(
      handleEvalExecute({ code: "const a = {}; a.self = a; return a;" }, makeContext())
    ).resolves.toMatchObject({ ok: true, value_preview: "[unserializable]", value_type: "object" });
  });

  it("reports runtime and syntax errors as envelopes", async () => {
    const runtime = await handleEvalExecute({ code: "throw new Error('boom')" }, makeContext());
    expect(runtime).toMatchObject({ ok: false, reason: "RUNTIME_ERROR", error: { code: "RUNTIME_ERROR" } });
    expect(Array.isArray(runtime.frames)).toBe(true);

    const syntax = await handleEvalExecute({ code: "return >= 3" }, makeContext());
    expect(syntax).toMatchObject({
      ok: false, reason: "SYNTAX_ERROR", error: { code: "SYNTAX_ERROR", message: expect.stringContaining(">=") },
    });
  });

  it("keeps a wire-safe syntax error when the diagnostic exceeds the result budget", () => {
    const message = '语法错误：意外的“>=”' + '😀"\n\\'.repeat(1000);
    const result = finalizeResult({
      ok: false, reason: "SYNTAX_ERROR", error: { code: "SYNTAX_ERROR", message },
      ticks: 0, queue_ms: 0, execution_ms: 1,
    });
    expect(result).toMatchObject({
      ok: false, reason: "SYNTAX_ERROR", error: { code: "SYNTAX_ERROR", message: expect.stringContaining("语法错误：意外的“>=”") },
      ticks: 0, queue_ms: 0, execution_ms: 1,
    });
    expect(message.startsWith((result.error as { message: string }).message)).toBe(true);
    expect(utf8ByteLength(JSON.stringify(result))).toBeLessThanOrEqual(MAX_RESULT_BYTES);
    expect(() => encode({ v: "MCBEWS/2", kind: "response", id: "p.test.1", result })).not.toThrow();
  });

  it("rejects oversized code and guarded code before execution", async () => {
    const atLimit = "return 1;".padEnd(49_152);
    expect(await handleEvalExecute({ code: atLimit }, makeContext())).toMatchObject({ ok: true });
    const oversized = await handleEvalExecute({ code: atLimit + " " }, makeContext());
    expect(oversized).toMatchObject({ ok: false, reason: "CODE_TOO_LARGE" });
    expect(activeExecutions.size).toBe(0);

    const guarded = await handleEvalExecute({ code: "while (true) {}" }, makeContext());
    expect(guarded).toMatchObject({ ok: false, reason: "GUARD_REJECTED" });
    expect(activeExecutions.size).toBe(0);
  });

  it("bounds logs to 20 entries of 200 characters and drops the oldest", async () => {
    const result = await handleEvalExecute(
      { code: "ctx.repeat(25, (i) => { ctx.log(i); }); return 'ok';" },
      makeContext()
    );
    expect(result).toMatchObject({ ok: true, value_preview: '"ok"', value_type: "string" });
    const logs = result.logs as string[];
    expect(logs).toHaveLength(20);
    expect(logs[0]).toBe("5");
    expect(logs[19]).toBe("24");

    const long = await handleEvalExecute({ code: 'ctx.log("x".repeat(250)); return 1;' }, makeContext());
    expect((long.logs as string[])[0]).toHaveLength(200);
  });

  it("truncates oversized value previews", async () => {
    const result = await handleEvalExecute({ code: 'return "a".repeat(5000);' }, makeContext());
    expect(result).toMatchObject({ ok: true, truncated: true });
    expect(utf8ByteLength(result.value_preview as string)).toBeLessThanOrEqual(2048);
  });

  it("preserves truncation when a long CJK preview and logs exceed the wire budget", async () => {
    const result = await handleEvalExecute(
      { code: 'ctx.repeat(20, () => ctx.log("日志".repeat(100))); return "球".repeat(2000);' },
      makeContext()
    );
    expect(result).toMatchObject({ ok: true, truncated: true });
    expect(result.value_preview).toContain("球");
    expect(result.logs).toBeUndefined();
    expect(utf8ByteLength(JSON.stringify(result))).toBeLessThanOrEqual(4096);
  });

  it("drops optional detail when the whole result exceeds the wire budget", async () => {
    const result = await handleEvalExecute(
      {
        code: 'ctx.repeat(20, () => { ctx.log("x".repeat(200)); }); return "y".repeat(2000);',
      },
      makeContext()
    );

    expect(result.ok).toBe(true);
    expect(result.logs).toBeUndefined();
    expect(result.truncated).toBe(true);
    expect(result.value_preview).toBe(JSON.stringify("y".repeat(2000)));
    expect(utf8ByteLength(JSON.stringify(result))).toBeLessThanOrEqual(4096);
    expect(() => encode({ v: "MCBEWS/2", kind: "response", id: "p.test.1", result })).not.toThrow();
  });

  it("only injects ctx.cmd when the command grant is present", async () => {
    const withoutGrant = await handleEvalExecute({ code: "return typeof ctx.cmd" }, makeContext());
    expect(withoutGrant).toMatchObject({ ok: true, value_preview: '"undefined"' });

    const withGrant = await handleEvalExecute({ code: "return typeof ctx.cmd", grants: ["command"] }, makeContext());
    expect(withGrant).toMatchObject({ ok: true, value_preview: '"function"' });
  });

  it("routes ctx.cmd through host.command.request with the bound player", async () => {
    const request = vi.fn(async () => ({ result: { ok: true, output: "done" } }));
    const result = await handleEvalExecute(
      { code: 'return ctx.cmd("say hi")', grants: ["command"], player: "rice", request_id: "req-1" },
      makeContext(request)
    );

    expect(request).toHaveBeenCalledWith("host.command.request", {
      command: "say hi",
      player: "rice",
      request_id: "req-1",
    });
    expect(result).toMatchObject({ ok: true, value_preview: '{"ok":true,"output":"done"}', value_type: "object" });
  });

  it("cancels by the host correlation id when the wire id differs", async () => {
    let release!: (value: unknown) => void;
    const pending = new Promise((resolve) => {
      release = resolve;
    });
    const request = vi.fn(() => pending);

    const run = handleEvalExecute(
      { code: 'await ctx.cmd("say hi"); return 1;', grants: ["command"], request_id: "corr-1" },
      makeContext(request)
    );
    await waitFor(() => {
      if (!activeExecutions.has("corr-1")) throw new Error("execution did not start");
    });

    expect(handleEvalCancel({ id: "p.epoch.9", request_id: "corr-1" })).toEqual({
      ok: true,
      cancelled: true,
    });
    release({ result: { ok: true } });
    await expect(run).resolves.toMatchObject({ ok: false, reason: "CANCELLED" });
  });

  it("never cancels a different active execution by fallback", async () => {
    let release!: (value: unknown) => void;
    const pending = new Promise((resolve) => {
      release = resolve;
    });
    const request = vi.fn(() => pending);

    const run = handleEvalExecute(
      { code: 'await ctx.cmd("say hi"); return 1;', grants: ["command"], request_id: "corr-1" },
      makeContext(request)
    );
    await waitFor(() => {
      if (!activeExecutions.has("corr-1")) throw new Error("execution did not start");
    });

    expect(handleEvalCancel({ id: "p.epoch.9", request_id: "corr-other" })).toEqual({
      ok: true,
      cancelled: false,
    });
    release({ result: { ok: true } });
    await expect(run).resolves.toMatchObject({ ok: true, value_preview: "1" });
  });

  it("cancels an in-flight execution and reports CANCELLED", async () => {
    let release!: (value: unknown) => void;
    const pending = new Promise((resolve) => {
      release = resolve;
    });
    const request = vi.fn(() => pending);

    const run = handleEvalExecute(
      { code: 'await ctx.cmd("say hi"); return 1;', grants: ["command"], request_id: "req-cancel" },
      makeContext(request)
    );
    await waitFor(() => {
      if (!activeExecutions.has("req-cancel")) throw new Error("execution did not start");
    });

    expect(handleEvalCancel({ id: "req-cancel" })).toEqual({ ok: true, cancelled: true });
    release({ result: { ok: true } });
    await expect(run).resolves.toMatchObject({ ok: false, reason: "CANCELLED" });
  });

  it("cancels a controlled wait, releases the execution slot, and suppresses its timer callback", async () => {
    const run = handleEvalExecute(
      {
        code: "await new Promise(resolve => ctx.after(100, resolve)); return 1;",
        request_id: "req-wait-cancel",
      },
      makeContext()
    );
    await waitFor(() => {
      if (activeExecutions.size !== 1) throw new Error("controlled wait did not start");
    });

    expect(handleEvalCancel({ id: "req-wait-cancel" })).toMatchObject({ cancelled: true });
    await expect(run).resolves.toMatchObject({ ok: false, reason: "CANCELLED", side_effects: "possible" });
    await expect(handleEvalExecute({ code: "return 2" }, makeContext())).resolves.toMatchObject({ ok: true });
  });

  it("cancels through context.cancellation.onCancel and clears timers", async () => {
    const cancellation = new V2RequestCancellation();
    const clearRun = vi.spyOn(system, "clearRun");
    let release!: (value: unknown) => void;
    const pending = new Promise((resolve) => {
      release = resolve;
    });
    const request = vi.fn(() => pending);
    const context = {
      ...(makeContext(request) as unknown as Record<string, unknown>),
      cancellation,
    } as unknown as CapabilityContext;

    const run = handleEvalExecute(
      {
        code: 'ctx.after(5, () => {}); await ctx.cmd("say hi"); return 1;',
        grants: ["command"],
        request_id: "req-sdk-cancel",
      },
      context
    );
    await waitFor(() => {
      if (request.mock.calls.length === 0) throw new Error("execution is not awaiting the command");
    });

    cancellation.cancel();
    expect(clearRun).toHaveBeenCalled();
    release({ result: { ok: true } });
    await expect(run).resolves.toMatchObject({ ok: false, reason: "CANCELLED" });
  });

  it.each([undefined, "loop"])("frees the execution slot despite a failed watchdog clear: %s", async deployment_id => {
    vi.useFakeTimers();
    const schedule = vi.spyOn(system, "runTimeout");
    vi.spyOn(system, "clearRun").mockImplementationOnce(() => { throw new Error("restricted"); });
    const input = {player:"Alice", request_id:"slot", deployment_id, code:'ctx.every("tick", 40, () => system.currentTick++);'};
    await expect(handleEvalExecute(input, makeContext())).resolves.toMatchObject({ok:true});
    expect(activeExecutions.size).toBe(0);
    const monitor = schedule.mock.calls[0][0];
    const count = schedule.mock.calls.length;
    monitor();
    expect(schedule.mock.calls.length).toBe(count);
    vi.advanceTimersByTime(3100);
    monitor();
    const ticks = system.currentTick;
    vi.advanceTimersByTime(40);
    expect(system.currentTick).toBe(ticks + 1);
    await expect(handleEvalExecute({...input, request_id:"next"}, makeContext())).resolves.toMatchObject({ok:true});
    monitor();
    expect(activeExecutions.size).toBe(0);
    if (deployment_id) {
      vi.advanceTimersByTime(40);
      expect(system.currentTick).toBe(ticks + 2);
    }
  });

  it("returns BUSY while another execution is active", async () => {
    let release!: (value: unknown) => void;
    const pending = new Promise((resolve) => {
      release = resolve;
    });

    const first = handleEvalExecute(
      { code: 'await ctx.cmd("one"); return 1;', grants: ["command"], request_id: "req-busy" },
      makeContext(vi.fn(() => pending))
    );
    await waitFor(() => {
      if (!activeExecutions.has("req-busy")) throw new Error("execution did not start");
    });

    await expect(handleEvalExecute({ code: "return 1" }, makeContext())).resolves.toMatchObject({
      ok: false,
      reason: "BUSY",
    });

    handleEvalCancel({ id: "req-busy" });
    release({ result: { ok: true } });
    await first;
  });

  it("sends one risk notice per player per connection", async () => {
    const sendMessage = vi.fn();
    __setMockPlayers([{ name: "rice", dimension: { id: "minecraft:overworld" }, sendMessage }]);

    await handleEvalExecute({ code: "return 1", player: "rice", notify_risk: true }, makeContext());
    expect(sendMessage).toHaveBeenCalledTimes(1);
    expect(sendMessage.mock.calls[0][0]).toContain("§7");

    await handleEvalExecute({ code: "return 1", player: "rice", notify_risk: true }, makeContext());
    expect(sendMessage).toHaveBeenCalledTimes(1);
  });

  it("restores input line numbers and strips internal frames", () => {
    const stack = [
      "Error: boom",
      "    at <anonymous> (<input>:6:3)",
      "    at <anonymous> (<input>:2:1)",
      "    at internal (somewhere.js:1:1)",
    ].join("\n");

    expect(mapStack(stack, 3, 8)).toEqual(["at <input>:3"]);
    expect(mapStack(undefined, 3, 8)).toEqual([]);

    const many = Array.from({ length: 20 }, (_, index) => `at <anonymous> (<input>:${index + 10}:1)`).join("\n");
    expect(mapStack(many, 3, 8)).toHaveLength(8);
  });
});
