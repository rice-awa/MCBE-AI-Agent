/**
 * Canonical MCBEWS/2 addon entry points.
 *
 * The product addon consumes the sibling `mcbe-ws-sdk` TypeScript source at
 * the same tag as the deployed Python wheel. Codec, transport, reassembly and
 * negotiation live in the SDK; this file only re-exports them so product code
 * never copies wire logic.
 */
export {
  activateBridge,
  getV2Endpoint,
  registerBridgeRouter,
  registerCapability,
  registerV2Stream,
  unregisterCapability,
} from "../../../mcbe-ws-sdk/addon/scripts/bridge/router";

export type {
  CapabilityContext,
  CapabilityHandler,
  CapabilityRegistration,
  RegisterCapabilityOptions,
  V2CapabilityClient,
} from "../../../mcbe-ws-sdk/addon/scripts/bridge/capabilityRegistry";

export { handleRunWorldCommand } from "../../../mcbe-ws-sdk/addon/scripts/bridge/capabilities/runWorldCommand";

export { startAddon } from "../../../mcbe-ws-sdk/addon/scripts/bootstrap";

export { utf8ByteLength } from "../../../mcbe-ws-sdk/addon/scripts/bridge/chunking";
