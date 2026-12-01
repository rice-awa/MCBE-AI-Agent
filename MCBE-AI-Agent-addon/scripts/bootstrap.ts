import { registerCapability } from "./bridge/sdk";
import { bind, clear, openEvents } from "./bridge/hostClient";
import { handleHostEvent, handleHostEventsClosed } from "./bridge/hostSync";
import { registerUiEntry } from "./ui/entry";

/** Register the read-only product surface alongside the SDK defaults. */
function registerRejectingCapability(name: string, message: string): void {
  registerCapability(name, () => ({ ok: false, error: { code: "UNSUPPORTED_CAPABILITY", message } }), {
    replace: true,
  });
}

/**
 * Called by the SDK bootstrap after world load and before the bridge admits the
 * server. Only `get_player_snapshot` (SDK default) and `host.ready` are exposed;
 * write-world and inventory capabilities are explicitly rejected.
 */
export function configureProduct(): void {
  registerUiEntry();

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
      bind(client);
      // A closed event stream means this endpoint can no longer issue reverse
      // requests; drop it so the UI reports "not connected" until the host
      // sends `host.ready` again on a fresh connection.
      openEvents(handleHostEvent, () => {
        handleHostEventsClosed();
        clear();
      });
      return { ok: true };
    },
    { replace: true }
  );

  registerRejectingCapability("run_world_command", "product addon does not expose world commands");
  registerRejectingCapability("get_inventory_snapshot", "product addon does not expose inventory snapshots");
}
