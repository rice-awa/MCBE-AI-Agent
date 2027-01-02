# Dynamic JS: prototype a game mechanic in chat

[简体中文](dynamic-js.md) · [English](dynamic-js.en.md) · [Home](../README_EN.md)

For a one-off fireworks show, just tell the assistant where to launch it. For a sword that fires a shockwave with every swing, enable the workspace first. Later, when you say “Cut the range in half,” the assistant can edit the original source.

## Enable features in config.json

**Dynamic JS execution, workspace access, and workspace export are all off by default and restricted to admins.** In the service's `config.json`, manually set the flags you need to `true`, save the file, and restart the service. The first flag is enough to try table tennis. Enable the second to keep the source, or all three to play and share the Addon.

| Goal | Flag to enable | Requirements |
| --- | --- | --- |
| Run a script, subscribe to events, or save a world rule | `agent.dynamic_js.enabled` | Optional: Node.js and npm to install the type checker |
| Read and edit project files in the workspace | `agent.workspace.enabled` | Running workspace code in-game (`run_workspace`) also requires Dynamic JS |
| Export the workspace as an Addon or a source project | `agent.workspace.export.enabled` | Workspace access must also be enabled or the service won't start |

When script tools need static checks, `python cli.py serve` verifies the local checker and installs missing or damaged dependencies from the lockfile, preferring the npm cache. `python cli.py info` reports readiness without installing. If the checker is unavailable, busy, or times out, scripts can still run with `typecheck_status=unavailable`. Reported type errors still block execution. Workspace scripts require esbuild. For offline deployments, copy `services/agent/preflight/node_modules` from a prepared machine on the same platform or run `python services/agent/preflight/prepare.py --offline` with a populated npm cache.

Scripts run with the permissions of the behavior pack, without a separate sandbox. Back up your world, follow the [quick start](../README_EN.md#quick-start) with a matching service and Addon, and turn on Beta APIs. The [behavior pack manifest](../MCBE-AI-Agent-addon/behavior_packs/MCBE-AI-Agent/manifest.json) declares `script_eval`.

### Local development: try all three features

Use development mode only in an isolated local test world. `--dev` skips login and gives **every player** admin access, but it doesn't enable features automatically. First update these three flags in the existing `agent` section of `config.json`. Keep your other settings.

```json
{
  "agent": {
    "dynamic_js": { "enabled": true },
    "workspace": {
      "enabled": true,
      "export": { "enabled": true }
    }
  }
}
```

Save the file, start the service with `python cli.py serve --dev`, and connect your world. You can test immediately without setting up an admin list.

### Standard mode: enable only Dynamic JS

For the table tennis game, add your player name (Alex in this example) to the existing `auth.admins` list. Grant access only to trusted admins. Update the fields below and keep your other settings. This example disables the `ctx.cmd` helper; scripts can still change the world through game APIs.

```json
{
  "auth": { "admins": ["Alex"] },
  "agent": {
    "dynamic_js": { "enabled": true, "allow_commands": false },
    "workspace": {
      "enabled": false,
      "export": { "enabled": false }
    }
  }
}
```

Save the file, start the service with `python cli.py serve`, connect your world, and log in.

## Test Dynamic JS

Try a read-only check: `@ai Run Dynamic JS once to read my coordinates and dimension. Don't change anything.` Compare the result with your in-game position.

## Troubleshooting table tennis

After building the [table tennis game](../README_EN.md#advanced-gameplay), stay in the same chat.

- **Only the table appeared:** `@ai Let us move left and right to hit the ball.` Take turns moving and check that each paddle follows its player.
- **The ball froze:** `@ai Why did the ball stop?` Have the assistant check the existing game before starting another one so you don’t end up with two balls.
- **End early:** `@ai Stop the table tennis game.` Check that serves and scoring stop. `#stop` only cancels the current request.

Stopping the game leaves the table in place. To restore the original terrain, go back to your pre-game world copy.

## Keep several features in one Addon

With Dynamic JS and the workspace enabled, try `@ai Keep table tennis and add a pixel art board.` Then ask `@ai Just slow down the ball.`

The assistant keeps reusable features in one project. Its main entry point (by default `src/main.ts`) loads both features. Only the table tennis code needs editing, but **running the project again initializes both features** and may reset a match in progress. Say “Save the change without running it” to finish the match first.

To try a single game without restarting the others, use `run_workspace(entry="players/Alex/pong.ts", lifecycle="schedule", deployment_id="pong")`. This leaves the main entry untouched. Stop the separate schedule before activating the same game in the combined project.

## Choose a lifetime

| Goal | Tools | Lifetime |
| --- | --- | --- |
| Run for one turn | `execute_js` without `deployment_id` | Temporary tasks and listeners can run until the end of the turn, when they are cleaned up. World changes aren't rolled back. |
| Reusable game | `run_workspace(entry="players/Alex/pong.ts", lifecycle="persistent", deployment_id="alex-pong")` | Saves the compiled code and restores listeners and timers on world load. Omit `entry` for the whole project. |
| Temporary trial | `run_workspace(entry="players/Alex/pong.ts", lifecycle="schedule", deployment_id="alex-pong")` | Continues after a reply, `#stop` or host disconnect. Ends on world reload. |
| Temporary listener | `subscribe_js`, `unsubscribe_js` | Only for events that can be triggered and checked during this turn. |
| Maintain an inline world event | `put_js_deployment` | Update the original ID. Disabling retains the record. Deleting removes it. |

Keep the entry, scope and ID when updating a game. Calling `run_workspace` without `lifecycle` still selects a personal schedule with an ID or a single turn without one.

`list_js_runtime()` checks both scopes. Use `target="world"` or `target="schedule"` to check just one. If only one query is enabled, use its original name, `list_js_deployments` or `list_js_subscriptions`. Check `schedules` for task progress or `instances` for listeners in `waiting_event`, then trigger the event to verify the effect.

After updating the host and Addon, newly published projects report the entry and compiled version. Use `workspace_status(entry="players/Alex/pong.ts")` to compare the current draft with deployments for that entry. `source_changed` is `true` for a different compiled artifact, `false` for a match and `null` when unknown. A comment edit may leave the artifact unchanged.

Events and persistent projects share a world budget. Check `list_js_runtime(target="world")` for `deployment_storage_bytes`, `storage_limit_bytes` and `storage_remaining_bytes`. Per-record `storage_bytes` measures one record. Top-level `storage_bytes` covers all dynamic properties; it cannot tell you how much deployment space is left.

`STORAGE_BUDGET_EXCEEDED` means the world budget is insufficient. `storage_required_bytes` covers the entire proposed snapshot, including space reserved for disabling active records on publication. `storage_shortfall_bytes` is the deficit. Saving source files does not start the game: `not_started` means the entry never ran. A failed save after entry execution may still have changed the world. Check before retrying. `SIZE_EXCEEDED` is a separate, per-script limit.

The deployment list distinguishes `kind: "event"` from `kind: "workspace"` and reports version, runtime instance, listener count, active tasks, and last success tick. Deployment counters reset when the listener is replaced or restored. Missing counts are unknown, not zero. A callback that filters out another player can still count as a success.
Reopen the world, check the status, and test again. Saving a rule doesn't automatically persist scores. Workspace projects use the scheduler from `@minecraft/agent`, which does not expose `ctx.cmd`. Script errors are not repaired automatically.

A personal schedule and a world deployment can both be called `ball`. To stop just your schedule, say “Stop my `ball` schedule.” The assistant must specify `target="schedule"` for your schedule or `target="world"` for a world rule or persistent workspace project when disabling or deleting it.

World deployment IDs use 1–128 ASCII letters, digits, underscores, or hyphens, for example `fireworks-1`. Personal schedule IDs can include Chinese characters. Leading and trailing whitespace is trimmed, but spaces inside the ID are significant.

Disable or delete active deployments and verify the result before switching off Dynamic JS on the service. The service setting doesn't erase code saved in the world or undo previous changes.

## Share the whole Addon

Enable workspace access and export, then say `@ai Export the whole Addon.` Open the single `.mcaddon` at `mcaddon_path` to import both the behavior and resource packs. For an editable TypeScript project, ask for a source export (`dev`) instead.

`export_workspace` builds from the current main entry point by default. Pass `entry="players/Alex/pong.ts"` to export just that game and its dependencies. Neither mode runs the game. It includes changes made since the last run. Drafts outside the import graph and scripts running only as inline deployments do not become playable features in the export.

## Technical notes

[Agent](../services/agent/tools/dynamic_js.py) → [Gateway](../services/gateway/dynamic_code.py) → [Addon](../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/)

- **Upgrade the host and Addon together** to use bounded loops such as `for(let i=0;i<8;i++){...}`. Use decimal safe integer literals, `<` or `<=` with `++` or `+= 1`, and `>` or `>=` with `--` or `-= 1`. The final update must stay safe. Enclose each body in braces. Do not change any loop counter in the body. Counted loops inside `for...of`, arbitrary callbacks or nested schedules are rejected. In inline JS only, top-level `ctx.every("key", 2, () => { ... })` and `ctx.after(2, () => { ... })` calls with literal positive tick counts get a separate budget per invocation. The entry point and each such callback allow 256 counted body entries each. Workspace bundles wrap registrations in an IIFE, so use `for...of` to traverse collections in their callbacks. Sequential loops add up; nested loops count every level: 16 × 13 costs 224, while 16 × 16 costs 272 and is rejected before execution. Use `ctx.batch` for larger jobs.
- The host checks the feature flag, admin rights, and code rules before forwarding the request over MCBEWS/2. A one-off script can access the player and dimension. Event handlers receive `__ev` and support `world.beforeEvents.*`, `world.afterEvents.*`, and `system.afterEvents.*` (`system.beforeEvents.*` is rejected). A `beforeEvents` callback can cancel the event synchronously with `__ev.cancel = true`; world writes must be deferred through `system.run` to the writable phase. Personal rules filter by triggering player. World rules must define their own scope.
- By default, the Addon gives the script entry point 3 seconds to finish. The gateway waits up to 15 seconds for the bridge response. A timeout cannot reliably interrupt blocking synchronous code.
- The defaults are 32 KiB per script (UTF-8 bytes of compiled JavaScript for workspaces) and 32 subscriptions. Existing settings still apply. Update the Addon before raising `agent.dynamic_js.max_code_bytes` above 16 KiB; the maximum is 48 KiB (49152 bytes). At capacity, a new key is rejected; you can still replace an existing key. Event handlers do not receive `@minecraft/server-ui`. In `world.beforeEvents.itemUse`, read the player from `__ev.source`.
- **Back up the world before upgrading. Test sharded storage on a copy only; it has not been verified in-game.** The single-property budget is 24 KiB. The sharded build allows 256 KiB (262,144 bytes) of UTF-8 JSON in parts of at most 24 KiB each. Check the reported limit. Replacing an ID counts only the new version. Disabling keeps the record; if saving the disabled state fails for lack of space, the original task keeps running. Deletion requires separate permission.
- Reading legacy data does not migrate it. The first successful write switches to a sharded index. The two snapshots can briefly occupy about 512 KiB plus keys and metadata. Corrupt or unknown formats are not overwritten. On `STORAGE_STATE_UNKNOWN`, stop writing and reload to verify the world. Older Addons cannot read the index. To roll back, stop writes, save a separate copy of the current world, then restore the pre-migration backup with the matching version. Later progress is not merged automatically.
- `run_workspace` receipts separate `persistent` (save confirmed this time), `restore_on_reload`, version, runtime instance, listener count, active tasks, and last success tick. Unknown results report `"unknown"`; check `list_js_runtime(target="world")` for the original ID and version instead of replaying blindly. Faults from restored instances keep the original publication ledger, version, and execution correlation for diagnosis.
- `python cli.py info` lists tools enabled by configuration. The assistant only sees Dynamic JS tools for admins. When enabled in configuration, `read_skill` is available to all players. General and custom model-invocable Skills under `skills/` are readable by ordinary players; the Dynamic JS, workspace, and export guides remain restricted to admins with the corresponding tools. The catalog lists only guides readable in the current turn. If tools are missing, verify the feature flags, versions, Beta APIs, and admin player name. A custom tool allowlist must include the tools you need, but it can't override a disabled feature.
- A timeout may follow a successful write. Inspect the world and `data/dynamic_js_audit.jsonl` before retrying.
- **Script errors find you.** Failures that arrive before the last model request are injected into that turn. If an active instance reports a failure after the last request was sent or the turn ended, the host makes one bounded diagnosis request for the publisher instead of waiting for a new message. The diagnosis explains where it failed and which task stopped, uses no tools, and never writes the conversation history. Turn it off with `agent.dynamic_js.fault_feedback.enabled`. Failures are delivered only to the publisher in the original conversation.
- **After unsubscribing**, a failure to detach the listener is reported only in the publisher's original conversation. If the notification is lost, the host checks the original instance up to twice when the conversation resumes or a new turn starts. The error includes the retry count and does not trigger a diagnosis of the replacement.
- [Example configuration](../config.example.json) · [Script guidelines (Chinese)](../skills/dynamic-js/SKILL.md)
