import { describe, expect, it, vi } from "vitest";

import { encode } from "../../../mcbe-ws-sdk/addon/scripts/bridge/v2/codec";
import {
  handleFindEntities,
  normalizeEntitySnapshot,
} from "../../scripts/bridge/capabilities/findEntities";

vi.mock("@minecraft/server", () => ({
  world: {
    getPlayers: vi.fn(),
  },
}));

import { world } from "@minecraft/server";

describe("findEntities", () => {
  it("rounds coordinates to integers", () => {
    const result = normalizeEntitySnapshot({
      id: "1",
      typeId: "minecraft:cow",
      location: { x: 1.2, y: 64.8, z: -3.4 },
    });

    expect(result.position).toEqual({ x: 1, y: 65, z: -3 });
  });

  it("requires a target player and a non-empty entity type", () => {
    expect(handleFindEntities({ entity_type: "minecraft:cow" })).toMatchObject({
      ok: false,
      error: { code: "INVALID_PARAMS" },
    });
    expect(handleFindEntities({ target: "Alex" })).toMatchObject({
      ok: false,
      error: { code: "INVALID_PARAMS" },
    });
  });

  it("returns PLAYER_NOT_FOUND when the target is offline", () => {
    (world.getPlayers as ReturnType<typeof vi.fn>).mockReturnValue([]);
    expect(
      handleFindEntities({ target: "Alex", entity_type: "minecraft:cow" }),
    ).toMatchObject({ ok: false, error: { code: "PLAYER_NOT_FOUND" } });
  });

  it("uses the target player location as the query anchor", () => {
    const getEntities = vi.fn(() => [
      {
        id: "1",
        typeId: "minecraft:cow",
        location: { x: 100, y: 64, z: 200 },
      },
    ]);
    const mockPlayer = {
      dimension: { getEntities },
      location: { x: 100, y: 64, z: 200 },
    };
    (world.getPlayers as ReturnType<typeof vi.fn>).mockReturnValue([mockPlayer]);

    const response = handleFindEntities({
      entity_type: "minecraft:cow",
      radius: 32,
      target: "Steve",
    });

    expect(world.getPlayers).toHaveBeenCalledWith({ name: "Steve" });
    expect(getEntities).toHaveBeenCalledWith({
      type: "minecraft:cow",
      location: { x: 100, y: 64, z: 200 },
      maxDistance: 32,
    });
    expect(response).toEqual({
      ok: true,
      payload: {
        entities: [
          {
            id: "1",
            typeId: "minecraft:cow",
            position: { x: 100, y: 64, z: 200 },
          },
        ],
      },
    });
    // `undefined` is not a MCBEWS/2 wire value; absent fields must be omitted.
    expect(() =>
      encode({ v: "MCBEWS/2", kind: "response", id: "p.epoch1.1", result: response }),
    ).not.toThrow();
  });

  it("clamps radius into [1, 128]", () => {
    const getEntities = vi.fn(() => []);
    const mockPlayer = {
      dimension: { getEntities },
      location: { x: 0, y: 64, z: 0 },
    };
    (world.getPlayers as ReturnType<typeof vi.fn>).mockReturnValue([mockPlayer]);

    handleFindEntities({ target: "Alex", entity_type: "minecraft:cow", radius: 0 });
    expect(getEntities).toHaveBeenLastCalledWith(
      expect.objectContaining({ maxDistance: 1 }),
    );

    handleFindEntities({ target: "Alex", entity_type: "minecraft:cow", radius: 999 });
    expect(getEntities).toHaveBeenLastCalledWith(
      expect.objectContaining({ maxDistance: 128 }),
    );
  });
});
