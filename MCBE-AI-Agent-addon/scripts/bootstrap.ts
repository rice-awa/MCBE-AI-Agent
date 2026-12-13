import { handleRunWorldCommand, registerCapability } from "./bridge/sdk";
import { bind, clear, isReady, openEvents } from "./bridge/hostClient";
import { handleHostEvent, handleHostEventsClosed } from "./bridge/hostSync";
import { registerEvalCapabilities } from "./bridge/capabilities/eval";
import { closeHostWork, resetRiskNotices } from "./bridge/capabilities/eval/execute";
import { markWorldReady } from "./bridge/capabilities/eval/lifecycle";
import { registerPlayerLeaveCleanup } from "./bridge/capabilities/eval/subscriptions";
import { handleFindEntities, type FindEntitiesRequest } from "./bridge/capabilities/findEntities";
import { handleGetLookBlock, type GetLookBlockRequest } from "./bridge/capabilities/getLookBlock";
import { getWorldIdentity } from "./bridge/capabilities/worldIdentity";
import { registerUiEntry } from "./ui/entry";

/** Register a product capability that takes only a payload. */
function registerPayloadCapability<T>(
  name: string,
  handler: (payload: T) => Record<string, unknown>,
): void {
  registerCapability(
    name,
    (_capability, payload) => handler(payload as T),
    { replace: true },
  );
}

/**
 * Called by the SDK bootstrap after world load and before the bridge admits the
 * server. Registers the product command and read-only world capabilities on top
 * of the SDK defaults (player snapshot and inventory snapshot).
 */
export function configureProduct(): void {
  registerUiEntry();
  registerPayloadCapability("get_world_identity", getWorldIdentity);

  registerCapability(
    "host.ready",
    (_capability, _payload, context) => {
      const client = context.client;
      if (!client) {
        return {
          ok: false,
          error: { code: "BRIDGE_NOT_READY", message: "host.ready arrived without an endpoint client" },
        };
      }
      if (isReady()) closeHostWork();
      bind(client);
      resetRiskNotices();
      // A closed event stream means this endpoint can no longer issue reverse
      // requests; drop it so the UI reports "not connected" until the host
      // sends `host.ready` again on a fresh connection.
      openEvents(handleHostEvent, () => {
        closeHostWork();
        handleHostEventsClosed();
        clear();
      });
      return { ok: true };
    },
    { replace: true }
  );

  registerPayloadCapability<{ command?: unknown; player?: unknown }>(
    "run_world_command",
    (payload) => handleRunWorldCommand(payload) as Record<string, unknown>,
  );
  registerPayloadCapability<GetLookBlockRequest>(
    "get_look_block",
    (payload) => handleGetLookBlock(payload) as Record<string, unknown>,
  );
  registerPayloadCapability<FindEntitiesRequest>(
    "find_entities",
    (payload) => handleFindEntities(payload) as Record<string, unknown>,
  );
  // get_inventory_snapshot comes from the SDK defaults; do not override it.
  registerEvalCapabilities(registerCapability);
  markWorldReady();
  registerPlayerLeaveCleanup();
}
