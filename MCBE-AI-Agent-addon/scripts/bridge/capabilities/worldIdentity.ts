import { world } from "@minecraft/server";

import { isWorldReady } from "./eval/lifecycle";

const PROPERTY = "mcbe_agent:world_id";
const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

type IdentityWorld = {
  getDynamicProperty(identifier: string): unknown;
  setDynamicProperty(identifier: string, value?: string): void;
};

function unavailable(stage: string): Record<string, unknown> {
  return { ok: false, reason: "WORLD_ID_UNAVAILABLE", stage };
}

function generateUuidV4(): string {
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (digit) => {
    const n = Math.floor(Math.random() * 16);
    return (digit === "x" ? n : (n & 3) | 8).toString(16);
  });
}

/**
 * Resolve the save-scoped world UUID. An existing valid UUIDv4 is reused
 * read-only; a missing value is initialized and verified by read-back before
 * it may be used. Read, write and read-back never yield to the event loop.
 */
export function readWorldIdentity(
  target: IdentityWorld,
  ready: boolean,
): Record<string, unknown> {
  if (!ready) return unavailable("not_ready");
  let raw: unknown;
  try {
    raw = target.getDynamicProperty(PROPERTY);
  } catch {
    return unavailable("read_failed");
  }
  if (raw !== undefined) {
    if (typeof raw === "string" && UUID_V4.test(raw)) {
      return { ok: true, world_id: raw.toLowerCase(), source: "existing" };
    }
    // Preserve the original value for troubleshooting; never overwrite it.
    return unavailable("invalid_value");
  }
  const id = generateUuidV4();
  try {
    target.setDynamicProperty(PROPERTY, id);
  } catch {
    return unavailable("write_failed");
  }
  let stored: unknown;
  try {
    stored = target.getDynamicProperty(PROPERTY);
  } catch {
    return unavailable("readback_mismatch");
  }
  if (stored !== id) return unavailable("readback_mismatch");
  return { ok: true, world_id: id, source: "created" };
}

/** Only the product pack chooses the id; never take it from chat or model input. */
export function getWorldIdentity(): Record<string, unknown> {
  return readWorldIdentity(world, isWorldReady());
}
