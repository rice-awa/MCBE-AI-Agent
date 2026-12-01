import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  bind,
  clear,
  formatHostError,
  getClient,
  isReady,
  openEvents,
  requestSession,
  resetHostClientForTests,
  submitChat,
  toHostError,
} from "../../scripts/bridge/hostClient";

type Item = Record<string, unknown>;

/** Minimal async iterable that mimics the SDK `IncomingStream`. */
function createFakeStream(items: Item[] = []) {
  const stream = {
    index: 0,
    cancelled: false,
    cancel() {
      this.cancelled = true;
    },
    [Symbol.asyncIterator]() {
      return this;
    },
    async next() {
      if (this.index >= items.length) return { done: true, value: undefined } as const;
      const value = items[this.index];
      this.index += 1;
      return { done: false, value } as const;
    },
  };
  return stream;
}

/** Async iterable that stays open until `cancel()` is called. */
function createOpenStream() {
  let finish: ((result: IteratorResult<unknown>) => void) | null = null;
  const stream = {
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

/** The SDK resolves requests with the whole MCBEWS/2 response envelope. */
function envelope(result: Record<string, unknown>, meta: Record<string, unknown> = {}): Record<string, unknown> {
  return { v: "MCBEWS/2", kind: "response", id: "p.epoch.1", result, meta };
}

describe("host client", () => {
  beforeEach(() => {
    resetHostClientForTests();
  });

  describe("submitChat", () => {
    it("returns BRIDGE_NOT_READY when no endpoint is bound", async () => {
      expect(isReady()).toBe(false);
      const result = await submitChat("Alex", "default", "hi");
      expect(result).toMatchObject({ ok: false, accepted: false, reason: "BRIDGE_NOT_READY", response_id: null });
    });

    it("sends the host business method and maps an accepted result", async () => {
      const requests: Array<{ method: string; params: unknown }> = [];
      const client = {
        request: async (method: string, params: unknown) => {
          requests.push({ method, params });
          return envelope({ ok: true, accepted: true, reason: "ACCEPTED", response_id: "resp-1" });
        },
        stream: async () => createFakeStream(),
      };
      bind(client);

      const result = await submitChat("Alex", "conv-1", "你好");

      expect(result).toEqual({ ok: true, accepted: true, reason: "ACCEPTED", response_id: "resp-1" });
      expect(requests).toEqual([
        {
          method: "host.chat.submit",
          params: { player_name: "Alex", conversation_id: "conv-1", message: "你好" },
        },
      ]);
    });

    it("maps a busy result without treating it as a transport error", async () => {
      bind({
        request: async () => envelope({ ok: true, accepted: false, reason: "QUEUE_FULL", response_id: null }),
        stream: async () => createFakeStream(),
      });

      const result = await submitChat("Alex", undefined, "hi");

      expect(result).toMatchObject({ ok: true, accepted: false, reason: "QUEUE_FULL" });
    });

    it("maps a structured host failure", async () => {
      bind({
        request: async () => envelope({ ok: false, error: { code: "REJECTED", message: "not allowed" } }),
        stream: async () => createFakeStream(),
      });

      const result = await submitChat("Alex", "default", "hi");

      expect(result.ok).toBe(false);
      expect(result.reason).toBe("REJECTED");
      expect(result.error).toEqual({ code: "REJECTED", message: "not allowed" });
    });

    it("converts a thrown RemoteCallError into a structured result", async () => {
      const remoteError = Object.assign(new Error("UNSUPPORTED_METHOD: nope"), {
        name: "RemoteCallError",
        code: "UNSUPPORTED_METHOD",
      });
      bind({
        request: async () => {
          throw remoteError;
        },
        stream: async () => createFakeStream(),
      });

      const result = await submitChat("Alex", "default", "hi");

      expect(result).toMatchObject({ ok: false, accepted: false, reason: "UNSUPPORTED_METHOD" });
      expect(result.error?.code).toBe("UNSUPPORTED_METHOD");
    });

    it("does not treat a bare payload without the SDK envelope as success", async () => {
      bind({
        // Regression: a raw payload (no `result` wrapper) must not be accepted.
        request: async () => ({ ok: true, accepted: true, reason: "ACCEPTED" }),
        stream: async () => createFakeStream(),
      });

      const result = await submitChat("Alex", "default", "hi");

      expect(result.ok).toBe(false);
      expect(result.accepted).toBe(false);
    });

    it("converts a timeout into TIMEOUT", async () => {
      const timeout = Object.assign(new Error("request timed out"), { name: "RequestTimeoutError" });
      bind({
        request: async () => {
          throw timeout;
        },
        stream: async () => createFakeStream(),
      });

      const result = await submitChat("Alex", "default", "hi");
      expect(result.reason).toBe("TIMEOUT");
    });
  });

  describe("requestSession", () => {
    it("passes conversation and session ids and maps result data", async () => {
      const requests: Array<{ method: string; params: unknown }> = [];
      bind({
        request: async (method: string, params: unknown) => {
          requests.push({ method, params });
          return envelope({ ok: true, action: "switch", data: { conversation_id: "conv-2" } });
        },
        stream: async () => createFakeStream(),
      });

      const result = await requestSession("Alex", "switch", "conv-2");

      // The envelope's `meta` is ignored; only `result` is business data.
      expect(result).toEqual({ ok: true, action: "switch", data: { conversation_id: "conv-2" } });
      expect(requests).toEqual([
        {
          method: "host.session.request",
          params: { player_name: "Alex", action: "switch", conversation_id: "conv-2" },
        },
      ]);
    });

    it("passes a session id for restore and maps a structured error", async () => {
      const requests: Array<{ method: string; params: unknown }> = [];
      bind({
        request: async (method: string, params: unknown) => {
          requests.push({ method, params });
          return envelope({ ok: false, action: "restore", error: { code: "NOT_FOUND", message: "missing" } });
        },
        stream: async () => createFakeStream(),
      });

      const result = await requestSession("Alex", "restore", undefined, "sess-1");

      expect(result.ok).toBe(false);
      expect(result.error).toEqual({ code: "NOT_FOUND", message: "missing" });
      expect(requests[0].params).toEqual({
        player_name: "Alex",
        action: "restore",
        session_id: "sess-1",
      });
    });

    it("returns BRIDGE_NOT_READY when unbound", async () => {
      const result = await requestSession("Alex", "list");
      expect(result.ok).toBe(false);
      expect(result.error?.code).toBe("BRIDGE_NOT_READY");
    });

    it("maps a thrown request error into a structured failure", async () => {
      bind({
        request: async () => {
          throw Object.assign(new Error("remote closed"), { name: "RequestClosedError" });
        },
        stream: async () => createFakeStream(),
      });

      const result = await requestSession("Alex", "save", "conv-1");

      expect(result.ok).toBe(false);
      expect(result.action).toBe("save");
      expect(result.error?.code).toBe("CONNECTION_CLOSED");
    });
  });

  describe("host.events subscription", () => {
    it("delivers items and reports closure when the stream ends", async () => {
      const stream = createFakeStream([{ type: "notice", message: "hello" }]);
      bind({ request: async () => ({}), stream: async () => stream });

      const items: Item[] = [];
      const onClose = vi.fn();
      openEvents((item) => items.push(item), onClose);
      await flush();

      expect(items).toEqual([{ type: "notice", message: "hello" }]);
      expect(onClose).toHaveBeenCalledTimes(1);
    });

    it("cancels the previous stream when a new connection rebinds", async () => {
      const first = createOpenStream();
      const second = createOpenStream();
      const streams = [first, second];
      let index = 0;
      bind({
        request: async () => ({}),
        stream: async () => streams[Math.min(index++, streams.length - 1)],
      });

      openEvents(() => {});
      await flush();
      expect(first.cancelled).toBe(false);

      openEvents(() => {});
      await flush();

      expect(first.cancelled).toBe(true);
    });

    it("surfaces a stream-open error to onClose", async () => {
      const error = Object.assign(new Error("unsupported capability"), { code: "UNSUPPORTED_METHOD" });
      bind({
        request: async () => ({}),
        stream: async () => {
          throw error;
        },
      });

      const onClose = vi.fn();
      openEvents(() => {}, onClose);
      await flush();

      expect(onClose).toHaveBeenCalledTimes(1);
      expect(onClose.mock.calls[0][0]).toBe(error);
    });

    it("clear() cancels the stream and unbinds the endpoint", async () => {
      const stream = createOpenStream();
      bind({ request: async () => ({}), stream: async () => stream });
      openEvents(() => {});
      await flush();

      clear();

      expect(stream.cancelled).toBe(true);
      expect(isReady()).toBe(false);
      expect(getClient()).toBeNull();
    });
  });

  describe("error helpers", () => {
    it("formats structured errors", () => {
      expect(formatHostError({ code: "X", message: "y" })).toBe("X: y");
      expect(formatHostError(undefined)).toBe("未知错误");
      expect(toHostError(new Error("boom"))).toEqual({ code: "REQUEST_FAILED", message: "boom" });
    });

    it("recognizes SDK errors even when the class name was mangled", () => {
      expect(toHostError(new Error("request timed out")).code).toBe("TIMEOUT");
      expect(toHostError(new Error("endpoint closed")).code).toBe("CONNECTION_CLOSED");
      expect(toHostError(new Error("request cancelled")).code).toBe("CONNECTION_CLOSED");
      expect(toHostError({ name: "StreamError", code: "TIMEOUT", message: "idle" })).toEqual({
        code: "TIMEOUT",
        message: "idle",
      });
    });
  });
});
