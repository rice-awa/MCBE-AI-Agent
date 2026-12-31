# 重构前后功能差异（MCBEWS/2 + 最小 Agent）

> **历史记录**：下文的“当前”指当时的重构分支。升级现行版本请按[配置迁移指南](../../../docs/configuration.md#迁移游戏内命令)操作，旧命令树和别名已失效。

本文档对照 **重构前基线** 与 **当前实现**，逐项说明命令、会话、工具、认证、审计、配置
六个维度的「保留 / 保留但行为变化 / 删除」，供从旧版本升级的用户与后续开发者查阅，避免按
旧预期使用而出错。

## 基线取值与依据

- **重构前基线**：`c8a4300`（`chore: 忽略 promo 目录`），是 `refactor/agent-core` 分支
  开工前的 `dev` 末提交。旧行为以此提交的 `CLAUDE.md` / `config.example.json` /
  `services/agent/tools.py` 为准。
- **重构主线**：`dfc93bd`（建立渐进式重构任务）→ `acab7c8`（修订为 MCBEWS/2 + 最小 Agent）
  → `67413d4`（重写最小 Agent 内核与应用）→ ... → `caa43d4`（合入 `dev` 的重构合并点）。
- **当前实现**：本分支 `feature/trellis-batch`（基于 `caa43d4`），在四项后续任务
  （`system-remind` / `error-feedback` / `mid-turn-steering` / `ai-broadcast`）完成后。
- 查看方式：`git show c8a4300:<path>`。若某旧行为在代码/文档中找不到明确依据，本文标注
  「依据不足」，不臆造。

核心替换：旧 **MCBEWS/1** 双协议栈（`mcbews:bridge_req` / `mcbews:text_resp` + 运行时
harness + 审批流 + 独立 AgentWorker 队列）→ **MCBEWS/2** 单一线协议 +
`pydantic-ai` Agent + `AgentApplication` 每玩家串行 + `pydantic-ai-harness` 摘要式压缩。

---

## 1. 命令（`minecraft.commands` → `minecraft.command_tree`）

旧配置用扁平 `minecraft.commands`（key 即匹配串）；当前用层级 `command_tree`（节点 key
是稳定 ID，匹配只用 `aliases`，`config/settings.py` 的 `SUPPORTED_COMMAND_TYPES` 是类型
白名单）。

| 旧命令（`c8a4300`） | 当前 | 状态 | 说明 |
|---|---|---|---|
| `#登录 <密码>` | `#登录 <密码>` | 保留 | 认证语义见第 4 节 |
| `AGENT 聊天 <消息>`（别名 `AGENT chat` / `AI 聊天` / `AI chat`） | `AI <内容>` / `AI 聊天 <内容>`（根别名含 `Assistant`） + `@ai` / `＠ai` 提及 | **保留但行为变化** | 新主入口是 `AI` 与消息任意位置的 `@ai` 提及；`AGENT 聊天` 前缀不再注册。普通聊天不含提及/命令不触发 Agent |
| `AGENT 脚本 <消息>`（`chat_script`） | — | **删除** | 无替代；聊天统一走 tellraw，不存在脚本发送通道 |
| `AGENT 保存`（`save`） | — | **删除** | 无替代；成功轮次自动追加 JSONL，无需手动保存 |
| `AGENT 对话 <new/switch/clear/status/list/save/restore/delete>` | `AI 对话 <new/clear/resume <数字>/list>`（根别名含 `会话`/`conversation`/`conv`） | **保留但行为变化** | 子命令精简：`new`/`clear` 均开新空会话；`resume <数字>` 按数字 ID 切换；去除 `save`/`restore`/`delete`/`status`；`switch` 改名 `resume`（别名保留 `切换`/`switch`） |
| `AGENT 连续模式 <开启/关闭/状态>` | — | **删除** | 无替代；不再有「免前缀自动触发」模式 |
| `AGENT 上下文 <开启/关闭/状态>` | — | **删除** | 无替代；上下文管理由压缩/裁剪自动处理，无手动开关 |
| `AGENT 模板 <模板名/list>` | — | **删除** | 无替代；系统提示词改为单文件 `agent.system_prompt_file`（默认 `prompts/system.md`），不热重载 |
| `AGENT 设置 <变量/别名>` | — | **删除** | 无替代；模板/变量系统整体移除 |
| `AGENT MCP <list/status/reload>` | — | **删除** | 无替代；MCP 支持整体移除 |
| `AGENT 广播 <子命令>`（`ai_broadcast`） | `#广播 <状态 / 全服 on/off / 玩家 <名字> on/off / 列表 / 重置>`（`#broadcast`） | **保留但行为变化** | 旧为 `AGENT 广播`；现改为 `#广播` 节点（`#` 前缀避免吞聊天），并新增 `auth.admins` 管理员校验与 `storage.broadcast_file` 持久化。详见 `services/gateway/broadcast.py` |
| `AGENT 同意/拒绝 [...]` | — | **删除** | 无替代；审批流整体移除（不再有需审批的写世界/高权限工具） |
| `切换模型 <提供商>` | `切换模型 <实例名 / list>`（节点 `model`） | 保留 | 「提供商」改为「provider 命名实例」；新增 `list` 列举 |
| `运行命令 <MC命令>` | — | **删除** | **部分替代**：模型侧有 `run_command` 工具（`server`/`addon` 双通道，受 `agent.command_denylist` 约束）；不再暴露玩家手动执行的 `运行命令` 命令 |
| `帮助` | `帮助` | 保留 | 由命令树渲染，内容随命令面变化 |
| — | `#stop` / `#停止` | **新增** | 取消本玩家正在运行/排队的请求（`request_stop`），保留会话与已流出文本，审计 `CANCELLED` |

---

## 2. 会话

| 维度 | 旧（`c8a4300`） | 当前 | 状态 |
|---|---|---|---|
| 会话归属 | `MessageBroker` + `HostSessionStore`，按 `(connection_id, player_name)` 分桶 | `AgentApplication` 拥有，按 `(connection_id, player_name, conversation_id)` 分桶 | **保留但行为变化**（内部重构，隔离更严格到 conversation 维度） |
| 新连接初始 | 存在默认/`"default"` 会话概念 | 每次新连接 active 为空，第一次交互才建会话；数字 ID 从 1 起、只增不复用 | **保留但行为变化** |
| 子命令 | `new/switch/clear/status/list/save/restore/delete` | `new/clear/resume/list`（+ DDUI 的 `history`） | **保留但行为变化**（见第 1 节） |
| 磁盘格式 | 旧 `data/conversations_v2/**/*.json`（`core/conversation.py` 负责保存/恢复/压缩） | 每会话一个 JSONL：`meta` 头 + `turn` 行（可选 `summary` 行 + `turn.reminders` 字段）；**不读旧 `.json`，不迁移** | **保留但行为变化**（格式从 JSON 变 JSONL v1） |
| 压缩 | 旧 `agent.compression_*`（`compression_enabled` / `trigger_ratio` / `keep_recent_turns` / `summary_max_chars` / `timeout`） | `agent.compaction`（`enabled` / `notify_in_game` / `summary_max_tokens` / `timeout_seconds` / `provider`），惰性触发、摘要以 `summary` 行追加、失败降级为整轮裁剪 | **保留但行为变化**（配置与落盘形态都变） |
| 轮次计数 | `AI 对话 list` 计轮 | 不变；`summary` 行不影响轮次计数 | 保留 |

---

## 3. 工具

旧工具集（`services/agent/tools.py`）包含只读世界工具、世界写入工具、消息/标题/actionbar
发送、ScriptEvent、Wiki 系列、provider 列举，以及 runtime harness 的写命令与审批工具。

| 旧工具 | 当前 | 状态 | 说明 |
|---|---|---|---|
| `get_player_snapshot` / `get_look_block` / `get_inventory_snapshot` / `find_entities` | 同名保留（`services/agent/tools/world.py`） | 保留 | 无变化 |
| `mcwiki_search` / `mcwiki_get_page`（+ `mcwiki_check_page_exists` / `mcwiki_check_health` / `mcwiki_list_namespaces`） | `wiki_search` / `wiki_get_page`（`services/agent/tools/wiki.py`） | **保留但行为变化** | 改名、精简；不可用返回 `unavailable`；不再有 check/health/namespaces 系列 |
| `run_minecraft_command` / `run_minecraft_commands` / `run_world_command`（写世界、成批命令） | `run_command`（单工具，`server` / `addon` 双通道） | **保留但行为变化** | 收敛为单一命令工具，受 `agent.command_denylist` 约束 |
| `place_block` / `fill_block` / `inspect_block` 等写世界工具 | — | **删除** | 无替代；写世界工具整体移除 |
| `send_game_message` / `send_colored_message` / `send_title_message` / `send_actionbar_message` / `send_script_event` | — | **删除** | 无替代；Agent 输出经 `TextDelivery` tellraw 统一交付 |
| `list_available_providers` | — | **删除** | 无替代；切换模型走 `切换模型 list` |
| runtime harness / 审批 / SubAgent / Code Mode / Shell 等工具 | — | **删除** | 无替代；运行时 harness 整体移除 |

当前工具集合由 `services/agent/tools/manager.py` 的 `TOOL_REGISTRY` 单一登记，`build_agent`
不维护硬编码清单；`agent.enabled_tools` / `agent.disabled_tools` 是配置期开关。

---

## 4. 认证

| 维度 | 旧（`c8a4300`） | 当前 | 状态 |
|---|---|---|---|
| 认证粒度 | 按玩家 `#登录 <密码>` | 按玩家 JWT（`sub=player_name`），签发/校验/持久化/滑动续期 | 保留 |
| token 存储 | `storage.tokens_file` | `storage.tokens_file`，格式 `{"version": 2, "players": {...}}` | **保留但行为变化**（旧 `{uuid, token}` 列表格式被忽略，升级需重新 `#登录`） |
| 重连恢复 | 依赖会话存储 | 重连后第一条消息自动恢复登录并滑动续期；在线期间连接钩子后台按 `jwt_expiration` 自适应换发 | **保留但行为变化**（新增在线续期） |
| 已登录再登录 | 旧行为未明确（依据不足） | 已登录时 `#登录` 只提示「无需重复登录」，不重签 | **新增/变化** |
| `dev_mode` | 有 | `dev_mode` 自动认证；且 `dev_mode` 下全员视为广播管理员 | 保留 |
| 命令与 `host.*` 共用 | — | 统一走 `services/gateway/auth.py` 的 `ensure_authenticated` | **保留但行为变化**（统一入口） |

---

## 5. 审计

| 维度 | 旧（`c8a4300`） | 当前 | 状态 |
|---|---|---|---|
| 本地审计 | 旧有 runtime harness 工具审计 `logs/runtime_harness_tools.jsonl` 与 `agent_trace_*`（JSONL 记录） | 本地审计平台：`logfire.audit_db`（默认 `data/audit.sqlite3`）+ `tools/audit_viewer.py` 前端 + SSE | **保留但行为变化**（JSONL 记录 → SQLite 审计平台） |
| 轨迹 | 旧 `agent_trace_*` 轨迹（`logs/agent_traces.jsonl`，独立 API 端口） | `tools/audit/trajectory.py` 纯函数在「一轮 = 一 request = 一 trace」上拼 `user/model/think/tool/sub/answer/error/compact` 步骤 | **保留但行为变化** |
| 步骤事件 | — | `record_step_event` 推 `step.*`（工具/正文增量/压缩/提醒/steering/错误反馈）经 SSE | **新增** |
| 压缩事件 | — | `step.compaction_started/finished/failed` + 轨迹 `compact` 步骤 | **新增** |
| 失败轮次 | 旧有部分错误记录（依据不足） | 记 `error_code` / `error_message` / `partial_text`；取消统一 `CANCELLED` | **保留但行为变化** |
| 关闭时 | — | `logfire.audit_db: null` 时全部 no-op | 保留（默认开启） |

---

## 6. 配置

| 维度 | 旧（`c8a4300`） | 当前 | 状态 |
|---|---|---|---|
| provider | 扁平 `providers.<name>`，仅 `model`/`base_url`/`api_key`，含原生 `ollama` | 命名实例 + 显式 `protocol`（`openai-chat-completions`/`openai-responses`/`anthropic-messages`/`google-generate-content`），支持实例级 `thinking`；原生 Ollama 删除（按 OpenAI 兼容显式接入） | **保留但行为变化**（旧扁平 provider 字段被拒绝） |
| 命令面 | `minecraft.commands`（扁平） | `minecraft.command_tree`（层级，`SUPPORTED_COMMAND_TYPES` 白名单）；旧 `commands` 不再接受 | **保留但行为变化** |
| 聊天触发 | 无 `chat_mentions` | `minecraft.chat_mentions`（默认 `["@ai","＠ai"]`，大小写不敏感） | **新增** |
| Agent 压缩 | `agent.compression_*` | `agent.compaction {enabled,notify_in_game,summary_max_tokens,timeout_seconds,provider}` | **保留但行为变化**（见第 2 节） |
| 上下文注入预算 | — | `agent.reminder_max_tokens`（默认 2048） | **新增** |
| 回合中途消息 | — | `agent.mid_turn {mode: steer / queue, notify_in_game}`（默认 `steer`） | **新增** |
| 广播 | `minecraft.ai_broadcast_default`（新连接默认全服广播，默认 true） | `auth.admins`（管理员名单）+ `storage.broadcast_file`（默认 `data/broadcast.json`，默认关闭） | **保留但行为变化**（默认行为从「开」变「关」，改为管理员显式管理） |
| 系统提示词 | `agent.system_prompt`（内联字符串）+ 模板目录 | `agent.system_prompt_file`（单文件，默认 `prompts/system.md`，缺失/空白启动失败） | **保留但行为变化** |
| 工具开关 | 无 | `agent.enabled_tools` / `agent.disabled_tools`（配置期，`enabled_tools` 存在时以其为准） | **新增** |
| 命令 denylist | runtime harness 的 `hard_deny_command_roots` 等 | `agent.command_denylist`（宿主侧拦截 `run_command`） | **保留但行为变化** |
| 队列 | `queue.llm_worker_count` / `queue.max_size` | `agent.max_pending_per_player` | **保留但行为变化** |
| 已删配置块 | `mcp.*` / `addon.protocol.*` / `model_metadata.*` / `agent.runtime_harness.*` / `agent.agent_trace_*` | — | **删除**（无替代；出现在配置中会被拒绝或忽略，按字段而定） |

---

## 升级须知（checklist）

1. **重新登录一次**：旧 `tokens.json` 的 `{uuid, token}` 列表格式被忽略，升级后每位玩家需
   重新 `#登录 <密码>` 以生成 `{"version": 2, ...}` 格式令牌。
2. **旧命令全部失效**：`AGENT 聊天/脚本/保存/对话/连续模式/上下文/模板/设置/MCP/同意/拒绝`
   与 `运行命令` 不再注册；改用 `AI <内容>` / `@ai` / `AI 对话 <new|clear|resume|list>` /
   `切换模型` / `#stop` / `帮助`；广播改 `#广播`。
3. **旧配置字段被拒绝**：扁平 `providers.<name>`（无 `protocol`）、扁平
   `minecraft.commands`、`mcp.*`、`agent.runtime_harness.*`、`agent.system_prompt`（内联）、
   `agent.compression_*` 等均不再接受；请从新的 `config.example.json` 重新生成并按需填充。
4. **provider 需显式 protocol**：每个实例声明四协议之一；第三方服务用 `base_url` 接入，
   标准 DeepSeek 模型 ID 无需 `vendor`。旧 `vendor: deepseek` 仍可用于 OpenAI 兼容协议。
5. **旧 Addon 不兼容**：仅支持 MCBEWS/2 产品 Addon；旧 MCBEWS/1 Addon 会被拒绝，需使用
   与新 SDK 匹配的 Addon。
6. **会话历史不迁移**：旧 `data/conversations_v2/**/*.json` 不读取、不迁移；升级后从空会话
   开始，旧 JSON 需自行留存。
7. **广播默认关闭**：如需广播，在 `auth.admins` 配置管理员，用 `#广播 全服 on` 或
   `#广播 玩家 <名字> on` 开启。
8. **新增可选能力**：`agent.mid_turn`（默认 `steer`）、`agent.reminder_max_tokens`、
   `agent.compaction`、`agent.command_denylist`、`agent.enabled_tools/disabled_tools`；
   保持默认即可获得推荐行为。

---

## 依据

- 重构前基线：`c8a4300:CLAUDE.md`、`c8a4300:config.example.json`、
  `c8a4300:services/agent/tools.py`。
- 重构路线：`dfc93bd`（`docs/agent` 建立渐进式重构任务）、`acab7c8`（修订为 MCBEWS/2 +
  最小 Agent）、`67413d4`（重写最小 Agent 内核与应用）。
- 当前实现：[`AGENTS.md`](../../../AGENTS.md)（当前）、`config.example.json`（当前）、
  `services/agent/tools/manager.py`、`services/gateway/broadcast.py`、
  `services/agent/reminders.py`、`services/agent/error_feedback.py`、
  `services/agent/steering.py`。
