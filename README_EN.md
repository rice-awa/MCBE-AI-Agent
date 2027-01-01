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

https://github.com/user-attachments/assets/27fc35cf-586c-4c63-9499-4fbe68d7421e

In 45 seconds: ask `@ai` about your inventory, identify the block under your crosshair, then build a two-player Pong minigame in front of you from one sentence. The footage is a gameplay simulation, not an in-game recording.

## Quick start

You'll need **Minecraft Bedrock Edition**, **Python 3.11+**, and a model API key. The Addon runs in Minecraft and the Python service runs on your computer. This walkthrough uses DeepSeek and runs both on one machine.

> **Upgrading?** [Migrate your command settings](#upgrading-from-custom-commands) before starting the service. Both `AI conv list` and `AI 对话 list` now send the words after `AI` to the model. Use `#list` instead.

### 1. Get a matching service and Addon

- **Stable release:** Download both the `-src.zip` and `.mcaddon` from [the same release](https://github.com/rice-awa/MCBE-AI-Agent/releases). Extract the source and follow its README for version-specific features and commands.
- **Development features shown here:** Extract the [dev source](https://github.com/rice-awa/MCBE-AI-Agent/archive/refs/heads/dev.zip) and [build its Addon](docs/build-addon.md). Don't pair it with an older release.

Open the `.mcaddon` file to import it. Enable both the **behavior and resource packs** and turn on **Beta APIs** in your world.
The quick start uses plain WS on a trusted network. Enable WebSockets in game settings and turn off
the encryption requirement for this setup. To use TLS instead, see [Enable WSS](docs/configuration.md#启用游戏连接-wss).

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

Leave the terminal running. Join your world and send these lines one at a time. Wait for the connection message before logging in. Use your password from step 3.

```text
/wsserver 127.0.0.1:8080
#login your-own-login-password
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
| Cancel your running and queued requests | `#stop` |
| Start a conversation without deleting history | `#new` or `#session new` |
| List your conversations | `#list` or `#session list` |
| Resume conversation 2 | `#resume 2` or `#session resume 2` |
| List model instances | `#models` or `#model list` |
| Switch your model | `#use main` or `#model use main` |
| Show help | `#help` or `#help session` |

Each player signs in separately with `#login <password>`. After you reconnect, your first message restores a valid login. Asking a question starts a new conversation unless you resume one first.

Starting or resuming a conversation cancels your running and queued requests. Saved history stays available. If `#list` shows `#2`, type `#resume 2` without the extra `#`.

Use uppercase `AI` followed by a space, or mention `@ai` anywhere (any case, including `＠AI`). A mention takes precedence over commands: `@ai #new` sends `#new` to the model. A password containing `@ai` stays part of the login. Invalid arguments such as `#new hello` show usage instead of starting a chat.

Players now start with read-only world access, including after an upgrade. Switching models and running game commands require permission. An admin listed in `auth.admins` can grant both with `#perms user Steve role builder`. To block commands in just this world, use `#perms world user Steve set mcai.command false`. Check the result with `#perms check Steve mcai.command`. Only listed admins can manage permissions, even in development mode.

Broadcast management requires `mcai.broadcast`. Use `#broadcast on` to share questions from chat and the panel with the current world. AI replies stream once to everyone, including the asker. Tool notices, thinking and errors stay private.

`#broadcast off` keeps broadcasts for listed players. Use `#broadcast player "Alex Wu" on` or `off` to edit the list, `#broadcast status` to check it, and `#broadcast reset` to disable all broadcasts in this world. Each world starts with broadcasts off and saves its own settings. Previous global settings are not inherited.

### Upgrading from custom commands

1. Back up `config.json` and the file at `storage.broadcast_file` if present. Check whether any commands you previously removed will become available again. Update welcome text and automation before upgrading. Custom aliases, `Assistant`, `#登录` and the text command `clear` no longer work. Use `#login` to sign in and `#new` for a fresh conversation.
2. Remove `minecraft.command_tree`, `minecraft.chat_mentions` and any older `minecraft.commands`. The service rejects these fields at startup. Keep `auth.admins`, `agent.command_denylist`, tool settings, secrets and storage paths unchanged.
3. Upgrade the Host and Addon together. Run `python cli.py info`, then restart and check `#help` as a player and as an admin. To roll back, restore the previous Host, Addon, config and scripts together and restart. Restore the previous broadcast file when rolling back to global settings. Keep conversation history and login tokens in place.

## Switch models

Set the corresponding key in `.env`, change `providers.default` in `config.json` to the instance name, and restart. In chat, `#use anthropic` changes only your model. Requests already accepted stay with the previous instance.

| Service | Instance | Key in `.env` |
| --- | --- | --- |
| DeepSeek | `main` | `DEEPSEEK_API_KEY` |
| OpenAI Responses | `openai-responses` | `OPENAI_API_KEY` |
| Anthropic | `anthropic` | `ANTHROPIC_API_KEY` |
| Google Gemini | `gemini` | `GOOGLE_API_KEY` |

## Advanced gameplay

### Play table tennis with a friend

Find an open spot with a friend and have the admin type:

> @ai Build us a two-player table tennis game here using blocks.

Once the table, net, and paddles are in place, follow the assistant’s instructions and try a rally. Missing every shot? Just say:

> @ai Slow the ball down and make the paddles two blocks wider.

Ready to keep score? Try `@ai First to 5 wins.`

Before playing, have an admin [enable Dynamic JS in a copy of the world](docs/dynamic-js.en.md). Building changes blocks, and stopping the game won’t remove the table. [Stopping and troubleshooting](docs/dynamic-js.en.md#troubleshooting-table-tennis)

## Long-running tasks and recovery

The host sets no total time limit on a turn or a streaming response. Model providers may have their own limits. If a tool times out, the model receives the error in the same turn and can check the world, adjust its approach, or explain what happened. Use `#stop` to interrupt a turn.

### Budgets

| Setting | Default | Notes |
| --- | --- | --- |
| Model requests / tool calls | 300 / 1000 | Counted separately; at 80% of either, the model is told to verify and wrap up |
| First output and network waits | 300 s | A provider-level `timeout` wins; otherwise `agent.request_timeout` |
| Idle model stream | 300 s | `agent.idle_timeout` limits gaps after streaming starts. Tool execution does not count, and heartbeats do not reset it. |
| Individual tool execution | 120 s | The model can override `agent.tool_timeout` for one call with `timeout_seconds`. Shorter limits on commands and scripts still apply. |

Restart the host after upgrading. You can remove `agent.run_timeout`: even an explicit value of `180` no longer cuts a turn short. Existing request and tool call limits still apply. Run `python cli.py info` to check the effective budgets and per-provider timeouts.

### Picking up after an interruption

In the same conversation, say “continue” or give new directions, such as “Use fill to lay stone between the two corners instead.” The assistant can see the interrupted request, delivered follow-ups, and tool results. Your latest instructions take priority.

After reconnecting or restarting the service, use `#list` to find your conversation and `#resume <number>` to reopen it. `#list` counts interrupted turns that started running. A missing tool result means the outcome is unknown. The assistant can use `todo` to look up plans, follow-up instructions, and tool receipts as needed. Progress defaults to `data/conversations_v2/progress.sqlite3` and is scoped to the world, player, and conversation. Start a new conversation if the saved permissions are missing or no longer match.

A write may already have taken effect if the receipt times out. The host never resends it automatically. Check the world before retrying to avoid duplicate changes. A failure to save progress is reported separately and does not change the tool result.

### Workspaces and scheduling

To tune the ball speed later or add another game, enable the workspace first. Try “Test Snake without restarting table tennis.” You can add Snake to the shared entry point (by default `src/main.ts`) later. One-off actions can still run directly. [Export one `.mcaddon` with all connected features](docs/dynamic-js.en.md#share-the-whole-addon) when you’re ready to share.

With `agent.workspace.enabled` on, the first chat with workspace access in a world creates a project under `<root_dir>/<world_id>/`. Authorized players in the same world can edit different files concurrently. A conflicting edit requires rereading and merging the changes. Exports are kept separately under `<output_dir>/<server_id>/<world_id>/`. If the Addon cannot provide a world UUID, chat remains available without workspace tools.

Startup prepares esbuild once: `agent.workspace.export.esbuild_path` first (by default a lookup on `PATH`), then the cache at `~/.cache/mcbe-ai-agent/esbuild/0.27.7/`, then an npm install of the pinned 0.27.7 with a version check. Installation happens in a cache outside the workspace, and install scripts inside the workspace are never run.

Offline with no cache, startup still succeeds: `workspace_status` reports `compiler_available: false` with the reason, so the model sees it before writing code. Chat, source editing, and `dev` exports keep working; `run_workspace` and `runtime` exports return `ESBUILD_MISSING`. Restore the network, or point `agent.workspace.export.esbuild_path` at an existing esbuild, then restart.

With the workspace and Dynamic JS enabled, ask for a replayable table tennis game. The assistant prefers to keep the TypeScript source in the workspace and deploy the game so it resumes on world load. Ask for a temporary trial to skip persistence. One-off setup runs separately with `execute_js` so a reload won't rebuild the court. Later you can ask whether the running version includes your changes. See [Choose a lifetime](docs/dynamic-js.en.md#choose-a-lifetime).

## More resources

[Dynamic JS guide](docs/dynamic-js.en.md) · [Build the Addon](docs/build-addon.md)

In Chinese: [Commands](docs/commands.md) · [Configuration](docs/configuration.md) · [Troubleshooting](docs/troubleshooting.md) · [Android / Termux](docs/termux.md) · [Local audit](docs/audit-platform.md) · [Migration](docs/configuration.md#迁移游戏内命令)

[Report an issue](https://github.com/rice-awa/MCBE-AI-Agent/issues) or see the [developer guide](.trellis/README.md) and [contribution guidelines](AGENTS.md). Target `dev` for pull requests.

## Acknowledgements

See [NOTICE](NOTICE) for dependency and attribution details.

| Project | Used for | License |
| --- | --- | --- |
| [Pydantic AI](https://github.com/pydantic/pydantic-ai) | Agent runtime and model integrations | [MIT](NOTICE) |
| [Pydantic AI Harness](https://github.com/pydantic/pydantic-ai/tree/main/pydantic_ai_harness) | Context compaction, reminders, skills and workspace files | [MIT](NOTICE) |
| [JaylyDev/interpreter](https://github.com/JaylyDev/interpreter) | Addon dynamic JS executor: `eval` capability, stack mapping, tick scheduling | [GPL-3.0](https://github.com/JaylyDev/interpreter/blob/main/LICENSE) |
| `timers.ts` from [JaylyDev/GametestDB](https://github.com/JaylyDev/GametestDB) | Tick timer mapping | [MIT](https://github.com/JaylyDev/GametestDB/blob/main/LICENSE) |
| [deepseek-ai/deepseek-harness](https://github.com/deepseek-ai/deepseek-harness) | Audit frontend trajectory view (compact ledger, timeline strip, inspector), following `packages/client/ui-trajectory` | [MIT](https://github.com/deepseek-ai/deepseek-harness/blob/master/LICENSE) |

GPL-3.0 and AGPL-3.0-or-later may be combined under GPLv3 section 13; new code in this repository stays AGPL-3.0-or-later.

Based on [MCBE WebSocket GPT](https://github.com/rice-awa/MCBE_WebSocket_gpt). [AGPL-3.0-or-later](LICENSE) since v2.7.0. Earlier versions remain under MIT.
