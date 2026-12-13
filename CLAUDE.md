# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

MCBE AI Agent 是一个 Minecraft Bedrock Edition AI 聊天机器人服务器，基于 Pydantic AI 2.x 构建。

- **Python**: 3.11+
- **框架**: `pydantic-ai==2.77.0`, `pydantic>=2.0`
- **SDK**: `mcbe-ws-sdk`（MCBEWS/2 线协议；SDK 变更在独立仓库完成并发布，主仓库只消费公开 API；版本号只在 `requirements.txt` 声明）
- **主要依赖**: click, httpx, httpx2, PyJWT, structlog, websockets

架构由 MCBEWS/2 传输层与 Pydantic AI Agent 内核组成。旧 MCBEWS/1、Runtime Harness、
独立审批流、写世界工具、模板/变量、Trace、旧的 MCP 运行时均已删除，不提供兼容层；
内置只读 `sapi_docs` MCP（默认 `https://sapi.dogelake.cn/mcp`）与随仓库发布的
`skills/dynamic-js` Agent Skill 已接入，Wiki 检索工具也已回归，新增能力按现有工具与
业务方法契约扩展。

聊天由 `AI <内容>` / `AI 聊天 <内容>` 或消息中的 `@ai` / `＠ai` 触发；普通聊天不送 AI。
认证按玩家名持久化（JWT + `storage.tokens_file`），每次新连接从空会话开始，成功轮次以
JSONL 追加到 `storage.conversations_dir`。旧 `AGENT *` 命令、连续模式、上下文开关与
save/restore/delete 会话动作均已删除。

## Common Commands

```bash
python cli.py init                     # 从示例生成 config.json 与 .env
python cli.py info                     # 查看 provider 实例、配置摘要、压缩开关与启用/未启用工具
python cli.py test-provider <name>     # 用一次真实请求测试 provider
python cli.py serve [--dev] [--audit]  # 启动 Host + Agent（--audit 同时开审计前端）
pytest                                 # 运行离线测试
cd MCBE-AI-Agent-addon && pnpm test    # Addon 测试
cd MCBE-AI-Agent-addon && pnpm build   # Addon 构建（含 protocol:check）
```

## Architecture

```text
Minecraft 客户端（原生聊天 / DDUI，MCBEWS/2）
      │ mcbews:negotiate_v2 / mcbews:packet_v2 / stream/1
      ▼
McbeServer（mcbe-ws-sdk）
  ├─ ConnectionHook（五个钩子：connect/disconnect/message/command/error）
  ├─ ResponseSink + McbeOutboundDelivery（出站 tellraw / 分片）
  └─ server.v2（V2Bridge：request / notify / stream / registry）
      ▼
HostGatewayServer（services/gateway/）
  ├─ HostBusiness：host.chat.submit / host.session.request / host.events
  ├─ HostCommandHandlers：游戏内命令（command_tree 编译结果）
  ├─ HostSessionStore：每玩家运行时（认证 / active 会话 / provider）
  ├─ Auth：ensure_authenticated（命令与 host.* 共用）
  └─ V2SnapshotGateway → server.v2.request("get_player_snapshot")
      ▼
AgentApplication（services/agent/application.py）
  ├─ 每玩家串行队列 + 取消 + generation token
  ├─ ensure_session / JSONL 轮次追加 / 摘要式压缩 + 整轮裁剪
  └─ Agent 内核（run_stream_events）+ 工具集合
      ▼
ModelRegistry（四个显式协议）→ OpenAI / Anthropic / Google 端点
```

核心设计：

- **单一线协议**: 只有 MCBEWS/2。禁止 MCBEWS/1 双栈、V1 fallback、旧路由或旧 Addon 兼容。
- **非阻塞钩子**: 钩子内禁止 await LLM 或桥 RTT；一律 `asyncio.create_task`。
- **聊天触发**: `chat_mentions`（默认 `@ai` / `＠ai`，大小写不敏感）优先于命令树；清洗
  后剥离最长聊天前缀再提交。没有提及或可识别命令的普通聊天不触发 Agent。
- **按玩家认证**: `PlayerRuntime.authenticated` 属于玩家而不是连接；`#登录` 签发绑定
  `sub=player_name` 的 JWT，重连后第一条消息自动恢复并滑动续期，在线期间临期由连接
  钩子的后台任务换发；已登录时 `#登录` 只提示无需重复登录。`dev_mode` 自动认证。
  命令与 `host.*` 业务都必须经过 `services/gateway/auth.py` 的 `ensure_authenticated`。
- **会话生命周期**: 每次新连接 active 会话为空，第一次交互才创建；玩家内数字 ID 从 1
  独立编号、只增不复用；`new` / `clear` 开新空会话，`resume <数字>` 切回旧会话。
- **会话隔离**: 身份只用 `event.sender` / 显式 `player_name`；认证按
  `(connection_id, player_name)` 归属玩家，历史、锁、上下文按
  `(connection_id, player_name, conversation_id)` 分桶。禁止用 `ConnectionState.player_name` 做业务分支。
- **Gateway 与 Agent 分离**: Gateway 管连接、身份、认证、路由、交付、分片；Agent 不导入
  SDK DTO、DDUI 类型或分片逻辑。
- **类型安全**: Pydantic 模型用于配置、事件、工具结果和会话结果，extra 字段默认拒绝。
- **Provider 实例**: `config.json` 的 `providers` 是命名实例，实例名只是身份；每个实例显式声明
  `protocol`（`openai-chat-completions` / `openai-responses` / `anthropic-messages` /
  `google-generate-content`）。第三方服务通过 `base_url` 接入。

## Agent 约束

- 工具定义集中在 `services/agent/tools/` 包（`deps.py` / `world.py` / `command.py` /
  `wiki.py` / `skills.py` / `dynamic_js.py` / `workspace.py` / `export.py` /
  `run_workspace.py` / `todo.py`），由
  `services/agent/tools/manager.py` 的 `ToolManager` 统一注册；
  `agent_core.py` 的 `build_agent` 只从管理器取得工具列表，不再维护硬编码列表。新增工具 =
  在包内加模块 + 在 `TOOL_REGISTRY` 登记一行（工具名必须等于函数名）。当前工具：只读世界
  工具 `get_player_snapshot`、`get_look_block`、`get_inventory_snapshot`、`find_entities`，
  命令工具 `run_command`（`server` / `addon` 两种执行通道），`wiki_search` /
  `wiki_get_page`，`read_skill`（按需读取 Agent Skill 正文），`todo`（读写当前对话的任务
  计划，计划详情只在当前世界与对话作用域内可见），默认关闭的管理员动态 JS 工具 `execute_js` /
  `subscribe_js` / `unsubscribe_js` / `list_js_subscriptions` 与部署管理工具
  `put_js_deployment` / `list_js_deployments` / `disable_js_deployment` /
  `delete_js_deployment`，默认关闭的世界级工作区写锁工具
  `workspace_lock` / `workspace_unlock` / `workspace_status` 与 `run_workspace`（工作区预检与
  真实编译执行，随 `agent.workspace.enabled` 注册），以及默认关闭的管理员工作区
  导出工具 `export_workspace`（`runtime` 产出可直接放入 `behavior_packs` + `resource_packs`
  的编译包，行为包与资源包互相声明依赖、导入后一起生效；`dev` 产出可继续开发的 ts-starter
  工程；工作区可用 `@minecraft/server` 与 `@minecraft/server-ui` 写 UI；可传
  `name` / `description` 作为 manifest 展示字段，
  要求模型先阅读工作区实际代码再生成简洁具体的名称与一句话描述，留空用默认值；受
  `agent.workspace.export.enabled` 控制且要求工作区开启）。新增只读能力直接扩展；写入、
  Shell、SubAgent、Code Mode 等有副作用或高权限能力
  必须先设计审批、超时与失败语义，不能作为普通工具直接暴露。动态 JS 与工作区导出是例外：
  默认关闭、仅管理员可用、不设逐次审批；动态 JS 靠管理员门禁 + 准入 guards +
  `host.command.request` 的 denylist 控制，导出读取工作区快照、写独立产物目录（编译缓存
  落在工作区 `build/`）并复用同一审计文件。工作区文件工具来自
  Harness `FileSystem` capability，不经 `TOOL_REGISTRY`；同样仅管理员可见，写类工具受世界级
  写锁约束。
- 长程进度：`services/agent/progress/` 按 `(world, player, conversation)` 在
  `<storage.conversations_dir>/progress.sqlite3` 记录目标、步骤、补充、意图与真实回执。
  `todo` 按需使用，不把计划注入每一轮；历史中的参数与返回由 `agent_core._history_messages`
  脱敏并保留调用配对。世界身份不明、权限变化时禁止访问旧进度。
  `ProgressGuard` 不根据玩家措辞或旧回执拦截工具。模型决定是否重试或换方案，宿主不自动重放；
  每次调用独立校验权限、命令策略、写锁和预算。进度写入失败单独报告，不替换工具结果、
  中断补充指令交付或覆盖终态。新操作成功不能核销另一项未知回执。

- MCP 是只读查询能力，不是聊天主链路：`services/agent/mcp.py` 用 pydantic-ai
  `MCPToolset` 逐 server 构造（HTTP streamable 或 stdio），启动时带超时探测，失败只跳过
  该 server 并记 warning；运行期连接失败降级为本轮无 MCP 工具，`AI 你好` 等聊天不受影响。
  关闭 `agent.mcp.enabled` 时不构造 client、不发连接、不显示任何 MCP 工具。MCP 工具名统一
  加 `mcp_` 前缀（`PrefixedToolset`），模型看到的是 `mcp_search_docs` 这类名字，与内置工具
  一眼可分；前缀让「MCP 与本地工具重名」结构上不可能，两个 server 之间重名仍在启动期报错。
- Agent Skill 随仓库发布在 `skills/dynamic-js/SKILL.md`，由
  `pydantic_ai_harness.skills.Skills` 在启动期解析，模型通过 `read_skill` 工具按需读取正文：
  系统提示只列名称与描述，正文不常驻上下文。不使用框架的 deferred capability——`load_capability`
  是 pydantic-ai 保留工具名，框架强制注入且无法改名。Skill 解析失败（缺 `description`、
  YAML 非法、目录缺失）在 `serve` 监听前失败；`python cli.py info` 显示已加载的 Skill。
- `agent.enabled_tools` / `agent.disabled_tools` 是配置期开关（改 `config.json` 后重启）：
  `enabled_tools` 存在时以它为准；未知工具名在启动阶段失败并指出字段与工具名；被禁用的
  工具会向系统提示词追加一行"本次未启用"说明，该字符串仍同时用于 Agent 构造与上下文预算。
- `run_command` 的命令策略在宿主侧执行：`services/agent/command_policy.py` 读取
  `agent.command_denylist`，命中时不发送请求。SDK 与 Addon 不做命令过滤。
- 系统提示词来自 `agent.system_prompt_file`（默认 `prompts/system.md`）指定的单个文件，
  启动时读取一次；文件缺失、不是文件或空白时 `serve` 在监听前退出。Agent 构造与上下文
  预算必须共用同一份文本，不热重载。
- 上下文管理：预算 = `context_window - context_output_reserve_tokens - instructions`。载入
  历史超过压缩阈值时做摘要式压缩（`agent.compaction.enabled`，默认开启）：阈值取
  `trigger_tokens` / `floor(context_window × trigger_ratio)` / 预算三者之一，并与预算取
  `min`；压缩后按 `keep_tokens = floor(threshold × keep_ratio) - summary_max_tokens`
  保留逐字尾部，更早的轮次折叠成一条摘要。未超阈值时零额外 LLM 调用。摘要失败 / 超时时
  本轮在内存内按硬预算（含提醒文本）做一次紧急裁剪，不写 JSONL、不改变终态；策略没有
  可折叠内容时记为 `skipped`，不提示也不审计为失败；取消原样传播。`enabled=false` 时
  历史原样送入模型，不做任何裁剪。
- 压缩结果以 `{"kind":"summary",...}` 行追加到同一 JSONL，**不改写、不删除**已有 `turn`
  行；`load()` 应用最后一条 summary 行 = 摘要前缀 + `turn` 消息流中 `covered_messages`
  之后的原文（绝对边界，追加轮次后不会丢尾）。`AI 对话 list` 的轮次计数不变。`agent.compaction.notify_in_game=true` 时，压缩
  开始与失败各发一条灰色 tellraw（不进入答案流）。审计产生
  `step.compaction_started` / `step.compaction_finished` / `step.compaction_failed` 与轨迹
  `compact` 步骤；审计关闭时 no-op。
- 上下文注入：`services/agent/reminders.py` 是唯一入口，把若干 `Reminder` 条目合并成一段
  `<system_remind>` 文本，经 `AgentDeps.reminder_text` 交给 `build_agent` 挂载的
  `SystemReminders`，以 request-scoped part 注入本次请求。harness 的动态提醒回调每个
  model request 都会调用，所以文本由 `AgentDeps.take_reminder()` 取一次：一轮只在第一次
  请求注入，工具调用产生的后续请求不再重复。条目按 key 去重、按 priority
  截断，预算由 `agent.reminder_max_tokens`（默认 1500）控制。volatile 只本轮可见；durable
  以结构化条目写入 `turn` 行的 `reminders` 字段并在下一轮重新组装，渲染文本与提醒 part
  不进入 JSONL 的 `messages`（`run_agent` 用 `strip_reminder_parts()` 兜底）。审计记录
  `step.reminder`；轨迹里 system 消息是独立的 `remind` 行，不并进 `user` 行。
- 错误反馈：`services/agent/error_feedback.py` 把每玩家上一轮的终态
  （`ok` / `failed` / `cancelled` / `timeout`）缓存为 `LastOutcome`；下一轮组装时若上轮非
  `ok`，追加一条 `volatile` 的 `prev_error` 提醒（一次性，取出即消费），渲染文案为
  「上一轮对话被中断/超时/失败…」。成功轮次清空错误标记、不注入。缓存键沿用
  `(connection_id, player_name)`，只同连接内有效；断线重连或切换对话会重置运行时、提醒
  丢失。提醒不写 JSONL、不计轮次；审计记录 `step.error_feedback`。
- 思考强度由全局 `agent.thinking` 映射到 pydantic-ai `ModelSettings.thinking`；思考内容默认
  不输出到游戏内。`agent.show_thinking=true` 时只追加灰色 tellraw，不发布 `host.events`
  思考事件，也不改变 JSONL 中的思考消息。`agent.thinking_summary` 默认 `null`，只有显式
  `true` 时才请求可读思考摘要；它不是界面显示开关。
- 只有成功轮次追加 JSONL；失败、超时、取消不写历史，也不改变下一次成功轮次的上下文。
  失败时保留 `partial_text` 并写入审计（状态 `error`）。
- 成功只来自 `AgentRunResultEvent`；超时、取消、usage limit、异常都转成明确的终止状态。
- 离线测试用 `FunctionModel`，不要请求真实付费 API。

## Flow Control

出站长文本由 SDK `McbeOutboundDelivery` 分片，避免 MCBE 拒绝超长 `commandRequest`。宿主侧
不要再手写 `commandLine` 分片。

`config.json` → `flow_control`：

- `command_line_byte_budget`（默认 461；项目实测兼容预算，不是官方 API 上限）
- `max_chunk_content_length`（默认 400）
- `chunk_sentence_mode`（默认 true）
- `chunk_delays.tellraw / scriptevent`

文本流（`stream/1`）的增量由 `services/gateway/delivery.py` 合并、按句/长度刷新，完成帧只发
一次 `text.done` 与 usage；失败发 `text.failed`。

## Key Files

| File | Purpose |
|------|---------|
| `cli.py` | 应用入口；组装 `SnapshotBinding` + `AgentApplication` + `HostGatewayServer` |
| `config/settings.py` | Pydantic Settings；`command_tree` / `chat_mentions`、provider 实例、Agent/流控/存储/日志/Logfire 配置 |
| `config/observability.py` | Logfire / 本地审计初始化、Pydantic AI / httpx instrumentation、日志转发与隐私开关 |
| `core/session.py` | 连接/玩家运行时标识；认证与 active 会话在 `PlayerRuntime` |
| `services/gateway/server.py` | `HostGatewayServer`：SDK Facade 生命周期 |
| `services/gateway/hook.py` | `HostConnectionHook`：五个连接钩子（非阻塞）与 `@ai` 优先分发 |
| `services/gateway/business.py` | `host.chat.submit` / `host.session.request` / `host.events` / `host.command.request` |
| `services/gateway/auth.py` | `ensure_authenticated`：命令与 host.* 共用的按玩家认证/恢复；`is_admin` 管理员判定 |
| `services/gateway/settings_map.py` | `compile_command_tree`：层级命令树 → SDK 扁平命令表 |
| `services/gateway/delivery.py` | 文本流增量合并与 tellraw 发送 |
| `services/gateway/broadcast.py` | 广播策略持久化（`BroadcastPolicy` / `BroadcastStore`）与 `BroadcastSink` 包装器 |
| `services/gateway/command_handlers.py` | 游戏内命令业务（登录 / 聊天 / 会话 / 模型 / 广播 / 帮助） |
| `services/gateway/session_store.py` | 宿主连接与每玩家运行时（认证 / active 会话 / provider） |
| `services/gateway/agent_gateway.py` | `V2SnapshotGateway`：get_player_snapshot 适配 |
| `services/gateway/dynamic_code.py` | `V2DynamicCodeGateway`：管理员门禁、guards、`eval_*` 调用、异常映射与审计 |
| `services/agent/application.py` | `AgentApplication`：队列、锁、取消、`ensure_session`、会话管理 |
| `services/agent/agent_core.py` | Pydantic AI Agent 构建与运行 |
| `services/agent/providers.py` | `ModelRegistry`：四协议显式构造、provider vendor / `DeepSeekProvider` 与客户端关闭 |
| `services/agent/prompts.py` | `load_system_prompt`：加载 `agent.system_prompt_file` 指定的单个文件 |
| `services/agent/context.py` | 整轮上下文裁剪与 token 预算 |
| `services/agent/compaction.py` | 摘要式上下文压缩：惰性触发、尾部轮次保留、摘要落盘与失败降级 |
| `services/agent/reminders.py` | `<system_remind>` 注入通道：去重 / 优先级 / 预算、渲染与持久化前剔除 |
| `services/agent/error_feedback.py` | 上一轮失败/取消/超时的终态缓存与 `volatile` 提醒渲染 |
| `services/agent/tools/` | 工具包：`deps.py`（`AgentDeps`）、`world.py`（四个只读世界工具）/ `command.py` / `wiki.py` / `skills.py`（`read_skill`）/ `dynamic_js.py` / `workspace.py` / `export.py`（工具实现）、`manager.py`（`ToolSpec` / `TOOL_REGISTRY` / `ToolManager`） |
| `services/agent/workspace.py` | 工作区：Harness `FileSystem` capability、管理员过滤、写锁门禁与根目录创建 |
| `services/agent/workspace_lock.py` | 世界级工作区写锁：租约、获取/续期/释放/查询、断线清理 |
| `services/agent/export/` | 工作区导出：`models.py` 结果/错误码、`compiler.py` esbuild 编译与产物缓存、`templates.py` 模板加载、`runtime_pack.py` / `dev_project.py` 两种产物、`service.py` 门禁与原子落盘、`audit.py` 审计 |
| `config/templates/addon/` | 导出模板资产：`compat.json` 版本源与 `runtime/` / `dev/` 骨架（全离线） |
| `services/agent/dynamic_js/guards.py` | 动态 JS 准入规则：共享规则文件加载与 Python tokenizer |
| `services/agent/command_policy.py` | 宿主命令 denylist 解析与检查 |
| `services/agent/wiki.py` | Wiki HTTP 客户端与不可用占位实现 |
| `services/agent/mcp.py` | MCPToolset 构造、有界启动探测、运行期降级与工具名冲突检查 |
| `services/agent/skills.py` | `Skills` 启动期解析：仓库内 `skills/`、仓库根 workspace、技能目录文本 |
| `skills/dynamic-js/SKILL.md` | 动态 JS Agent Skill：SAPI 查询顺序、硬约束与 guards 示例 |
| `services/agent/history.py` | JSONL 会话存储：meta 头、轮次追加、数字 ID、列表/历史读取 |
| `services/agent/contracts.py` | `SnapshotGateway` / `WorldGateway` / `DynamicCodeGateway` 协议与对应晚绑定 Binding |
| `MCBE-AI-Agent-addon/` | 行为包 + 资源包（直接引用同 tag SDK TS 源） |
| `docs/dev/development.md` | 开发指南 |

## Supported Providers

`config.json` 中默认提供四个实例，可自行增删：

- `main`：OpenAI 兼容 Chat Completions（默认指向 DeepSeek，示例带 `"vendor": "deepseek"`）
- `openai-responses`：OpenAI Responses API
- `anthropic`：Anthropic Messages
- `gemini`：Google Generative Content

`providers.<name>.vendor` 是显式模型语义开关，目前只接受 `deepseek`，且只能用于 OpenAI
兼容协议；不要按实例名或 `base_url` 自动猜测。它不会改变 transport，而是选择 pydantic-ai
内置的 `DeepSeekProvider`（自带思考字段与 `reasoning_content` 回传规则），不再手动传
ModelProfile。原生 Ollama 已删除；需要时按 OpenAI 兼容协议显式配置一个实例。

`providers.<name>.timeout` 默认 `null`，表示继承 `agent.request_timeout`；
`Settings.request_timeout_for(name)` 是唯一解析点，`run_agent`、`cli.py info` 与
`ModelRegistry` 都从这里取值，不要在别处再算一次。

## Supported Commands (In-Game)

| Command | Description |
|---------|-------------|
| `#登录 <密码>` | 玩家级认证；同连接其他玩家不受影响，重连后自动恢复 |
| `AI <内容>` / `AI 聊天 <内容>` | 与 AI 对话（根别名含 `Assistant`） |
| `@ai <内容>` / `<内容> @ai` | 消息任意位置的提及触发聊天（大小写不敏感，`＠ai` 亦可） |
| `AI 对话 <子命令>` | 管理对话：`new` / `clear` / `resume <数字>` / `list` |
| `切换模型 <实例名\|list>` | 切换当前玩家的 provider 实例 |
| `#stop` / `#停止` | 取消本玩家正在运行/排队的请求；保留当前会话，已流出的文本保留，审计落 `error_code=CANCELLED` |
| `#广播 <子命令>` | 管理员管理 AI 广播：`状态` / `全服 on\|off` / `玩家 <名字> on\|off` / `列表` / `重置` |
| `帮助` | 显示帮助信息 |

会话动作别名：`new`（新建/新）、`clear`（清空/清除）、`resume`（恢复/切换/switch）、
`list`（列表）；会话根别名含 `会话` / `conversation` / `conv`。`@ai` 优先于命令解析，
`@ai AI 对话 list` 是聊天内容而不是命令。

`#stop` 的别名带 `#` 前缀：SDK 的命令解析是整词前缀匹配，裸 `stop` / `停止` 会把玩家
正常聊天里的这两个词当成命令吞掉。`stop` 走 `AgentApplication.request_stop`，与
`cancel_player` 不同——不递增 generation、不清 active 会话、不等待任务结束，所以被取消的
轮次仍会向自己的 sink 发终态、文本流能正常收尾。

`#广播` 同样带 `#` 前缀，是单个命令节点（`type="broadcast"`），子命令在
`HostCommandHandlers.handle_broadcast` 内解析。管理员 = `dev_mode` 或玩家名在
`auth.admins` 中（大小写不敏感）。广播只在成功轮次（`RunCompleted`，JSONL 已提交）后以
`@a` 额外发送提问与回答，best-effort，不影响请求者的回答、历史与终态；判定在 submit 时
做一次，轮次中途改策略下一轮生效。

`AGENT 聊天`、`AGENT 对话`、`AGENT 保存`、`AGENT 连续模式`、`AGENT 上下文` 以及
`save/restore/delete/status/saved` 均已删除；模板、变量、MCP、旧的广播动作、审批和 `运行命令`
也不再注册。旧配置中的这些条目会在编译期告警并忽略，不会静默执行。

## Configuration

配置分为普通配置和敏感配置：

- `config.json`：普通应用配置，`python cli.py init` 后由 `config.example.json` 生成；不提交。
- `.env`：只保存密钥、密码等敏感内容，`python cli.py init` 后由 `.env.example` 生成；不提交。

`.env` 保留的敏感项：`SECRET_KEY`、`WEBSOCKET_PASSWORD`、`DEEPSEEK_API_KEY`、
`OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`GOOGLE_API_KEY`、`LOGFIRE_TOKEN`。

普通配置在 `config.json` 中维护，包括：`server`、`auth`、`providers`、`agent`、
`flow_control`、`websocket`、`minecraft`、`storage`、`logging`、`logfire`、`dev_mode`。

- `agent.system_prompt_file`：系统提示词单文件，默认 `prompts/system.md`；文件缺失、不是
  文件或为空白时 `serve` 在监听前退出。旧 `agent.instructions` / `agent.prompt_dir` 不再接受。
- `agent.reminder_max_tokens`：每轮 `<system_remind>` 注入文本的 token 预算，默认 `1500`，
  必须 ≥ 1；与上下文裁剪共用 `estimate_text_tokens` 估算口径。
- `agent.run_timeout` / `agent.request_limit` / `agent.tool_calls_limit`：整轮时限默认
  `3600.0`（显式 `null` 关闭，其余预算仍生效）与每轮用量上限默认 `300` / `1000`。三者
  各自计数、各自归因，超时与超限的终态分别是 `TIMEOUT` / `IDLE_TIMEOUT` /
  `REQUEST_TIMEOUT` / `USAGE_LIMIT`，不得合并成 `LLM_ERROR`。显式旧值（如 `180.0`）
  继续生效，`python cli.py info` 的「单轮预算」行打印实际生效值。
- `agent.request_timeout` / `agent.idle_timeout` / `agent_retries`：单次请求超时默认
  `300`（`providers.<name>.timeout` 显式配置时优先，默认 `null` 表示继承），空闲超时
  默认 `300`（只有流式增量与工具事件刷新，连接心跳不刷新），模型重试默认 `5`。
- `agent.context_output_reserve_tokens`：输出预留默认 `16384`，实际取
  `min(该值, context_window // 4)`。
- `agent.compaction`：摘要式上下文压缩，默认
  `{"enabled": true, "notify_in_game": true, "summary_max_tokens": 1200,
  "timeout_seconds": 30.0, "provider": null, "trigger_tokens": null,
  "trigger_ratio": 0.75, "keep_ratio": 0.6}`。`trigger_tokens`（绝对 token）与
  `trigger_ratio`（占模型窗口比例）互斥，同时配置会让启动校验失败；未显式配置
  `trigger_ratio` 时取 `0.75`；两者都未配置时使用真实预算。阈值始终与真实预算取 `min`，
  只允许提前压缩。`keep_ratio` 必须 `< 1`，
  决定压缩后保留的逐字尾部占阈值的比例。触发是**惰性**的：仅当载入历史（含已有摘要）
  估算 token 超过阈值时才调用摘要模型，未超阈值时零额外 LLM 调用。`provider` 为 `null`
  时使用本轮 provider 实例，否则必须是已配置的实例名（启动时校验）。摘要失败 / 超时只在
  内存内做一次紧急裁剪，本轮照常运行；策略没有可折叠内容时记为 `skipped`；`#stop` 或
  断线取消会中断压缩，不写摘要行、不改变历史。`enabled=false` 时历史原样送入模型，但
  `load()` 仍应用已有 summary 行。摘要以新行类型 `{"kind":"summary",...}` 追加到同一
  JSONL，不改写 `turn` 行；`python cli.py info` 会打印阈值口径、`keep_ratio` 与生效的
  provider。旧 `agent.max_history_turns` 不再接受。
- `agent.mid_turn`：回合中途消息语义，默认 `{"mode": "steer", "notify_in_game": true}`。
  `steer` 时玩家在活跃 run 期间再发一条消息会注入当前 run 的下一次 model request（不创建
  新 task、不改变 `response_id`、不递增 generation）；`queue` 时作为独立的一轮排在当前轮
  之后。容量复用 `agent.max_pending_per_player`，超限返回 `BUSY`；`#stop` / 断线丢弃
  未送达消息，正常结束或失败则重排为下一轮。审计写 `step.steered`，`python cli.py info`
  打印当前模式。
- `agent.thinking`：`true` / `false` / `minimal` / `low` / `medium` / `high` / `xhigh` /
  `max`，默认 `true`；`agent.show_thinking` 只控制游戏内灰色思考输出，默认 `false`，不参与
  模型请求；`agent.thinking_summary` 默认 `null`，显式 `true` 才请求可读思考摘要。
- `agent.wiki_base_url` / `agent.wiki_timeout_seconds` / `agent.wiki_max_chars`：Wiki 检索
  服务地址、超时与单页返回字符上限；Wiki 不可用时工具返回 `unavailable`，不影响聊天。
- `agent.mcp`：`{"enabled": true, "servers": [...]}`。每个 server 有唯一的 `name`
  （作为 `MCPToolset` 的 `id`）、`transport`（`http` / `stdio`）、`enabled` 与
  `timeout_seconds`；`http` 必须有 `url`，`stdio` 必须有 `command`，两种 transport
  的字段互斥，混用或缺失在启动边界失败。默认内置 `sapi_docs` HTTP server 指向
  `https://sapi.dogelake.cn/mcp`，只读查询 SAPI，可追加 stdio server。关闭
  `enabled` 或单个 server 时不构造 client、零网络请求。`serve` 启动时逐个探测并在日志
  记录状态；`python cli.py info` 会联网探测并显示每个 server 的 name / transport /
  状态 / 工具名。
- `agent.command_denylist`：宿主命令 denylist，默认只拦截基岩版服务器与权限管理命令
  （`stop` / `reload` / `kick` / `op` / `deop` / `permission` / `allowlist` /
  `whitelist`）；大小写不敏感，前导 `/` 会被忽略，命中时不发送请求。基岩版没有
  Java 的 `ban` / `ban-ip`（封禁靠 `allowlist` + `kick`）。
- `agent.enabled_tools` / `agent.disabled_tools`：配置期工具开关，默认全部启用
  （`enabled_tools: null`、`disabled_tools: []`）；`enabled_tools` 存在时以它为准，
  `disabled_tools` 被忽略并记一条 warning；`enabled_tools: []` 表示不注册任何工具。
  未知工具名在启动阶段失败并指出字段与工具名；`python cli.py info` 会打印启用与未启用
  的工具。
- `logging.enable_ws_diagnostics`：可选 MCBEWS/2 传输元数据诊断，写入
  `logging.files.websocket_diagnostics`；只记录帧阶段、类型、请求 ID 和字节数，不记录正文。
  与原始报文开关 `enable_ws_raw_log` 分离，排查结束后建议关闭。
- `agent.dynamic_js`：管理员动态 JS 执行，默认 `enabled=false`。关闭时四个动态 JS 工具
  强制并入 disabled，且优先于 `enabled_tools`；`guards_file` 与 `audit_file` 的父目录在
  网关构造时无条件校验，缺失会让 `serve` 在监听前退出。`max_code_bytes`（默认 16384）、
  `timeout_ms`（默认 3000）、`max_subscriptions`（默认 32）、`notify_risk`、`allow_commands`
  控制上限与行为。`grants` 只是审计标签，不是运行时隔离；非管理员在 Host 侧直接拒绝，
  不产生 bridge 请求；命令只能走 `ctx.cmd` → `host.command.request` 并复用 denylist。
- `agent.workspace`：世界级工作区文件工具与写锁，默认 `enabled=false`。关闭时
  `workspace_lock` / `workspace_unlock` / `workspace_status` 强制并入 disabled（优先于
  `enabled_tools`），并且不构造 Harness `FileSystem`、不挂载 workspace、不创建工作区目录。
  `root_dir`（默认 `data/workspaces`）是父目录。`WorkspaceManager` 复用任务进度的世界 UUID，
  按 `<root_dir>/<world_id>/` 绑定文件、编译和写锁。同世界管理员共享，身份缺失时不挂载；
  `lock_lease_seconds`（默认 300）控制写锁租约；`max_read_lines` /
  `max_read_chars` / `max_list_results` / `max_search_results` 透传给 `FileSystem`。文件工具
  只对管理员可见（`dev_mode` 或 `auth.admins`），`write_file` / `edit_file` /
  `create_directory` 未持锁时返回 `ToolFailed`。锁状态只在进程内，断线释放，重启清空。
- `agent.workspace.export`：管理员工作区导出，默认 `enabled=false`。关闭时
  `export_workspace` 强制并入 disabled（优先于 `enabled_tools`），不构造 exporter、不建
  产物目录、也不校验模板；`enabled=true` 要求 `agent.workspace.enabled=true`，否则启动失败。
  `template_dir`（默认 `config/templates/addon`，必须含 `runtime/` 与 `dev/`）、
  `output_dir`（默认 `data/exports`）、`server_id`（默认 `default`，产物落在
  `<output_dir>/<server_id>/<world_id>/`）、`entry`（默认 `src/main.ts`，必须是工作区内相对路径）、
  `esbuild_path`（默认按 PATH 查找）、`compile_timeout_seconds`、`max_export_bytes`、
  `keep_exports`、`include_pack_icon`、`script_eval`、`pack_name_prefix` 控制导出。`runtime`
  模式找不到 esbuild 返回 `ESBUILD_MISSING` 且不产出目录；`dev` 模式照常导出源码，并在
  `export_meta.json` 写 `compile.status="unavailable"` 与 warning。工具可传 `name` /
  `description`：规范化（去首尾空白、折叠换行/制表/控制字符与连续空白）后写入 manifest
  展示字段，`name` 上限 48 字符、`description` 上限 200 字符，超长返回 `INVALID_PARAMS`，
  留空分别回落到包名与默认描述；目录名与 `pack_name` 不变。`@minecraft/*` 版本优先取工作区
  `package.json`（去 `^` / `~` / `>=` 前缀）并由 `node_modules/<module>/package.json` 覆盖，
  否则回落到 `compat.json`；`min_engine_version` 始终来自 `compat.json`，且与产品 addon 的
  引擎基线一致（`tests/test_export_config.py` 有对齐断言）。两种模式的产物都是双包：
  `runtime` 为 `payload/behavior_packs/<pack>` + `payload/resource_packs/<pack>`，
  `dev` 为 `payload/<pack>/behavior_packs/<pack>` + `payload/<pack>/resource_packs/<pack>`；
  行为包的 `dependencies` 含 `@minecraft/*` 模块与资源包 header uuid，资源包反向依赖行为包
  header uuid，导出时校验双向 uuid 对得上。导出全程持有工作区
  写锁，失败不留下半成品目录；编译产物落在 `<workspace>/build/<compile_hash>/main.js`，
  同一工作区的 `runtime` / `dev` 导出复用该缓存，运行时执行通道不读取它。`SIZE_EXCEEDED`
  时若本次是新编译会删除刚写的缓存，命中既有缓存则保留；审计复用
  `agent.dynamic_js.audit_file`，只记录路径、体积与 compile hash。
- `providers.<name>.vendor`：仅 `deepseek`，且只能用于 OpenAI 兼容协议。
- `minecraft.command_tree`：层级命令树，节点 key 是稳定 ID，匹配只用 `aliases`；节点可带
  `type` / `children`。支持的 `type` 由 `config/settings.py` 的 `SUPPORTED_COMMAND_TYPES`
  限定，其他类型编译期告警并跳过。
- `minecraft.chat_mentions`：聊天提及标记，默认 `["@ai", "＠ai"]`，大小写不敏感。
- `storage.conversations_dir`：JSONL 会话根目录（默认 `data/conversations_v2`）；
  `storage.tokens_file`：按玩家索引的 JWT 文件（默认 `data/tokens.json`，格式
  `{"version": 2, "players": {...}}`）；`storage.broadcast_file`：广播策略文件（默认
  `data/broadcast.json`，形状 `{"all": bool, "players": [...]}`，临时文件 + `os.replace`）。
- `auth.admins`：管理员玩家名列表，默认 `[]`；启动时去空白、拒绝空项、按 `casefold`
  去重，匹配同样大小写不敏感，存储保留配置中的原文。`dev_mode` 下所有玩家都是管理员。
- 旧的扁平 `minecraft.commands` 形态不再接受；启动错误会提示改用 `command_tree`。

JSON 字符串可用 `${VAR}` 引用 `.env` 或进程环境变量；缺失或空值会导致启动失败并显示
JSON 路径和变量名。唯一例外是 `providers.<name>.api_key`：整串为 `${VAR}` 且该变量为空
或缺失时只把该实例的 `api_key` 置为 `None` 并记录到 `providers.missing_api_keys()`，
`serve` / `info` / `test-provider` 给出警告与提示，不阻塞启动（填好任意一个即用）。
旧版扁平 provider 配置（`deepseek_api_key` 等）不再接受。旧
`tokens.json` 的 `{uuid, token}` 列表格式会被忽略，升级后需要重新 `#登录` 一次。

## Development Workflow (Git)

完整协作约定见 `AGENTS.md`。在本仓库写代码时必须遵守：

### 分支模型

```
feature/* / fix/* / refactor/*  →  dev  →  master
                                      ↘ beta（仅用于独立实验产物）
```

1. `master` 是稳定发布线，`dev` 是日常集成线；发布只从已验证的 `dev` 合入 `master`。
2. 错别字、少量文档整理、简单配置调整等低风险小改动可直接提交到 `dev`，提交前运行相关检查。
3. 新功能、非简单 bug 修复和跨模块改动从最新 `dev` 创建主题分支：
   `git fetch origin && git switch -c <type>/<name> origin/dev`，完成后合入 `dev`。
   合并时默认使用 `--no-ff` 保留分支拓扑。
4. 实现、测试和配套文档属于同一主题时放在同一分支 / PR。
5. 新功能分支统一使用 `feature/*`，不使用 `feat/*`；`feat` 仅用于提交类型。
   其他允许的分支类型为 `fix/*`、`refactor/*`、`test/*`、`chore/*`。
6. 合并完成后及时删除主题分支。

### 分支命名

格式：`<type>/<short-kebab-desc>`（英文小写 kebab-case）。提交信息遵循 Conventional Commits
（如 `feat(chat): ...`、`fix(agent): ...`）。推送 / 开 PR 时主题分支目标默认是 **`dev`**，
发布 PR 才指向 `master`。

## MCBEWS/2 发布与 smoke gate

SDK 是独立仓库。发布顺序：先验证 SDK wheel（PyPI artifact、manifest、wheel-installed
contract），再合并/发布 Host 与产品 Addon。本仓库不自动 push、tag 或上传 PyPI。

真实 MCBE smoke 必须检查：`READY_V2` 后业务才执行、事件 `sender` 与 ScriptEvent
source 可信、两名玩家各自的认证与 `AI` / `@ai` 聊天、`AI 对话 list/new/resume <数字>`
与每次连接的新空会话、CJK/emoji 与 461 字节预算、长 session 响应单帧或结构化超限错误、
断线后 pending/task cleanup、旧 Addon/无 Addon 被拒绝。重连后第一条消息应自动恢复登录。
自动化测试不等于实机通过；未验证项必须如实标注"未实机验证"。

## Minecraft Connection

```
/wsserver <服务器IP>:8080
#登录 123456
AI 你好
@ai 你好
AI 对话 list
AI 对话 resume 2
```
