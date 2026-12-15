# 仓库协作指南

本文件面向在本仓库工作的 AI / coding agents。交流、说明和文档默认使用中文。

## 必读入口

- [架构与会话边界](#架构)、[Agent 约束](#agent-约束)、[关键文件](#关键文件)、[配置约定](#配置约定)。
- [开发指南](docs/dev/development.md) · [构建 Addon](docs/build-addon.md) · [发布与实机验收](#发布与实机验收)。
- `config.example.json` / `.env.example`：配置字段来源；普通配置放 `config.json`，密钥和密码放 `.env`。

## 工作原则

- 优先做小而完整的改动，避免无关重构和过度抽象。
- 修改玩家会话、聊天、上下文、模型切换或下行消息路径时，必须显式传递当前事件的 `player_name` / `sender`；不要用 SDK `ConnectionState.player_name` 做业务判断。
- 新增或修改下行长文本发送路径时，必须走 `services/gateway/delivery.py` 或 SDK delivery（`McbeOutboundDelivery`），不要在调用点重复实现分片。
- 线协议只有 MCBEWS/2；不要引入 MCBEWS/1 双栈、V1 fallback 或旧 Addon 兼容分支。
- 不修改已安装的 `mcbe-ws-sdk` 源码；SDK 契约不足时在独立 SDK 仓库形成变更并发布，主仓库只消费公开 API。
- 查询文档和资料优先使用 `context7`（库/框架官方文档与代码示例）和 `firecrawl`（网页内容与搜索）。
- 不提交 `.env`、`config.json`、日志、密钥或其他本地敏感文件。

## 任务进度核对

- 每完成一项，就把对应任务文档里的 `[ ]` 改成 `[x]`：`prd.md` 的 Acceptance Criteria、
  `implement.md` 的批次清单，以及 `design.md` 里列出的执行项。
- 勾选只代表“已落地并验证”；未实机验证、降级处理或主动放弃的项保留 `[ ]`，并在同一条
  后面注明原因，不要靠口头说明。
- `task.json` 的 `status` / `completedAt` 只在验收项真正完成时更新；规划、归档动作本身
  不算完成。

## 开发规范（Git 工作流）

仓库只维护两个长期主线：

- `master`：稳定发布线，只接收已经在 `dev` 验证过的内容，并在发布时打 tag。
- `dev`：日常集成线，也是功能 / 修复 PR 的默认目标。

整体流向：

```
feature/* / fix/* / refactor/*  →  dev  →  master
                                      ↘
                                      beta（仅用于独立实验产物）
```

### 变更路径

1. **小而低风险的改动**可以直接提交到 `dev`，例如错别字、少量文档整理、简单配置调整或不影响行为的测试补充。提交前仍需运行相关检查，并确认 `dev` 工作树已同步。
2. **新功能、非简单 bug 修复、协议 / 架构 / 多模块改动**从最新 `dev` 创建主题分支：
   `git fetch origin && git switch -c <type>/<name> origin/dev`。
3. 主题分支完成自测后合入 `dev`，默认使用 `git merge --no-ff` 保留分支拓扑。同一主题的实现、测试和文档应放在同一个分支 / PR 中，不要为配套文档另开分支。
4. 普通文档改动不再默认创建 `docs/*` 分支：小改动直接进 `dev`，与功能或修复相关的文档跟随对应主题分支；只有需要单独评审的大型文档工程才例外开分支。
5. 只有经过 `dev` 验证的内容才能从 `dev` 合入 `master`；功能 / 修复分支不得直接合入 `master`。
6. `master` 和 `dev` 不提交无关的临时调试内容；紧急生产修复如必须从 `master` 拉出，合入后要立即把同一修复同步回 `dev`。

### 分支命名

格式统一为 `<type>/<short-kebab-desc>`，使用英文小写和 kebab-case：

| type | 用途 | 示例 |
|------|------|------|
| `feature/` | 新功能 | `feature/ddui-chat-panel` |
| `fix/` | bug 修复 | `fix/request-timeout` |
| `refactor/` | 重构（行为不变） | `refactor/agent-conversation` |
| `test/` | 仅测试 | `test/agent-worker-isolation` |
| `chore/` | 构建、依赖、杂项 | `chore/update-vitest` |
| `worktree/` | 临时 worktree 隔离（不作为长期协作分支） | `worktree/agent-audit` |

规则：

- 新功能只使用 `feature/`，不再使用 `feat/`；`feat` 仅作为 Conventional Commits 的提交类型。
- 普通配套文档不使用 `docs/` 分支，随对应 `feature/` / `fix/` 分支提交。
- 一个分支只处理一个主题；分支名要能说明意图，避免 `tmp`、`wip`、`fix-1`、日期堆砌或纯中文路径名。
- 主题分支合入后及时删除本地和远端分支；不要从已合并的旧分支继续开发。

### 提交信息

遵循 Conventional Commits；提交类型按提交内容选择，不要求与分支前缀完全一致。配套文档可以使用 `docs(...)`，但应留在对应的功能 / 修复分支中，例如：

```
feat(chat): 支持 @AI 触发与连续对话
fix(agent): 提高 tool_calls_limit 默认值
docs(agents): 补充 dev → master 合并规范
```

## 常用命令

```bash
python cli.py init                     # 从示例生成 config.json 与 .env
python cli.py info                     # 查看 provider 实例、配置摘要、压缩开关与启用/未启用工具
python cli.py test-provider <name>     # 用一次真实请求测试 provider
python cli.py serve [--dev] [--audit]  # 启动 Host + Agent（--audit 同时开审计前端）
pytest                                 # 运行离线测试
(cd MCBE-AI-Agent-addon && pnpm test)    # Addon 测试
(cd MCBE-AI-Agent-addon && pnpm build)   # Addon 构建（含 protocol:check）
```

## 代码与测试

- Python 3.11+，4 空格缩进；模块/变量用 `snake_case`，类用 `PascalCase`，常量用 `UPPER_CASE`。
- 预期使用 `pytest` + `pytest-asyncio`；新增功能或修复 bug 时补充相邻测试。
- 如果测试无法运行，交付说明中写明失败命令、关键错误和影响范围。
- 格式与静态检查以仓库配置为准（如 `ruff`、`mypy`），不要新增未配置的工具链。

## Git 与工作树

- 不要提交或覆盖用户未明确要求处理的改动。
- 小改动直达 `dev` 时，先执行 `git switch dev && git pull --ff-only origin dev`；较大功能或修复优先使用已被忽略的 `.worktrees/` 隔离开发。
- 使用 worktree 时，分支仍按上文命名并从最新 `dev` 拉出；提交、合并或移除 worktree 前先检查 `git status --short` 和 `git worktree list`。
- 推送 / 开 PR 前确认目标分支：主题分支指向 `dev`，发布 PR 指向 `master`。
- 合并完成后检查对应远端分支是否仍存在，及时清理已合并分支。

## 基岩版方块 ID（易错，写提示词 / 文档 / 测试 / addon mock 时适用）

- 基岩版没有 `minecraft:oak_door` / `minecraft:oak_trapdoor`，那是 Java 版 ID。橡木门与橡木活板门沿用 1.13 之前的旧名：`minecraft:wooden_door`（Oak Door，ID 64）与 `minecraft:trapdoor`（Oak Trapdoor，ID 96）。
- 其他木种用现代名（`spruce_door`、`dark_oak_door` …）；`oak_planks` / `oak_log` / `oak_stairs` / `stone` 两版一致。
- 命令层与 Script API 层同样成立：`@minecraft/vanilla-data` 的 `MinecraftBlockTypes` 枚举里只有 `WoodenDoor` / `Trapdoor`，没有 `OakDoor` / `OakTrapdoor`。
- 门的状态名用 `minecraft:cardinal_direction`（north/south/east/west）、`upper_block_bit`、`open_bit`、`door_hinge_bit`；命令语法是 `["state":value]`，不是 Java 的 `[facing=south,half=lower]`。
- 只要出现 `oak_door` / `oak_trapdoor`，即为基岩版事实错误。

## 架构

MCBE AI Agent 是基于 Pydantic AI 的 Minecraft 基岩版聊天机器人服务器。
Python 依赖版本以 [requirements.txt](requirements.txt) 为准；SDK 源码检出与 wheel 验证共用其中的固定版本。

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
  真实编译执行；执行需同时启用工作区与动态 JS），以及默认关闭的管理员工作区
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
- 跨轮调度：`execute_js` 使用稳定 `deployment_id`，同玩家同 ID 成功注册才替换；
  查 `list_js_subscriptions` 的 `schedules` 核实运行，停用时指定 `target="schedule"`。
  不与持久事件部署混用。临时作业在轮次结束时清理。详见[动态 JS 指南](docs/dynamic-js.md)。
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
  截断，预算由 `agent.reminder_max_tokens`（默认 2048）控制。volatile 只本轮可见；durable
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

## 流控与分片

出站长文本由 SDK `McbeOutboundDelivery` 分片，避免 MCBE 拒绝超长 `commandRequest`。宿主侧
不要再手写 `commandLine` 分片。

`config.json` → `flow_control`：

- `command_line_byte_budget`（默认 461；项目实测兼容预算，不是官方 API 上限）
- `max_chunk_content_length`（默认 400）
- `chunk_sentence_mode`（默认 true）
- `chunk_delays.tellraw / scriptevent`

文本流（`stream/1`）的增量由 `services/gateway/delivery.py` 合并、按句/长度刷新，完成帧只发
一次 `text.done` 与 usage；失败发 `text.failed`。

## 关键文件

完整[目录速览](docs/dev/development.md#目录速览)见开发指南。排查问题时先找负责该状态的模块：

| 职责 | 入口 |
| --- | --- |
| 启动、配置、可观测性 | `cli.py`、`config/settings.py`、`config/observability.py` |
| 玩家身份、认证、路由、交付 | `core/session.py`、`services/gateway/` |
| 队列与取消、运行与配额、模型实例 | `services/agent/` 下的 `application.py`、`agent_core.py`、`providers.py` |
| 会话历史、压缩、提醒、错误反馈 | 同目录下的 `history.py`、`compaction.py`、`reminders.py`、`error_feedback.py` |
| 工具、MCP、技能、任务进度 | 同目录下的 `tools/manager.py`、`mcp.py`、`skills.py`、`progress/` |
| 脚本准入与预检、工作区写锁、导出 | 同目录下的 `dynamic_js/guards.py`、`preflight/`、`workspace_lock.py`、`export/` |
| 游戏端执行与界面 | `MCBE-AI-Agent-addon/`（行为包 + 资源包，引用同版 SDK 的 TS 源） |

## 模型提供商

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

## 游戏内命令

[命令清单](docs/commands.md)与别名以 `minecraft.command_tree` 为准。节点 key 是稳定 ID，
只用 `aliases` 匹配；`type` 必须在 `config/settings.py` 的 `SUPPORTED_COMMAND_TYPES` 中。
不恢复旧 `AGENT`、连续模式、会话存档动作或扁平 `minecraft.commands`。

`#stop` 的别名带 `#` 前缀：SDK 的命令解析是整词前缀匹配，裸 `stop` / `停止` 会把玩家
正常聊天里的这两个词当成命令吞掉。`stop` 走 `AgentApplication.request_stop`，与
`cancel_player` 不同——不递增 generation、不清 active 会话、不等待任务结束，所以被取消的
轮次仍会向自己的 sink 发终态、文本流能正常收尾。

`#广播` 同样带 `#` 前缀，是单个命令节点（`type="broadcast"`），子命令在
`HostCommandHandlers.handle_broadcast` 内解析。管理员 = `dev_mode` 或玩家名在
`auth.admins` 中（大小写不敏感）。广播只在成功轮次（`RunCompleted`，JSONL 已提交）后以
`@a` 额外发送提问与回答，best-effort，不影响请求者的回答、历史与终态；判定在 submit 时
做一次，轮次中途改策略下一轮生效。

## 配置约定

`python cli.py init` 从示例生成本地配置。新增字段同步更新示例、[配置表](docs/configuration.md)
和相邻配置测试。密钥只写变量名。

- `agent.run_timeout` / `agent.request_limit` / `agent.tool_calls_limit`：整轮时限默认
  `3600.0`（显式 `null` 关闭，其余预算仍生效）与每轮用量上限默认 `300` / `1000`。三者
  各自计数、各自归因，超时与超限的终态分别是 `TIMEOUT` / `IDLE_TIMEOUT` /
  `REQUEST_TIMEOUT` / `USAGE_LIMIT`，不得合并成 `LLM_ERROR`。显式旧值（如 `180.0`）
  继续生效，`python cli.py info` 的「单轮预算」行打印实际生效值。
- `agent.request_timeout` / `agent.idle_timeout` / `agent.agent_retries`：单次请求超时默认
  `300`（`providers.<name>.timeout` 显式配置时优先，默认 `null` 表示继承），空闲超时
  默认 `300`（只有流式增量与工具事件刷新，连接心跳不刷新），模型重试默认 `5`。
- `agent.context_output_reserve_tokens`：输出预留默认 `16384`，实际取
  `min(该值, context_window // 4)`。
- `agent.compaction.trigger_tokens` 与 `trigger_ratio` 互斥。关闭压缩仍应用已有摘要。
- `agent.mid_turn`：回合中途消息语义，默认 `{"mode": "steer", "notify_in_game": true}`。
  `steer` 时玩家在活跃 run 期间再发一条消息会注入当前 run 的下一次 model request（不创建
  新 task、不改变 `response_id`、不递增 generation）；`queue` 时作为独立的一轮排在当前轮
  之后。容量复用 `agent.max_pending_per_player`，超限返回 `BUSY`；`#stop` / 断线丢弃
  未送达消息，正常结束或失败则重排为下一轮。审计写 `step.steered`，`python cli.py info`
  打印当前模式。
- Wiki 失败返回 `unavailable`；MCP 每个 server 名唯一，HTTP 的 `url` 和 stdio 的 `command` 互斥。
  `python cli.py info` 会探测已启用的 MCP 服务。
- `enabled_tools: []` 表示不注册任何工具。动态 JS、工作区和导出各自的功能开关优先于工具白名单。
- `logging.enable_ws_diagnostics`：可选 MCBEWS/2 传输元数据诊断，写入
  `logging.files.websocket_diagnostics`；只记录帧阶段、类型、请求 ID 和字节数，不记录正文。
  与原始报文开关 `enable_ws_raw_log` 分离，排查结束后建议关闭。
- `agent.dynamic_js`：管理员动态 JS 执行，默认 `enabled=false`。关闭时动态 JS 工具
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
- `agent.workspace.export.enabled` 要求工作区开启。关闭时不构造 exporter、不创建目录、不校验模板。
  导出全程持写锁，失败不留半成品。产物双包须互相引用正确的 header UUID；展示名与描述
  不改变目录名。引擎基线取 `config/templates/addon/compat.json`，模块版本优先用工作区安装值。
  缺少 esbuild 时 `runtime` 返回 `ESBUILD_MISSING`，`dev` 仍导出源码并记录 warning。
  两种模式复用编译缓存，运行时执行通道不读取该缓存；超限仅清理本次新增项。审计只写路径、体积与编译哈希。
- `storage.conversations_dir`：JSONL 会话根目录（默认 `data/conversations_v2`）；
  `storage.tokens_file`：按玩家索引的 JWT 文件（默认 `data/tokens.json`，格式
  `{"version": 2, "players": {...}}`）；`storage.broadcast_file`：广播策略文件（默认
  `data/broadcast.json`，形状 `{"all": bool, "players": [...]}`，临时文件 + `os.replace`）。
- `auth.admins`：管理员玩家名列表，默认 `[]`；启动时去空白、拒绝空项、按 `casefold`
  去重，匹配同样大小写不敏感，存储保留配置中的原文。`dev_mode` 下所有玩家都是管理员。

JSON 字符串可用 `${VAR}` 引用 `.env` 或进程环境变量；缺失或空值会导致启动失败并显示
JSON 路径和变量名。唯一例外是 `providers.<name>.api_key`：整串为 `${VAR}` 且该变量为空
或缺失时只把该实例的 `api_key` 置为 `None` 并记录到 `providers.missing_api_keys()`，
`serve` / `info` / `test-provider` 给出警告与提示，不阻塞启动（填好任意一个即用）。
旧版扁平 provider 配置（`deepseek_api_key` 等）不再接受。旧
`tokens.json` 的 `{uuid, token}` 列表格式会被忽略，升级后需要重新 `#登录` 一次。

## 发布与实机验收

发布前更新 `_version.py`，运行 `bash scripts/sync-version.sh` 同步 Addon，再用 `bash scripts/sync-version.sh --check` 校验。

SDK 是独立仓库。发布顺序：先验证 SDK wheel（PyPI artifact、manifest、wheel-installed
contract），再合并/发布 Host 与产品 Addon。本仓库不自动 push、tag 或上传 PyPI。

真实 MCBE smoke 必须检查：`READY_V2` 后业务才执行、事件 `sender` 与 ScriptEvent
source 可信、两名玩家各自的认证与 `AI` / `@ai` 聊天、`AI 对话 list/new/resume <数字>`
与每次连接的新空会话、CJK/emoji 与 461 字节预算、长 session 响应单帧或结构化超限错误、
断线后 pending/task cleanup、旧 Addon/无 Addon 被拒绝。重连后第一条消息应自动恢复登录。
自动化测试不等于实机通过；未验证项必须如实标注"未实机验证"。

### 连接示例

```
/wsserver <服务器IP>:8080
#登录 123456
AI 你好
@ai 你好
AI 对话 list
AI 对话 resume 2
```

<!-- TRELLIS:START -->
# Trellis Instructions

These instructions are for AI assistants working in this project.

This project is managed by Trellis. The working knowledge you need lives under `.trellis/`:

- `.trellis/workflow.md` — development phases, when to create tasks, skill routing
- `.trellis/spec/` — package- and layer-scoped coding guidelines (read before writing code in a given layer)
- `.trellis/workspace/` — per-developer journals and session traces
- `.trellis/tasks/` — active and archived tasks (PRDs, research, jsonl context)

If a Trellis command is available on your platform (e.g. `/trellis:finish-work`, `/trellis:continue`), prefer it over manual steps. Not every platform exposes every command.

If you're using Codex or another agent-capable tool, additional project-scoped helpers may live in:
- `.agents/skills/` — reusable Trellis skills
- `.codex/agents/` — optional custom subagents

Managed by Trellis. Edits outside this block are preserved; edits inside may be overwritten by a future `trellis update`.

<!-- TRELLIS:END -->
