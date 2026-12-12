import { world } from "@minecraft/server";

const PROPERTY = "mcbe_agent:world_id";

/** Only the product pack chooses the id; never take it from chat or model input. */
export function getWorldIdentity(): Record<string, unknown> {
  try {
    let id = world.getDynamicProperty(PROPERTY);
    if (id === undefined) {
      // A namespace, not a credential. This callback does not yield between read and write.
      id = "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (digit) => {
        const n = Math.floor(Math.random() * 16);
        return (digit === "x" ? n : (n & 3) | 8).toString(16);
      });
      world.setDynamicProperty(PROPERTY, id);
    }
    if (typeof id === "string" && id.length === 36) return { ok: true, world_id: id };
  } catch {
    // Never bind an ephemeral id if the world could not persist it.
  }
  return { ok: false, reason: "WORLD_ID_UNAVAILABLE" };
}
