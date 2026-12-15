import { beforeEach, describe, expect, it, vi } from "vitest";

import { __resetMinecraftServerMock } from "@minecraft/server";

import { isReady, resetHostClientForTests } from "../../scripts/bridge/hostClient";
import { resetTimersForTests, schedules } from "../../scripts/bridge/capabilities/eval/timers";
import { handleEvalRegistry, resetSubscriptionsForTests } from "../../scripts/bridge/capabilities/eval/subscriptions";

const mocks = vi.hoisted(() => ({
  registrations: new Map<string, { handler: (...args: unknown[]) => unknown; options?: { replace?: boolean } }>(),
}));

vi.mock("../../scripts/bridge/sdk", () => ({
  utf8ByteLength: (text: string) => new TextEncoder().encode(text).length,
  registerCapability: (name: string, handler: (...args: unknown[]) => unknown, options?: { replace?: boolean }) => {
    mocks.registrations.set(name, { handler, options });
    return { name };
  },
  handleRunWorldCommand: () => ({ ok: true, payload: { output: "命令执行成功", successCount: 1 } }),
}));

import { configureProduct } from "../../scripts/bootstrap";

type FakeStream = {
  cancelled: boolean;
  cancel(): void;
  [Symbol.asyncIterator](): FakeStream;
  next(): Promise<IteratorResult<unknown>>;
};

function createOpenStream(): FakeStream {
  let finish: ((result: IteratorResult<unknown>) => void) | null = null;
  const stream: FakeStream = {
    cancelled: false,
    cancel() {
      this.cancelled = true;
      finish?.({ done: true, value: undefined });
      finish = null;
    },
    [Symbol.asyncIterator]() {
      return this;
    },
    next() {
      return new Promise<IteratorResult<unknown>>((resolve) => {
        finish = resolve;
      });
    },
  };
  return stream;
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

describe("product bootstrap", () => {
  beforeEach(() => {
    mocks.registrations.clear();
    resetSubscriptionsForTests();
    resetTimersForTests();
    resetHostClientForTests();
    __resetMinecraftServerMock();
  });

  it.each(["disconnect", "rebind"])("clears only temporary work on %s", async (mode) => {
    configureProduct();
    const stream = createOpenStream();
    const client = { request: async () => ({}), stream: async () => stream };
    const call = (name: string, params: object) => mocks.registrations.get(name)!.handler(name, params, { client });
    await call("host.ready", {});
    await flush();
    const script = { player: "Alice", code: 'ctx.every("ball", 100, () => {})' };
    try {
      expect(await call("eval_execute", script)).toMatchObject({ ok: true });
      expect(await call("eval_execute", { ...script, deployment_id: "pong" })).toMatchObject({ ok: true });
      expect(await call("eval_subscribe", {
        key: "input", owner: "player:Alice", temporary: true, request_id: "req",
        signal: "world.afterEvents.itemUse", code: "return;",
      })).toMatchObject({ ok: true });
      expect(schedules("Alice")).toHaveLength(2);
      expect(handleEvalRegistry().size).toBe(1);
      if (mode === "disconnect") stream.cancel();
      else {
        const next = createOpenStream();
        client.stream = async () => next;
        await call("host.ready", {});
      }
      await flush();
      expect(schedules("Alice")).toMatchObject([{ deployment_id: "pong" }]);
      expect(handleEvalRegistry().size).toBe(0);
    } finally {
      resetTimersForTests();
      resetHostClientForTests();
    }
  });

  it.each(["delete", "disable"])("keeps persistent and player targets separate on %s", async (action) => {
    configureProduct();
    const call = (name: string, params: object) => mocks.registrations.get(name)!.handler(name, params, {});
    const target = { player: "Alice", deployment_id: "pong" };
    const method = "eval_deployment_" + action;
    try {
      expect(await call("eval_deployment_put", {
        ...target, signal: "world.afterEvents.itemUse", code: "return;",
      })).toMatchObject({ ok: true });
      const script = { ...target, code: 'ctx.every("ball", 100, () => {})' };
      expect(await call("eval_execute", script)).toMatchObject({ ok: true });
      expect(await call(method, { ...target, target: "schedule" })).toMatchObject({ removed: true });
      expect(await call(method, { ...target, target: "schedule" })).toMatchObject({ removed: false });
      expect(handleEvalRegistry().size).toBe(1);
      expect(await call("eval_execute", script)).toMatchObject({ ok: true });
      expect(await call(method, target)).toMatchObject({ ok: true });
      expect(handleEvalRegistry().size).toBe(0);
      expect(schedules("Alice")).toHaveLength(1);
    } finally {
      resetTimersForTests();
    }
  });

  it("registers host.ready, world commands and read-only world capabilities", () => {
    configureProduct();

    expect([...mocks.registrations.keys()].sort()).toEqual(
      [
        "eval_cancel",
        "eval_cleanup",
        "eval_deployment_delete",
        "eval_deployment_disable",
        "eval_deployment_list",
        "eval_deployment_put",
        "eval_execute",
        "eval_ping",
        "eval_registry",
        "eval_subscribe",
        "eval_unsubscribe",
        "find_entities",
        "get_look_block",
        "get_world_identity",
        "host.ready",
        "run_world_command",
      ].sort()
    );
    expect(mocks.registrations.get("host.ready")?.options?.replace).toBe(true);
    expect(mocks.registrations.get("eval_execute")?.options?.replace).toBe(true);
    expect(mocks.registrations.get("eval_ping")?.options?.replace).toBe(true);
    expect(mocks.registrations.get("run_world_command")?.options?.replace).toBe(true);
    expect(mocks.registrations.get("get_look_block")?.options?.replace).toBe(true);
    expect(mocks.registrations.get("find_entities")?.options?.replace).toBe(true);
    const identity = mocks.registrations.get("get_world_identity")!.handler;
    const firstId = identity("get_world_identity", {}, {});
    expect(firstId).toMatchObject({ ok: true, world_id: expect.stringMatching(/^.{14}4.{21}$/) });
    const secondId = identity("get_world_identity", { world_id: "other" }, {});
    expect(secondId).toEqual({ ok: true, world_id: firstId.world_id, source: "existing" });

    const command = mocks.registrations.get("run_world_command")?.handler(
      "run_world_command",
      { command: "say hi" },
      {}
    );
    expect(command).toMatchObject({ ok: true, payload: { successCount: 1 } });

    const look = mocks.registrations.get("get_look_block")?.handler(
      "get_look_block",
      { target: "Alex" },
      {}
    );
    expect(look).toMatchObject({ ok: false, error: { code: "PLAYER_NOT_FOUND" } });

    const entities = mocks.registrations.get("find_entities")?.handler(
      "find_entities",
      { target: "Alex", entity_type: "minecraft:zombie" },
      {}
    );
    expect(entities).toMatchObject({ ok: false, error: { code: "PLAYER_NOT_FOUND" } });
  });

  it("binds the endpoint and opens host.events on host.ready, rebinding on reconnect", async () => {
    configureProduct();
    const first = createOpenStream();
    const second = createOpenStream();
    const streams = [first, second];
    let index = 0;
    const client = {
      request: async () => ({}),
      stream: async () => streams[Math.min(index++, streams.length - 1)],
    };

    const ready = mocks.registrations.get("host.ready")?.handler;
    expect(ready).toBeTypeOf("function");

    expect(await Promise.resolve(ready!("host.ready", {}, { client }))).toEqual({ ok: true });
    expect(isReady()).toBe(true);
    await flush();
    expect(first.cancelled).toBe(false);

    expect(await Promise.resolve(ready!("host.ready", {}, { client }))).toEqual({ ok: true });
    await flush();
    expect(first.cancelled).toBe(true);
  });

  it("rejects host.ready without an endpoint client", async () => {
    configureProduct();
    const ready = mocks.registrations.get("host.ready")?.handler;
    expect(await Promise.resolve(ready!("host.ready", {}, {}))).toMatchObject({ ok: false });
  });

  it("unbinds the endpoint when opening the event stream fails", async () => {
    configureProduct();
    const client = {
      request: async () => ({}),
      stream: async () => {
        throw new Error("host.events unavailable");
      },
    };
    const ready = mocks.registrations.get("host.ready")?.handler;

    // Binding is synchronous; the stream-open rejection is delivered on a later
    // microtask. Assert both moments explicitly instead of relying on await order.
    expect(ready!("host.ready", {}, { client })).toEqual({ ok: true });
    expect(isReady()).toBe(true);

    await flush();

    expect(isReady()).toBe(false);
  });

  it("unbinds the endpoint when the event stream ends", async () => {
    configureProduct();
    const client = {
      request: async () => ({}),
      stream: async () => ({
        [Symbol.asyncIterator]() {
          return this;
        },
        next: async () => ({ done: true, value: undefined }),
      }),
    };
    const ready = mocks.registrations.get("host.ready")?.handler;

    // The stream ends asynchronously; binding happens before the first read.
    expect(ready!("host.ready", {}, { client })).toEqual({ ok: true });
    expect(isReady()).toBe(true);

    await flush();

    expect(isReady()).toBe(false);
  });
});
