# Research: sapi-docs MCP live contract

- **Query**: Tool names/schemas, version resolution for MCBE 1.21.132.1, exact SAPI signatures
- **Scope**: external live MCP (`https://sapi.dogelake.cn/mcp`) via `fastmcp.Client`
- **Date**: 2026-12-11
- **Access path**: direct FastMCP client (the native `mcp__sapi-docs__*` tools were not exposed
  in this agent session; the same endpoint configured in `~/.mcp.json` was called directly with
  `fastmcp.Client` from the project `.venv`)

## Findings

### 1. Server and transport

- URL: `https://sapi.dogelake.cn/mcp`
- Transport: streamable HTTP (`MCPToolset(url)` works unchanged; see `pydantic-ai-mcp.md`)
- Live `list_tools()` returned **11 tools**.

### 2. Actual tool names and input schemas

All schemas are JSON Schema draft-07, `type: object`.

| Tool | Required | Properties (name: type / description) |
|---|---|---|
| `search_docs` | `query` | `query: string`; `module?: string`; `limit?: integer` 1–30 (default 8) |
| `get_page` | `path` | `path: string` (doc path or full URL, e.g. `/server/classes/Player`) |
| `list_modules` | — | none |
| `list_symbols` | `module` | `module: string`; `limit?: integer` 1–200 (default 80) |
| `get_llms_index` | — | `module?: string` |
| `get_symbol` | — | `name?: string`; `module?: string`; `path?: string`; `member?: string` (filter to one member) |
| `search_by_tag` | `tag` | `tag: string` (event / player / block / component …); `module?: string`; `limit?: integer` 1–200 (default 40) |
| `get_examples` | — | `symbol?: string`; `module?: string`; `keyword?: string`; `limit?: integer` 1–20 (default 5) |
| `get_versions` | — | none |
| `resolve_versions` | `gameVersion` | `gameVersion: string`; `track?: "stable"\|"preview"\|"auto"` (default auto); `modules?: string[]` |
| `init_script_project` | `language` | `language: "ts"\|"js"`; `packName?`, `modules?`, `track?`, `gameVersion?`, `includeEmptyResourcePack?` |

`resolve_versions` and `get_versions` are the intended version source:
`get_versions` returns the docs site's **locked** versions, while `resolve_versions` maps a
player's game version to a recommended package set.

### 3. Docs lock vs device version

`get_versions` (docs site lock, generated 2026-08-20):

- Game version: **1.26.50.25**
- `@minecraft/server`: manifest `2.11.0-beta`, locked `2.11.0-beta.1.26.50-preview.25`,
  stable `2.9.0`, preview `2.11.0-beta.1.26.50-preview.25`
- `@minecraft/server-ui`: manifest `2.3.0-beta`, stable `2.1.0`
- `@minecraft/vanilla-data`: `1.26.50-preview`

`resolve_versions(gameVersion="1.21.132.1")` (the device version in the task brief):

**stable track (recommended for a device on a stable client)**

```text
轨道: stable
min_engine_version: [1, 21, 132]
- @minecraft/server: manifest=2.5.0  api=2.5.0  matchedMc=1.21.132
- @minecraft/server-ui: manifest=2.0.0  api=2.0.0  matchedMc=1.21.84
- @minecraft/vanilla-data: manifest=1.21.131  api=1.21.131  matchedMc=1.21.131
```

**preview track (auto inference for a four-part version)**

```text
轨道: preview
- @minecraft/server: manifest=2.3.0-beta  api=2.3.0  matchedMc=1.21.130.22
- @minecraft/server-ui: manifest=2.0.0-beta  api=2.0.0  matchedMc=1.21.100.20
- @minecraft/vanilla-data: manifest=1.21.131
```

Because `1.21.132.1` has four parts, `track="auto"` infers **preview** and recommends
`2.3.0-beta`. For a stable device, call `track="stable"` and get `2.5.0`.

Stable-track mapping around the device version (used to reason about availability):

| Game version | `@minecraft/server` (stable) | matchedMc |
|---|---|---|
| 1.21.90 | 2.0.0 | 1.21.84 |
| 1.21.100 | 2.1.0 | 1.21.95 |
| 1.21.110 | 2.2.0 | 1.21.102 |
| 1.21.120 | 2.3.0 | 1.21.114 |
| 1.21.130 | 2.4.0 | 1.21.124 |
| **1.21.132** | **2.5.0** | **1.21.132** |
| 1.26.0 | 2.5.0 | 1.21.132 |
| 1.26.20 | 2.7.0 | 1.26.14 |
| 1.26.40 | 2.9.0 | 1.26.36 |
| 1.26.50 | 2.10.0 | 1.26.44 |

**Version-gap caveat (potential blocker, not verified on device):** the current addon manifest
(`MCBE-AI-Agent-addon/behavior_packs/MCBE-AI-Agent/manifest.json`) declares
`@minecraft/server` **2.8.0** and `@minecraft/server-ui` **2.1.0** (and `package.json` pins the
same 2.8.0 / 2.1.0), while `1.21.132.1` resolves only to `2.5.0` stable (`2.3.0-beta` preview).
`2.8.0` is not in the resolve table at all (the table jumps 2.7.0 at 1.26.20 → 2.9.0 at 1.26.40).
If the device really is `1.21.132.1`, the addon's declared dependency is above the module
versions that client provides and the pack may not load. This must be resolved or confirmed by
the device-smoke owner before claiming R4 passes. The dynamic-JS API surface itself uses only
long-standing symbols (below), so the API choice is not the issue — the manifest dependency is.

### 4. The docs-site `Beta` marker

Nearly every page (even `World`, `Player`, `Entity`, `ItemStack`) is marked **`Beta`** at the
class level. This is because the site is locked to `@minecraft/server 2.11.0-beta`
(`get_versions`); it is a site-wide marker, **not** a per-symbol availability signal. Per-member
tags are meaningful, e.g. `Player.chatDisplayName` is `[beta, experimental]` while
`Player.name` has no tag. `get_symbol` surfaces the same tags as `[worldMutation]`,
`[earlyExecution]`, `[beta, experimental]`, etc.

For the Skill: do not tell the model “Beta means unavailable on 1.21.132”; instead instruct it
to check the member tags and prefer untagged stable members.

### 5. Verified API signatures and event properties

All verified live with `get_symbol` / `get_page` / `get_examples`.

#### World / Dimension

```ts
import { world } from '@minecraft/server';

world.getDimension(dimensionId: string): Dimension
world.getAllPlayers(): Player[]
world.sendMessage(message: RawMessage | string | (RawMessage | string)[]): void

world.afterEvents.playerSpawn: PlayerSpawnAfterEventSignal   // [earlyExecution]
world.afterEvents.playerInteractWithBlock: PlayerInteractWithBlockAfterEventSignal  // [earlyExecution]
```

`WorldAfterEvents` (partial, verified):

| Member | Type |
|---|---|
| `playerSpawn` | `PlayerSpawnAfterEventSignal` |
| `playerJoin` | `PlayerJoinAfterEventSignal` |
| `playerInteractWithBlock` | `PlayerInteractWithBlockAfterEventSignal` |

#### Player / Entity

```ts
// Entity (Player extends Entity)
readonly location: Vector3
readonly dimension: Dimension
readonly id: string
readonly typeId: string
readonly isValid: boolean

// Player
readonly name: string
sendMessage(message: RawMessage | string | (RawMessage | string)[]): void
getGameMode(): GameMode
readonly onScreenDisplay: ScreenDisplay
```

`Player.location` and `Player.dimension` are **inherited from `Entity`**; `get_symbol` for
`Player` with `member="location"` reports “未找到成员” because it only lists members declared
on `Player`. Query `Entity` to verify them.

#### Dimension / Block

```ts
readonly id: string                                  // Dimension
spawnEntity(identifier: EntityIdentifierType<NoInfer<T>>, location: Vector3,
            options?: SpawnEntityOptions): Entity    // [worldMutation]
getBlock(location: Vector3): Block | undefined
getBlockAbove(location: Vector3, options?: BlockRaycastOptions): Block | undefined
getBlockBelow(location: Vector3, options?: BlockRaycastOptions): Block | undefined
getBlockFromRay(location: Vector3, direction: Vector3,
                options?: BlockRaycastOptions): BlockRaycastHit | undefined

readonly location: Vector3                           // Block
readonly typeId: string                              // Block
setType(blockType: BlockType | string): void         // [worldMutation]
```

#### ItemStack

```ts
readonly typeId: string
readonly maxAmount: number
amount: number                                        // [worldMutation]
```

#### `playerSpawn` event

```ts
class PlayerSpawnAfterEvent {
  initialSpawn: boolean;   // true on first spawn after joining
  player: Player;
}
class PlayerSpawnAfterEventSignal {
  subscribe(callback: (arg0: PlayerSpawnAfterEvent) => void): (arg0: PlayerSpawnAfterEvent) => void;
  unsubscribe(callback: (arg0: PlayerSpawnAfterEvent) => void): void;
}
```

Official example (from `get_examples keyword="playerSpawn"`):

```ts
world.afterEvents.playerSpawn.subscribe(event => {
  const targetLocation = event.player.location;
  // ...
});
```

#### `playerInteractWithBlock` event (long-press diamond skeleton)

```ts
class PlayerInteractWithBlockAfterEvent {
  readonly beforeItemStack?: ItemStack | undefined;
  readonly block: Block;
  readonly blockFace: Direction;
  readonly faceLocation: Vector3;
  readonly isFirstEvent: boolean;   // true on initial press, false on held repeats
  readonly itemStack?: ItemStack | undefined;
  readonly player: Player;
}
class PlayerInteractWithBlockAfterEventSignal {
  subscribe(callback: (arg0: PlayerInteractWithBlockAfterEvent) => void): (arg0: PlayerInteractWithBlockAfterEvent) => void;
  unsubscribe(callback: (arg0: PlayerInteractWithBlockAfterEvent) => void): void;
}
```

`isFirstEvent` is the exact semantic needed to distinguish a single tap from a held repeat:
`true` on the initial interaction-button press, `false` on events triggered while holding.
Use the diamond block's `typeId === "minecraft:diamond_block"` and the item's
`typeId === "minecraft:diamond"`.

#### `system.currentTick`

```ts
class System {
  readonly currentTick: number;  // [earlyExecution]
}
```

Available, but not required by the three shared examples.

### 6. `subscribe_js` injection differs from `execute_js`

**This is the most important implementation detail for the Skill.**

- `execute_js` (`mode="function"`) compiles a runner that injects
  `world`, `system`, `ItemStack`, every other `@minecraft/server` export, **plus `ctx`,
  `player`, `dimension`** (`MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/runtime.ts:160-182`,
  bindings at line 164).
- `subscribe_js` compiles the handler with **only the module exports, `__ev`, and `ctx`**
  (`.../eval/subscriptions.ts:73-84`):

  ```ts
  new Function("__mc", "__ev", "__ctx",
    `"use strict";\nconst {${keys}} = __mc;\nconst ctx = __ctx;\n${code}`)
  ```

  There is **no `player` and no `dimension` binding**. A subscription handler must use
  `__ev.player`, `__ev.source`, `__ev.block`, etc.

Consequences:

- The `subscribe_js` docstring at `services/agent/tools/dynamic_js.py:77-79` says “事件对象是
  `__ev`，其余注入与 `execute_js` 相同” — **inaccurate**. Only the module exports and `ctx` are
  also injected.
- `docs/mcbe-dynamic-js-eval.md` §8.4 uses bare `dimension.spawnEntity(...)` inside a
  subscription — that would be `ReferenceError` under the current implementation. Use
  `__ev.source.dimension.spawnEntity(...)` (or `__ev.player.dimension`).
- `ctx` inside a subscription is built with `grants: []` (`subscriptions.ts:183-191`), so
  `ctx.grant("world_write")` is **false** there and `ctx.cmd` is absent. The §8.4 snippet that
  gates on `ctx.grant("world_write")` would always bail. Direct module calls still work; grants
  are audit labels, not runtime permissions.

### 7. What the docs do not tell you

- There is no per-game-version symbol availability endpoint. `get_symbol` returns the current
  (beta-locked) surface; `resolve_versions` gives package versions only.
- `get_examples` has no example for `Block.setType` or `World.afterEvents.playerSpawn` by symbol;
  use `keyword` (`setType`, `playerSpawn`) or the `get_page` Remarks instead.
- No example for `Dimension.getBlock`; the official `placeItemsInChest.ts` example demonstrates
  `dimension.getBlock(...)` then `block.setType(...)`.

## Related Specs / Files

- `docs/mcbe-dynamic-js-eval.md` §5 (method contracts), §6 (Addon internals), §8.4 (diamond
  example — has the `dimension`/`ctx.grant` mismatch above), §10 (safety).
- `MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/runtime.ts` and `subscriptions.ts` —
  authoritative injection behavior.
- `services/agent/dynamic_js/guards.py` and the shared
  `MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json`.

## Caveats / Not Found

- Everything above was verified against the **docs site** (locked 1.26.50.25 beta), not against
  the device's 1.21.132.1 runtime. The symbols used are old/stable but device availability is
  **not verified here**.
- The addon manifest version mismatch (2.8.0 vs 1.21.132 → 2.5.0) is a potential blocker for the
  real smoke; see section 3.
- The native `mcp__sapi-docs__*` tooling was not in this agent's tool list; calls went through
  `fastmcp.Client` to the exact URL in `~/.mcp.json`. Tool schemas and results are identical.
