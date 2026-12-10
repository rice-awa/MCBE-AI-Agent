import { world, type Entity } from "@minecraft/server";

export type EntitySnapshot = {
  id: string;
  typeId: string;
  position: {
    x: number;
    y: number;
    z: number;
  };
  nameTag?: string;
  dimension?: string;
};

export type FindEntitiesRequest = {
  target?: string;
  entity_type?: string;
  radius?: number;
};

export type CapabilityResult<T> =
  | { ok: true; payload: T }
  | { ok: false; error: { code: string; message: string } };

export function normalizeEntitySnapshot(
  entity: Pick<Entity, "id" | "typeId" | "location"> & {
    nameTag?: string;
    dimension?: { id: string };
  },
): EntitySnapshot {
  // MCBEWS/2 only accepts finite safe integers; coordinates are rounded, and
  // absent optional fields are omitted because `undefined` is not a wire value.
  return {
    id: entity.id,
    typeId: entity.typeId,
    position: {
      x: Math.round(entity.location.x),
      y: Math.round(entity.location.y),
      z: Math.round(entity.location.z),
    },
    ...(entity.nameTag === undefined ? {} : { nameTag: entity.nameTag }),
    ...(entity.dimension === undefined ? {} : { dimension: entity.dimension.id }),
  };
}

/** Find entities around the exact target player. */
export function handleFindEntities(
  payload: FindEntitiesRequest,
): CapabilityResult<{ entities: EntitySnapshot[] }> {
  const target = typeof payload.target === "string" ? payload.target.trim() : "";
  if (!target) {
    return {
      ok: false,
      error: { code: "INVALID_PARAMS", message: "必须指定玩家" },
    };
  }

  const entityType = typeof payload.entity_type === "string" ? payload.entity_type.trim() : "";
  if (!entityType) {
    return {
      ok: false,
      error: { code: "INVALID_PARAMS", message: "entity_type 不能为空" },
    };
  }

  const player = world.getPlayers({ name: target })[0];
  if (!player) {
    return {
      ok: false,
      error: { code: "PLAYER_NOT_FOUND", message: `玩家未找到: ${target}` },
    };
  }

  const radius =
    typeof payload.radius === "number" && Number.isFinite(payload.radius)
      ? Math.max(1, Math.min(payload.radius, 128))
      : 32;

  const entities = player.dimension.getEntities({
    type: entityType,
    location: player.location,
    maxDistance: radius,
  });

  return {
    ok: true,
    payload: { entities: entities.map(normalizeEntitySnapshot) },
  };
}
