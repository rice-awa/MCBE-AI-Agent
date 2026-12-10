import { startAddon } from "./bridge/sdk";
import { configureProduct } from "./bootstrap";

// The SDK owns event subscription, world-load initialization, tool player
// creation and MCBEWS/2 negotiation. Product capabilities are registered in
// `configureProduct` before the bridge admits the server.
startAddon(configureProduct);
