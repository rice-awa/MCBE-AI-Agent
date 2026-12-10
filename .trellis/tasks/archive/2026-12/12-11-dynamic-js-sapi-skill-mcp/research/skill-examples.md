# Research: guard-safe `execute_js` / `subscribe_js` examples

- **Query**: 4–6 runnable examples that pass the shared admission guards, grounded in sapi-docs signatures
- **Scope**: internal (guards + Addon runtime) + live sapi-docs verification
- **Date**: 2026-12-11

## Verified signature basis (sapi-docs MCP)

Queried live at `https://sapi.dogelake.cn/mcp` with `get_symbol`, `get_page`, and `get_examples`
(docs locked to `@minecraft/server 2.11.0-beta`; device target `1.21.132.1` resolves to stable
`2.5.0` — see `sapi-docs-contract.md`).

| API used by the examples | Verified signature / shape |
|---|---|
| `player.location` | inherited from `Entity`: `readonly location: Vector3` (`Player` does not redeclare it) |
| `player.dimension` | inherited from `Entity`: `readonly dimension: Dimension` |
| `player.name` | `readonly name: string` |
| `player.sendMessage` | `sendMessage(message: RawMessage \| string \| (RawMessage \| string)[]): void` |
| `dimension.id` | `readonly id: string` (e.g. `"minecraft:overworld"`) |
| `dimension.spawnEntity` | `spawnEntity(identifier: EntityIdentifierType<NoInfer<T>>, location: Vector3, options?: SpawnEntityOptions): Entity` |
| `dimension.getBlock` | `getBlock(location: Vector3): Block \| undefined` |
| `Block.setType` | `setType(blockType: BlockType \| string): void` |
| `Block.typeId` | `readonly typeId: string` |
| `Entity.id` / `Entity.typeId` | `readonly id: string` / `readonly typeId: string` |
| `world.afterEvents.playerSpawn` | `PlayerSpawnAfterEventSignal`; callback arg has `initialSpawn: boolean` and `player: Player` |
| `world.afterEvents.playerInteractWithBlock` | `PlayerInteractWithBlockAfterEventSignal`; callback arg has `player: Player`, `block: Block`, `blockFace: Direction`, `faceLocation: Vector3`, `isFirstEvent: boolean`, `itemStack?: ItemStack`, `beforeItemStack?: ItemStack` |
| signal `subscribe` | `subscribe(callback): callback`; `unsubscribe(callback): void` |

Official `get_examples keyword="playerSpawn"` confirms the access pattern:

```ts
world.afterEvents.playerSpawn.subscribe(event => {
  const targetLocation = event.player.location;
});
```

## Shared constraints these examples obey

From `MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json` and
`services/agent/dynamic_js/guards.py`:

- Banned identifiers anywhere: `eval`, `Function`, `globalThis`, `process`, `require`,
  `runCommand`, `import`, `export`.
- Banned keywords in statement position: `while`, `do`.
- C-style `for` rejected unless the header contains a top-level `of` / `in`; `for (const x of xs)`
  is allowed.
- Loops: `ctx.repeat(n, fn)` (≤ 256) or `for...of`; delay: `ctx.after(ticks, fn)`.
- Code ≤ 16 KiB UTF-8; result ≤ 4 KiB; logs 20 × 200 chars; frames ≤ 8.
- `UNKNOWN` status means “may have executed” — never auto-retry side-effecting code.
- `execute_js` injects `world`, `system`, all `@minecraft/server` exports, plus `player`,
  `dimension`, `ctx`.
- `subscribe_js` injects the module exports, `__ev`, and `ctx` only — **no `player` /
  `dimension`**. Use `__ev.player` in handlers.
- `ctx.repeat` / `ctx.after` exist in both execute and subscribe; `ctx.cmd` exists in execute only
  when grants include `command` (default `allow_commands=true`), never in subscriptions
  (`grants: []`).

## Verification method

Run through the host guard in the `skill-mcp` worktree:

```python
from pathlib import Path
from services.agent.dynamic_js.guards import load_guard_rules, check_code, check_subscription_signal

rules = load_guard_rules(Path(
    "MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json"
))
```

Result: **all examples PASS**; both subscription signals PASS. No guard code was modified.

## Examples

### Example 1 — read the current player's position and dimension

Tool: `execute_js`, mode `function`.

```js
const p = player;
return {
  name: p.name,
  dimension: p.dimension.id,
  x: p.location.x,
  y: p.location.y,
  z: p.location.z,
};
```

Verification: `check_code` → PASS.

Signature basis: `Entity.location: Vector3`, `Entity.dimension: Dimension`,
`Player.name: string`, `Dimension.id: string`.

Notes: `player` is injected by the executor and resolves to the calling player (the host passes
`params.player = deps.player_name`). Return a small JSON-serializable object; the result is
previewed/truncated at 4 KiB.

### Example 2 — spawn an entity next to the player

Tool: `execute_js`, mode `function`.

```js
const p = player;
const here = p.location;
const cow = p.dimension.spawnEntity("minecraft:cow", {
  x: Math.floor(here.x) + 1,
  y: Math.floor(here.y),
  z: Math.floor(here.z),
});
return { id: cow.id, type: cow.typeId };
```

Verification: `check_code` → PASS.

Signature basis: `Dimension.spawnEntity(identifier, location, options?) → Entity`;
`Entity.id: string`, `Entity.typeId: string`.

Notes: use `Math.floor` to avoid fractional player-location jitter. This is a world write; state
the effect to the user before running it.

### Example 3 — place a block next to the player

Tool: `execute_js`, mode `function`.

```js
const p = player;
const target = {
  x: Math.floor(p.location.x) + 1,
  y: Math.floor(p.location.y),
  z: Math.floor(p.location.z),
};
const block = p.dimension.getBlock(target);
if (!block) {
  throw new Error("目标区块尚未加载");
}
const before = block.typeId;
block.setType("minecraft:stone");
return { x: target.x, y: target.y, z: target.z, before, after: "minecraft:stone" };
```

Verification: `check_code` → PASS.

Signature basis: `Dimension.getBlock(location): Block | undefined`;
`Block.setType(blockType: BlockType | string): void`; `Block.typeId: string`.

Notes: a missing/unloaded chunk yields `undefined`, so the guard is required. This is a world
write. `setType` accepts the string block ID directly.

### Example 4 — subscribe `playerSpawn` and welcome a player

Tool: `subscribe_js`, signal `world.afterEvents.playerSpawn`, key e.g. `welcome_on_spawn`.

```js
const p = __ev.player;
if (!__ev.initialSpawn) return;
p.sendMessage("欢迎 " + p.name + " 来到服务器！");
```

Verification: `check_code` → PASS; `check_subscription_signal` → PASS.

Signature basis: `PlayerSpawnAfterEventSignal.subscribe(callback)`; callback arg
`PlayerSpawnAfterEvent { initialSpawn: boolean; player: Player }`.

Notes: subscription handlers get `__ev`, not `player`. `initialSpawn` is `true` only on the first
spawn after joining, so this avoids welcoming on every respawn. Keep the handler O(1); schedule
heavy work with `ctx.after(0, () => { ... })`.

### Example 5 — diamond long-press skeleton

Tool: `subscribe_js`, signal `world.afterEvents.playerInteractWithBlock`, key e.g.
`diamond_block_hold`.

```js
const p = __ev.player;
const stack = __ev.itemStack;
if (!stack || stack.typeId !== "minecraft:diamond") return;
if (__ev.block.typeId !== "minecraft:diamond_block") return;
if (__ev.isFirstEvent) return;
p.sendMessage("你正在长按钻石块");
```

Verification: `check_code` → PASS; `check_subscription_signal` → PASS.

Signature basis: `PlayerInteractWithBlockAfterEvent` exposes `player`, `block`, `itemStack?`,
`isFirstEvent`, etc. (see table above).

Notes:

- `isFirstEvent` is `true` on the initial press and `false` on events while held, so skipping the
  first event is the simplest “long press” skeleton. It will still fire on every held repeat; add
  a cooldown (e.g. stash `system.currentTick` on `ctx`) if the effect should run once per hold.
- `__ev.itemStack` is `undefined` for an empty hand; `__ev.block` is the interacted block.
- This is a **skeleton**: whether a diamond in hand produces repeated `playerInteractWithBlock`
  events while held must be confirmed on the device. The design doc §8.1 explicitly says not to
  assume long-press behavior without a device test.
- Do not use the §8.4 doc snippet verbatim: it references bare `dimension` and
  `ctx.grant("world_write")`, neither of which is available in a subscription handler.

### Example 6 — bounded loop and delayed follow-up

Tool: `execute_js`, mode `function`.

```js
const p = player;
const base = {
  x: Math.floor(p.location.x),
  y: Math.floor(p.location.y),
  z: Math.floor(p.location.z),
};
ctx.repeat(3, (i) => {
  const block = p.dimension.getBlock({ x: base.x + i, y: base.y - 1, z: base.z });
  if (block) block.setType("minecraft:gold_block");
});
ctx.after(20, () => {
  p.sendMessage("已铺好 3 块金块");
});
return { placed: 3 };
```

Verification: `check_code` → PASS.

Notes: `ctx.repeat` clamps the count to 256 and checks cancellation between iterations; it
replaces `for (let i = 0; ...)`. `ctx.after(ticks, fn)` schedules on the tick clock (20 ticks ≈
1 s) and is generation-checked. `for (const x of xs)` is also allowed by the guards when a
collection is more natural than an index loop:

```js
const names = ["minecraft:cow", "minecraft:pig"];
for (const name of names) {
  player.dimension.spawnEntity(name, player.location);
}
return { count: names.length };
```

(also PASS).

## Suggested Skill wording

- Label each example “world write” or “read-only”; the Skill must tell the model to state world
  effects before running them.
- Show `execute_js` examples with bare `player` / `dimension`; show `subscribe_js` examples with
  `__ev.player` / `__ev.block`. This is the main trap.
- Prefer `ctx.repeat` / `for...of`; never show `while`, `do`, or index-style `for`.
- Show `return` values as small JSON-serializable objects.
- Mention `ctx.log(...)` for intermediate diagnostics and the 20 × 200 cap.

## Conflicts with the PRD/design

- PRD R2 / design §5 say the model loads the Skill with `load_skill`. With
  `Skills(..., workspace=LocalWorkspaceBackend(repo))` at operator authority, the actual tool is
  `load_capability` (see `pydantic-ai-skills.md`). The examples themselves are unaffected.
- Design §5 says “在玩家视线方块位置放置方块”; the example above places one block beside the
  player’s feet using `getBlock` + `setType`. A “look block” version needs a raycast
  (`getBlockFromRay`) and is intentionally not included because the requirement only asks for a
  guard-safe block placement.
- `docs/mcbe-dynamic-js-eval.md` §8.4 uses bare `dimension` and `ctx.grant("world_write")` inside
  a subscription; both are wrong for the current runtime (see `sapi-docs-contract.md` §6).

## Caveats / Not Found

- Guard verification is static. None of these snippets were executed on a device in this
  research session; API verification is against the docs site, not the 1.21.132.1 runtime.
- `playerInteractWithBlock` firing repeatedly on held input is **not verified**; the example is
  a skeleton only.
- If the intended diamond scenario is “hold a diamond while interacting with any block”, drop the
  `block.typeId` check.
- `ctx.grant("world_write")` is `false` inside subscriptions (grants `[]`); do not use it as a
  permission gate in `subscribe_js` examples.
