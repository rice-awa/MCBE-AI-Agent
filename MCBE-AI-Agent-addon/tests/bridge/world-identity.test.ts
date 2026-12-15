import { afterEach, describe, expect, it, vi } from "vitest";

import { world } from "@minecraft/server";

import {
  getWorldIdentity,
  readWorldIdentity,
} from "../../scripts/bridge/capabilities/worldIdentity";
import {
  markWorldReady,
  resetLifecycleForTests,
} from "../../scripts/bridge/capabilities/eval/lifecycle";

const PROPERTY = "mcbe_agent:world_id";
const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

/** A save store that outlives any one script runtime. */
class SaveStore {
  private readonly values = new Map<string, unknown>();
  readonly world = {
    getDynamicProperty: (key: string) => this.values.get(key),
    setDynamicProperty: (key: string, value?: string) => {
      if (value === undefined) this.values.delete(key);
      else this.values.set(key, value);
    },
  };

  seed(value: unknown): void {
    this.values.set(PROPERTY, value);
  }

  read(): unknown {
    return this.values.get(PROPERTY);
  }

  delete(): void {
    this.values.delete(PROPERTY);
  }
}

describe("world identity", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    resetLifecycleForTests();
  });

  it("reuses a valid saved UUIDv4 without writing", () => {
    const store = new SaveStore();
    const saved = "3f46fcde-9d11-4e50-a62c-87da5284a98f";
    store.seed(saved);
    const set = vi.spyOn(store.world, "setDynamicProperty");
    expect(readWorldIdentity(store.world, true)).toEqual({
      ok: true,
      world_id: saved,
      source: "existing",
    });
    expect(set).not.toHaveBeenCalled();
    expect(store.read()).toBe(saved);
  });

  it("initializes once and survives a rebuilt script runtime", () => {
    const store = new SaveStore();
    const first = readWorldIdentity(store.world, true);
    expect(first).toMatchObject({ ok: true, source: "created" });
    expect(String(first.world_id)).toMatch(UUID_V4);
    expect(store.read()).toBe(first.world_id);

    // A fresh runtime reads the same save property instead of minting a new id.
    const second = readWorldIdentity(store.world, true);
    expect(second).toEqual({ ok: true, world_id: first.world_id, source: "existing" });
  });

  it("rejects a corrupted value without overwriting it", () => {
    const store = new SaveStore();
    store.seed("not-a-uuid");
    const set = vi.spyOn(store.world, "setDynamicProperty");
    expect(readWorldIdentity(store.world, true)).toEqual({
      ok: false,
      reason: "WORLD_ID_UNAVAILABLE",
      stage: "invalid_value",
    });
    expect(set).not.toHaveBeenCalled();
    expect(store.read()).toBe("not-a-uuid");
  });

  it("reports not_ready before the world is loaded", () => {
    const store = new SaveStore();
    expect(readWorldIdentity(store.world, false)).toEqual({
      ok: false,
      reason: "WORLD_ID_UNAVAILABLE",
      stage: "not_ready",
    });
    expect(store.read()).toBeUndefined();
  });

  it("reports read failures", () => {
    const store = new SaveStore();
    store.world.getDynamicProperty = () => {
      throw new Error("read failed");
    };
    expect(readWorldIdentity(store.world, true)).toEqual({
      ok: false,
      reason: "WORLD_ID_UNAVAILABLE",
      stage: "read_failed",
    });
  });

  it("reports write failures without exposing a new id", () => {
    const store = new SaveStore();
    store.world.setDynamicProperty = () => {
      throw new Error("write failed");
    };
    expect(readWorldIdentity(store.world, true)).toEqual({
      ok: false,
      reason: "WORLD_ID_UNAVAILABLE",
      stage: "write_failed",
    });
    expect(store.read()).toBeUndefined();
  });

  it("detects a silent write failure through read-back", () => {
    const store = new SaveStore();
    store.world.setDynamicProperty = () => {};
    expect(readWorldIdentity(store.world, true)).toEqual({
      ok: false,
      reason: "WORLD_ID_UNAVAILABLE",
      stage: "readback_mismatch",
    });
  });

  it("detects a read-back that returns a different value", () => {
    const store = new SaveStore();
    store.world.setDynamicProperty = () => store.seed("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa");
    expect(readWorldIdentity(store.world, true)).toEqual({
      ok: false,
      reason: "WORLD_ID_UNAVAILABLE",
      stage: "readback_mismatch",
    });
  });

  it("exposes the capability result through the registered handler", () => {
    vi.restoreAllMocks();
    resetLifecycleForTests();
    world.setDynamicProperty(PROPERTY, undefined);
    markWorldReady();
    const first = getWorldIdentity();
    expect(first).toMatchObject({ ok: true, source: "created" });
    expect(getWorldIdentity()).toEqual({
      ok: true,
      world_id: first.world_id,
      source: "existing",
    });
    world.setDynamicProperty(PROPERTY, undefined);
  });
});
