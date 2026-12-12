import { beforeEach, describe, expect, it, vi } from "vitest";

import { __resetMinecraftServerMock } from "@minecraft/server";

import { isReady, resetHostClientForTests } from "../../scripts/bridge/hostClient";

const mocks = vi.hoisted(() => ({
  registrations: new Map<string, { handler: (...args: unknown[]) => unknown; options?: { replace?: boolean } }>(),
}));

vi.mock("../../scripts/bridge/sdk", () => ({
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
    resetHostClientForTests();
    __resetMinecraftServerMock();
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
    expect(identity("get_world_identity", { world_id: "other" }, {})).toEqual(firstId);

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
