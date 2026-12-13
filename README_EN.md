<p align="center">
  <img src="docs/assets/banner.svg" width="100%" alt="MCBE AI Agent">
</p>

<p align="center"><strong>Your AI assistant for Minecraft Bedrock Edition</strong></p>
<p align="center"><a href="README.md">简体中文</a> · <strong>English</strong></p>

<p align="center">
  <img alt="Minecraft Bedrock" src="https://img.shields.io/badge/Minecraft-Bedrock-338555?style=flat-square">
  <a href="requirements.txt"><img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&amp;logo=python&amp;logoColor=white"></a>
  <img alt="Pydantic AI" src="https://img.shields.io/badge/Pydantic-AI-C02F65?style=flat-square&amp;logo=pydantic&amp;logoColor=white">
  <a href="LICENSE"><img alt="AGPL-3.0-or-later" src="https://img.shields.io/badge/License-AGPL--3.0%2B-436097?style=flat-square"></a>
  <a href="https://github.com/rice-awa/MCBE-AI-Agent/releases"><img alt="Latest release" src="https://img.shields.io/github/v/release/rice-awa/MCBE-AI-Agent?style=flat-square&amp;logo=github&amp;color=ae581d"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#in-game-commands">Commands</a> ·
  <a href="#advanced-gameplay">Advanced gameplay</a> ·
  <a href="https://github.com/rice-awa/MCBE-AI-Agent/releases">Downloads</a>
</p>

Type `@ai` in game chat to ask a question. MCBE AI Agent can check your inventory, identify the block under your crosshair, and look things up on the Minecraft Wiki. Try asking:

> @ai Check my inventory. What am I missing to craft an enchanting table?

> @ai Can I mine the ore I'm looking at with a stone pickaxe?

When you play with friends, everyone has their own conversations and model preferences. Want to add your own rules? [Design a minigame in chat](#advanced-gameplay).

## Demo video

<p align="center">
  <a href="docs/assets/promo.mp4"><img src="docs/assets/promo-cover.jpg" width="100%" alt="MCBE AI Agent 45-second demo: inventory checks, block lookup, and a two-player Pong minigame built from one sentence"></a>
</p>

In 45 seconds: ask `@ai` about your inventory, identify the block under your crosshair, then build a two-player Pong minigame in front of you from one sentence. Click the cover to play. The footage is a gameplay simulation, not an in-game recording.

## Quick start

You'll need **Minecraft Bedrock Edition**, **Python 3.11+**, and a model API key. The Addon runs in Minecraft and the Python service runs on your computer. This walkthrough uses DeepSeek and runs both on one machine.

### 1. Get a matching service and Addon

- **Stable release:** Download both the `-src.zip` and `.mcaddon` from [the same release](https://github.com/rice-awa/MCBE-AI-Agent/releases). Extract the source and follow its README for version-specific features and commands.
- **Development features shown here:** Extract the [dev source](https://github.com/rice-awa/MCBE-AI-Agent/archive/refs/heads/dev.zip) and [build its Addon](docs/build-addon.md). Don't pair it with an older release.

Open the `.mcaddon` file to import it. Enable both the **behavior and resource packs** and turn on **Beta APIs** in your world.
Enable WebSockets in game settings and turn off the encryption requirement. Use a trusted network because the default connection is unencrypted.

### 2. Set up Python

Open a terminal in the directory containing `cli.py` and choose your platform:

**Windows PowerShell**

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

**Linux / macOS**

```bash
python3 -m venv .venv
source .venv/bin/activate
```

With the environment active, install dependencies and initialize the configuration and data directory:

```bash
python -m pip install -r requirements.txt
python cli.py init
python -c "from pathlib import Path; Path('data').mkdir(exist_ok=True)"
```

### 3. Connect a model and start the service

Keep the generated `SECRET_KEY` in `.env`. Replace these two values:

```dotenv
WEBSOCKET_PASSWORD=your-own-login-password
DEEPSEEK_API_KEY=your-api-key
```

Leave unused keys blank. If you're using a provider other than DeepSeek, [switch models](#switch-models) first. Then start the service:

```bash
python cli.py serve
```

### 4. Ask your first question

Leave the terminal running. Join your world and send these lines one at a time. Wait for the connection message before logging in. Copy `#登录` exactly and use your password from step 3.

```text
/wsserver 127.0.0.1:8080
#登录 your-own-login-password
@ai Which dimension am I in?
```

On a second device, replace `127.0.0.1` with the computer's LAN IP. If the service connects but doesn't reply, run `python cli.py test-provider main` to send a real test request.

Once you get a reply, try asking two related questions in chat or the in-game panel:

> @ai I'm building a bridge nine blocks long and one block wide. Do I have three blocks each of red, yellow, and blue wool?

> @ai How do I dye wool to get the colors I'm missing?

## In-game commands

| Action | Type in chat |
| --- | --- |
| Ask a question | `AI Hello` or `@ai Hello` |
| Cancel the current request | `#stop` |
| Start a conversation | `AI conv new` |
| Return to a conversation | `AI conv list`, then `AI conv resume 2` for conversation 2 |
| Show help | `帮助` |

Each player logs in separately. Reconnecting starts a new conversation without deleting previous ones.

## Switch models

Set the corresponding key in `.env`, change `providers.default` in `config.json` to the instance name, and restart. In chat, use `切换模型 list` to list instances or `切换模型 anthropic` to switch just your own model.

| Service | Instance | Key in `.env` |
| --- | --- | --- |
| DeepSeek | `main` | `DEEPSEEK_API_KEY` |
| OpenAI Responses | `openai-responses` | `OPENAI_API_KEY` |
| Anthropic | `anthropic` | `ANTHROPIC_API_KEY` |
| Google Gemini | `gemini` | `GOOGLE_API_KEY` |

## Advanced gameplay

You asked the assistant to check your building supplies. What if the game could **check each block as you place it and keep score**? With Dynamic JS, you describe the rules in chat. The assistant writes JavaScript and the Addon runs it in your world. You can tweak the rules without rebuilding the Addon.

**Dynamic JS is off by default and requires admin access.** Scripts can change your world. [Enable Dynamic JS in a copy of your world](docs/dynamic-js.en.md), then gather red, yellow, and blue wool for a rainbow bridge challenge.

### 1. Show the color of each block

> @ai Create a personal rule called rainbow. Whenever I place wool, show its color on my screen. Ignore other blocks.

Place red wool, then stone. You should see “Red” only once. Now you know the game can recognize a move.

### 2. Turn the color indicator into a scoring challenge

> @ai Update rainbow. Start with red and repeat red, yellow, blue. Show my progress and the next color after each correct block. On a mistake, reset the score but leave the blocks in place. Show a win message after nine correct blocks in a row.

Place red wool and look for “1/9, next: yellow.” Try blue on purpose to check that the score resets. Then repeat red, yellow, blue three times and watch for the win message on the ninth block.

When you're done, send `@ai Unsubscribe me from rainbow`. To let friends play or bring the rule back when you reopen the world, [save it as a world deployment](docs/dynamic-js.en.md#choose-a-lifetime).

## Long-running tasks and recovery

After a script times out, tell the assistant what to do next in the same conversation. For example: “Use fill instead to lay stone between these two corners.” You can change the area or ask for a progress report without saying “continue” first.

### Budgets

| Setting | New default | Notes |
| --- | --- | --- |
| Whole-run limit | 3600 s | Set to `null` to disable it; other limits still apply |
| Model requests / tool calls | 300 / 1000 | Counted separately; at 80% of either, the model is told to verify and wrap up |
| Single-request timeout | 300 s | A provider-level `timeout` wins; otherwise `agent.request_timeout` |
| Idle timeout | 300 s | Refreshed by stream deltas and tool progress, not by connection heartbeats |

`python cli.py info` prints the budgets that are actually in effect (whole run, idle, requests, tool calls, retries, plus compile timeout and lock lease) and each provider's single-request timeout.

Upgrades do not overwrite your config: explicit values in `config.json` keep working, so a config that still says `"run_timeout": 180.0` stays at 180 seconds. To use the new defaults, delete `run_timeout` / `request_limit` / `tool_calls_limit` from `config.json` and restart. For a provider with no `timeout`, the single-request timeout moves from the old 60-second default to `agent.request_timeout`.

### Picking up after an interruption

After reconnecting or restarting the service, use `AI 对话 list` to find your conversation and `AI 对话 resume <number>` to reopen it. Conversation history contains only successful turns. The assistant can use `todo` to look up plans, follow-up instructions, and tool receipts as needed. Progress defaults to `data/conversations_v2/progress.sqlite3` and is scoped to the world, player, and conversation. A change in admin privileges blocks access to the old progress record.

A timeout means the result is unknown. The operation may already have taken effect. The host never resends it automatically. The assistant chooses the next step based on your latest instructions and the available evidence. Repeating an operation can duplicate its effects. A failure to save progress is reported separately and does not change the tool result.

### Workspaces and scheduling

With `agent.workspace.enabled` on, the first admin chat in a world creates a project under `<root_dir>/<world_id>/`. Admins in that world share the source and write lock across connections. Exports are kept separately under `<output_dir>/<server_id>/<world_id>/`. If the Addon cannot provide a world UUID, chat remains available without workspace tools.

**Upgrading:** Change `root_dir` from `data/workspaces/default` to `data/workspaces`. Ask the Agent to call `workspace_status` in the target world to find its `world_id`. Stop the service and copy the old sources and project configuration into that UUID directory, skipping `build/` and existing files. There is no automatic migration. Keeping the old setting creates UUID directories inside `default/`. Copied saves with identical UUIDs still share a project.

Startup prepares esbuild once: `agent.workspace.export.esbuild_path` first (by default a lookup on `PATH`), then the cache at `~/.cache/mcbe-ai-agent/esbuild/0.27.7/`, then an npm install of the pinned 0.27.7 with a version check. Installation happens in a cache outside the workspace, and install scripts inside the workspace are never run.

Offline with no cache, startup still succeeds: `workspace_status` reports `compiler_available: false` with the reason, so the model sees it before writing code. Chat, source editing, and `dev` exports keep working; `run_workspace` and `runtime` exports return `ESBUILD_MISSING`. Restore the network, or point `agent.workspace.export.esbuild_path` at an existing esbuild, then restart.

Dynamic JS can also let the game framework handle timing while the model writes only the per-step logic: `ctx.every(key, ticks, step)` repeats on ticks, `ctx.after(ticks, step)` delays once, `ctx.batch(key, items, step)` works through items in batches, and `ctx.stop(key)` stops a schedule from inside the script. Passing a stable `deployment_id` (such as `pong-main`) to `execute_js` registers a **deployment** that keeps running after the request ends; registering the same ID again for the same player replaces the old version as a whole. Without an ID the job is **temporary** and is cleaned up when the turn ends. In the `schedules` returned by `list_js_subscriptions`, `scheduled` only means queued; `last_success_tick`, `completed`, `total`, and `error` are the actual evidence.

## More resources

[Dynamic JS guide](docs/dynamic-js.en.md) · [Build the Addon](docs/build-addon.md)

In Chinese: [Commands](docs/commands.md) · [Configuration](docs/configuration.md) · [Troubleshooting](docs/troubleshooting.md) · [Android / Termux](docs/termux.md) · [Local audit](docs/audit-platform.md) · [Migration](docs/dev/migration-from-pre-refactor.md)

[Report an issue](https://github.com/rice-awa/MCBE-AI-Agent/issues) or see the [developer guide](docs/dev/development.md) and [contribution guidelines](AGENTS.md). Target `dev` for pull requests.

## Acknowledgements

The design and parts of this project draw on the open-source projects below. Their exact use and full license texts are recorded in [NOTICE](NOTICE).

| Project | Used for | License |
| --- | --- | --- |
| [JaylyDev/interpreter](https://github.com/JaylyDev/interpreter) | Addon dynamic JS executor: `eval` capability, stack mapping, tick scheduling | [GPL-3.0](https://github.com/JaylyDev/interpreter/blob/main/LICENSE) |
| `timers.ts` from [JaylyDev/GametestDB](https://github.com/JaylyDev/GametestDB) | Tick timer mapping | [MIT](https://github.com/JaylyDev/GametestDB/blob/main/LICENSE) |
| [deepseek-ai/deepseek-harness](https://github.com/deepseek-ai/deepseek-harness) | Audit frontend trajectory view (compact ledger, timeline strip, inspector), following `packages/client/ui-trajectory` | [MIT](https://github.com/deepseek-ai/deepseek-harness/blob/master/LICENSE) |

GPL-3.0 and AGPL-3.0-or-later may be combined under GPLv3 section 13; new code in this repository stays AGPL-3.0-or-later.

Based on [MCBE WebSocket GPT](https://github.com/rice-awa/MCBE_WebSocket_gpt). [AGPL-3.0-or-later](LICENSE) since v2.7.0. Earlier versions remain under MIT.
