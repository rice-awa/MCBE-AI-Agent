import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { __emitAfterEvent, __resetMinecraftServerMock, __setMockPlayers, system, world } from "@minecraft/server";
import type { CapabilityContext } from "../../scripts/bridge/sdk";
import { registerEvalCapabilities } from "../../scripts/bridge/capabilities/eval";
import {
  deployWorldScript, removeWorldDeployment, resetDeploymentStateForTests,
} from "../../scripts/bridge/capabilities/eval/deployments";
import { cleanupTurn, handleEvalExecute, resetExecuteStateForTests } from "../../scripts/bridge/capabilities/eval/execute";
import { markWorldReady, resetLifecycleForTests } from "../../scripts/bridge/capabilities/eval/lifecycle";
import { resetSubscriptionsForTests } from "../../scripts/bridge/capabilities/eval/subscriptions";
import {
  resetTimersForTests, runtimeRegistry, schedules, stopDeployment,
} from "../../scripts/bridge/capabilities/eval/timers";

const fixture = (name: string) => readFileSync(join(__dirname, "../../../tests/fixtures/script_runtime", name), "utf8");
const dimension = world.getDimension("overworld");
const player = {
  name: "Alice", dimension, location: { x: -9, y: -46, z: 2 },
  sendMessage: vi.fn(), onScreenDisplay: { setActionBar: vi.fn(), setTitle: vi.fn() },
};
const diamond = { typeId: "minecraft:diamond" };
const click = () => __emitAfterEvent("itemUse", { source: player, itemStack: diamond });
function advance(ticks: number) {
  for (let i = 0; i < ticks; i++) {
    system.currentTick++;
    vi.advanceTimersByTime(1);
  }
}
function balls(y: number) {
  const result = [];
  for (let x = -17; x <= 13; x++) {
    for (let z = -10; z <= 8; z++) {
      if (dimension.getBlock({ x, y, z })?.typeId === "minecraft:glowstone") result.push([x, z]);
    }
  }
  return result;
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.clearAllMocks();
  resetLifecycleForTests();
  resetExecuteStateForTests();
  resetDeploymentStateForTests();
  __resetMinecraftServerMock();
  markWorldReady();
  __setMockPlayers([player]);
  system.currentTick = 100;
});
afterEach(() => {
  resetSubscriptionsForTests();
  resetTimersForTests();
  vi.useRealTimers();
});

it("returns the stopped schedule execution only for the matching player", async () => {
  const ctx = { caller: { kind: "server" }, requestVersion: 2, metadata: {}, client: { notify: vi.fn() } } as unknown as CapabilityContext;
  const handlers = new Map<string, (...args: unknown[]) => unknown>();
  registerEvalCapabilities((name, handler) => {
    handlers.set(name, handler as (...args: unknown[]) => unknown);
  });
  const payload = { player: player.name, deployment_id: "probe-sched" };
  expect(await handleEvalExecute({ ...payload, code: fixture("probe.js"), request_id: "probe",
    execution_id: "actual", turn_id: "t5" }, ctx)).toMatchObject({ ok: true });
  const stop = handlers.get("eval_deployment_disable")!;
  expect(stop({}, { ...payload, target: "schedule", player: "Other" })).toMatchObject({ removed: false });
  expect(stop({}, { ...payload, target: "schedule" })).toEqual({
    ok: true, target: "schedule", deployment_id: "probe-sched", removed: true,
    enabled: false, stopped_execution_id: "actual",
  });
});

it("26 T7→T8→T9：同 ID 更新时收回上一局，球从球拍层移到独立层", async () => {
  const deployment_id = "pong-main";
  for (const turn of [7, 8, 9]) {
    const code = fixture(`t${turn}.js`);
    expect(await deployWorldScript({ deployment_id, code, signal: "world.afterEvents.itemUse" })).toMatchObject({ ok: true });
    expect(vi.getTimerCount()).toBe(0);
    click();
    expect(vi.getTimerCount()).toBe(1);
    const y = turn === 7 ? -60 : -59;
    advance(6);
    expect(balls(y)).toEqual([[-8, -3]]);
    advance(12);
    expect(balls(y)).toEqual([[-7, -2]]);
  }
  expect(player.sendMessage).toHaveBeenCalledTimes(3);
  expect(player.sendMessage).toHaveBeenLastCalledWith(expect.stringContaining("电脑已削弱"));
  await removeWorldDeployment(deployment_id);
  click();
  expect(vi.getTimerCount()).toBe(0);
});

// pytest 用真实工作区编译器传入修正版，并另行重建被新版 Host 拒绝的历史产物。
const artifacts = process.env.MCBE_REPLAY_DIR;
if (artifacts) it("35：v1→v2→触发→v3→触发→v4→触发，探针和修正版相互独立", async () => {
  const interact = new Set<(event: unknown) => void>();
  const signal = {
    subscribe(fn: (event: unknown) => void) { interact.add(fn); return fn; },
    unsubscribe(fn: (event: unknown) => void) { interact.delete(fn); },
  };
  const events = world.afterEvents;
  Object.assign(events, { playerInteractWithBlock: signal });
  const ctx = { caller: { kind: "server" }, requestVersion: 2, metadata: {}, client: { notify: vi.fn() } } as unknown as CapabilityContext;
  async function publish(version: string, turn_id: string) {
    const code = readFileSync(join(artifacts!, `${version === "fixed" ? "vfixed" : version}.js`), "utf8");
    const result = await handleEvalExecute({ code, player: player.name, deployment_id: "pong", request_id: version, turn_id }, ctx);
    if (!result.ok) throw new Error(JSON.stringify(result));
    expect(result).toMatchObject({ ok: true, runtime: {
      state: "waiting_event", active_tasks: 0, listeners: version === "v1" ? 1 : 2,
    } });
    expect(interact.size).toBe(version === "v1" ? 0 : 1);
    expect(vi.getTimerCount()).toBe(0);
  }
  await publish("v1", "t3");
  await publish("v2", "t3");
  for (const [version, turn] of [["v2", "t3"], ["v3", "t4"], ["v4", "t5"]]) {
    if (version !== "v2") await publish(version, turn);
    cleanupTurn("player:Alice", turn);
    click();
    advance(20);
    const health = runtimeRegistry({ player: player.name, execution_id: version });
    if (version !== "v4") {
      expect(balls(-61)).toEqual([[2, 2]]);
      expect(health.instances).toMatchObject([{ state: "failed", active_tasks: 0, task_failures: 1 }]);
      expect(health.errors).toMatchObject([{
        schedule_key: "pong-run", occurrences: 1, faulted_task_stopped: true,
        error: { message: expect.stringContaining("getPlayer") },
      }]);
      expect(vi.getTimerCount()).toBe(0);
    } else {
      expect(health.instances).toMatchObject([{ state: "running", active_tasks: 1, completed: 5 }]);
      expect(balls(-61)).toEqual([[0, 4]]);
      expect(vi.getTimerCount()).toBe(1);
    }
  }
  expect(player.sendMessage).not.toHaveBeenCalledWith(expect.stringContaining("runInterval"));
  expect(await handleEvalExecute({ code: fixture("probe.js"), player: player.name,
    request_id: "probe", deployment_id: "probe-sched", turn_id: "t5" }, ctx)).toMatchObject({ ok: true });
  advance(16);
  expect(schedules(player.name)).toEqual(expect.arrayContaining([
    expect.objectContaining({ key: "probe-move", completed: 7, status: "stopped" }),
    expect.objectContaining({ key: "pong-run", completed: 9, status: "running" }),
  ]));

  // 只修 v2 的玩家查询，接管 v4 的活循环；不添加顶层保活任务或原生兜底。
  await publish("vfixed", "repair");
  cleanupTurn("player:Alice", "repair");
  advance(40);
  for (const fn of interact) fn({ player, beforeItemStack: diamond });
  advance(20);
  expect(balls(-61)).toEqual([[0, 4]]);
  expect(runtimeRegistry({ player: player.name, execution_id: "vfixed" }).instances)
    .toMatchObject([{ state: "running", completed: 5 }]);
  expect(stopDeployment(player.name, "pong")).toBe(true);
  click();
  expect(interact.size).toBe(0);
  expect(vi.getTimerCount()).toBe(0);
  Reflect.deleteProperty(events, "playerInteractWithBlock");
});
