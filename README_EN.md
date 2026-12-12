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

Multi-step builds are no longer cut off by the old 180-second turn limit. There are no new commands: after an interruption, return to the same conversation and say “continue”.

### Budgets

| Setting | New default | Notes |
| --- | --- | --- |
| Whole-run limit | 3600 s | Set to `null` to disable it; other limits still apply |
| Model requests / tool calls | 300 / 1000 | Counted separately; at 80% of either, the model is told to verify and wrap up |
| Single-request timeout | 300 s | A provider-level `timeout` wins; otherwise `agent.request_timeout` |
| Idle timeout | 300 s | Refreshed by stream deltas and tool progress, not by connection heartbeats |

`python cli.py info` prints the budgets that are actually in effect (whole run, idle, requests, tool calls, retries, plus compile timeout and lock lease) and each provider's single-request timeout.

Upgrades do not overwrite your config: explicit values in `config.json` keep working, so a config that still says `"run_timeout": 180.0` stays at 180 seconds. To use the new defaults, delete `run_timeout` / `request_limit` / `tool_calls_limit` from `config.json` and restart. For a provider with no `timeout`, the single-request timeout moves from the old 60-second default to `agent.request_timeout`.

### Say “continue” to resume

A multi-step task keeps its goal, steps, and the intent and receipt of every write, by default in `data/conversations_v2/progress.sqlite3`.

- After `#stop`, a disconnect, or a service restart, say “continue” in the same conversation. The assistant reads the plan back, checks file versions, the built area, and the latest successful tick of the same deployment, then fills only the gaps. A court it already confirmed is not rebuilt; a write with an unknown result is verified read-only first.
- Asking “how far did you get?” answers with progress only and does not resume building. Small talk does not resume anything either.
- Progress is scoped by world, player, and conversation. Switching conversations or worlds, or a permission change, means an old task will not resume automatically. Conversation history still records successful turns only.

### Workspaces and scheduling

With `agent.workspace.enabled` on, startup creates the entry directory (keeping existing files) and prepares esbuild: `agent.workspace.export.esbuild_path` first (by default a lookup on `PATH`), then the cache at `~/.cache/mcbe-ai-agent/esbuild/0.27.7/`, then an npm install of the pinned 0.27.7 with a version check. Installation happens in a cache outside the workspace, and install scripts inside the workspace are never run.

Offline with no cache, startup still succeeds: `workspace_status` reports `compiler_available: false` with the reason, so the model sees it before writing code. Chat, source editing, and `dev` exports keep working; `run_workspace` and `runtime` exports return `ESBUILD_MISSING`. Restore the network, or point `agent.workspace.export.esbuild_path` at an existing esbuild, then restart.

Dynamic JS can also let the game framework handle timing while the model writes only the per-step logic: `ctx.every(key, ticks, step)` repeats on ticks, `ctx.after(ticks, step)` delays once, `ctx.batch(key, items, step)` works through items in batches, and `ctx.stop(key)` stops a schedule from inside the script. Passing a stable `deployment_id` (such as `pong-main`) to `execute_js` registers a **deployment** that keeps running after the request ends; registering the same ID again for the same player replaces the old version as a whole. Without an ID the job is **temporary** and is cleaned up when the turn ends. In the `schedules` returned by `list_js_subscriptions`, `scheduled` only means queued; `last_success_tick`, `completed`, `total`, and `error` are the actual evidence.

## More resources

[Dynamic JS guide](docs/dynamic-js.en.md) · [Build the Addon](docs/build-addon.md)

In Chinese: [Commands](docs/commands.md) · [Configuration](docs/configuration.md) · [Troubleshooting](docs/troubleshooting.md) · [Android / Termux](docs/termux.md) · [Local audit](docs/audit-platform.md) · [Migration](docs/dev/migration-from-pre-refactor.md)

[Report an issue](https://github.com/rice-awa/MCBE-AI-Agent/issues) or see the [developer guide](docs/dev/development.md) and [contribution guidelines](AGENTS.md). Target `dev` for pull requests.

Based on [MCBE WebSocket GPT](https://github.com/rice-awa/MCBE_WebSocket_gpt). [AGPL-3.0-or-later](LICENSE) since v2.7.0. Earlier versions remain under MIT.
