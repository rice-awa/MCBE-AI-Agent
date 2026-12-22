# 开发指南

面向本仓库开发者的指南。协作与 Git 规范见 [`AGENTS.md`](../../AGENTS.md)。

## 环境准备

- Python 3.11+，建议使用虚拟环境
- 依赖安装：`pip install -r requirements.txt`
- [requirements.txt](../../requirements.txt) 中的 `pydantic-ai` 与 `pydantic-ai-harness` 要配套升级。
  Harness 提供上下文压缩、系统提醒、技能加载和工作区文件工具。许可见 [NOTICE](../../NOTICE)。
- 升级 `mcbe-ws-sdk` 时只改 `requirements.txt` 的固定版本。先确认对应的 SDK 标签和 wheel 已发布，
  再按[构建指南](../build-addon.md)检出同版源码。CI、发布构建和 wheel 契约检查共用这个版本。
- 配置初始化：`python cli.py init`（生成 `config.json` 与 `.env`，均不入库）

常用命令：

```bash
python cli.py init                     # 初始化配置
python cli.py info                     # 查看 provider 实例与摘要
python cli.py test-provider main       # 用一次真实请求测试 provider
python cli.py serve                    # 启动 Host + Agent
pytest                                 # 运行测试
ruff check .                           # 静态检查（以仓库配置为准）
```

## 架构速览

```text
原生聊天 / DDUI（产品 Addon，MCBEWS/2）
        ↕ mcbews:packet_v2 / stream/1
Host Gateway（McbeServer + server.v2 + hook/sink/auth）
        ↕ 宿主业务方法（聊天、会话、文本流、快照）
AgentApplication（每玩家队列、ensure_session、取消、JSONL 历史）
        ↕
Agent 内核（Pydantic AI Agent + 四协议 Model registry + 摘要式压缩 / 上下文裁剪 + 工具注册）
        ↕
SnapshotGateway → server.v2.request("get_player_snapshot")
```

- Gateway 只管连接、身份、认证、路由、交付和分片，不直接改历史。
- 认证按玩家隔离；命令与 `host.*` 业务共用
  [`services/gateway/auth.py`](../../services/gateway/auth.py) 的 `ensure_authenticated`。
- 会话由 `AgentApplication` 拥有：每次新连接从空 active 会话开始，第一次交互才创建会话，
  成功轮次追加到 JSONL。
- Agent 不导入 SDK DTO、DDUI 类型或分片逻辑。
- 线协议只有 MCBEWS/2；不保留 V1 双栈、V1 fallback 或旧 Addon 兼容。

## 目录速览

| 路径 | 职责 |
|------|------|
| `cli.py` | 应用入口；组装 `HostGatewayServer` + `AgentApplication` |
| `config/settings.py` | `config.json` 加载、`command_tree` / `chat_mentions`、provider 实例、Agent/流控/存储/Logfire 配置 |
| `config/observability.py` | Logfire 初始化、审计接入与 instrumentation（Pydantic AI / httpx / 日志） |
| `core/session.py` | 连接 / 玩家运行时标识；认证与 active 会话挂在玩家上 |
| `services/gateway/` | MCBEWS/2 适配：server / hook / business / delivery / auth / session store |
| `services/gateway/settings_map.py` | `compile_command_tree`：把层级命令树编译成 SDK `CommandRegistry` 的扁平表 |
| `services/gateway/command_handlers.py` | 游戏内命令动作、帮助输出、会话、模型切换与广播管理 |
| `services/gateway/broadcast.py` | 广播策略持久化、`BroadcastSink` 包装器与管理员判定 |
| `services/agent/` | Model registry、摘要式压缩 / 上下文裁剪、Agent 内核、AgentApplication |
| `services/agent/compaction.py` | 摘要式上下文压缩：惰性触发、尾部轮次保留、摘要落盘与失败降级 |
| `services/agent/reminders.py` | `<system-reminder>` 注入通道：去重 / 优先级 / 预算、渲染与持久化前剔除 |
| `services/agent/error_feedback.py` | 上一轮失败/取消/超时的终态缓存与 `volatile` 提醒渲染 |
| `services/agent/steering.py` | 回合中途消息：`SteerInbox` 与注入当前 run 的 `SteeringCapability` |
| `services/gateway/broadcast.py` | AI 消息广播：策略持久化与 `BroadcastSink` sink 包装 |
| `services/agent/tools/` | 工具定义（`deps` / `world` / `command` / `wiki`）与 `manager.py` 的 `ToolManager` 注册表 |
| `services/agent/prompts.py` | 加载 `agent.system_prompt_file` 指定的单个文件；启动时读取一次 |
| `services/agent/history.py` | JSONL 会话存储：meta 头、轮次追加、数字 ID、列表与历史读取 |
| `prompts/system.md` | 系统提示词单文件（启动时读取一次，不热重载） |
| `services/auth/jwt_handler.py` | 按玩家名签发 / 校验 / 持久化 / 滑动续期 JWT |
| `MCBE-AI-Agent-addon/` | Minecraft 行为包 + 资源包（含 DDUI，构建见其 README） |
| `tools/audit_viewer.py` | 本地审计平台启动入口：轨迹界面、请求详情与 SSE |
| `tools/audit/trajectory.py` | 纯函数：请求 + span + 消息 → 有序轨迹步骤 |
| `data/conversations_v2/` | 按玩家分目录的 `.jsonl` 会话（不入库） |
| `data/tokens.json` | 按玩家索引的 JWT 持久化文件（不入库） |
| `docs/` | 使用与部署指南（Termux、审计平台） |
| `docs/dev/` | 开发文档：开发指南、工具迁移、评审记录、冒烟提示词 |

## 聊天触发与命令树

游戏内命令由 `settings.minecraft.command_tree` 驱动，而不是旧的扁平 `commands` 字典：

- 节点 key 是稳定 ID，不参与匹配；匹配只使用 `aliases`。
- 节点可以带 `type`（动作叶）、`children`（命名空间），或两者都有。
- `config/settings.py` 的 `SUPPORTED_COMMAND_TYPES` 是支持白名单；不在白名单的节点会在
  编译期告警并跳过。
- [`services/gateway/settings_map.py`](../../services/gateway/settings_map.py) 的
  `compile_command_tree` 递归展开 `根别名 × 子别名 × …`，按深度和 token 长度从深到长排序
  后写入扁平表；重复前缀会让启动失败，避免静默覆盖。
- 排序是硬约束：SDK `CommandRegistry` 按插入顺序返回第一个命中，`AI 对话` 必须排在
  `AI 对话 new` 之后，否则子命令永远无法命中。

`HostConnectionHook._dispatch` 的分发顺序：

1. 消息包含 `minecraft.chat_mentions` 中的标记（默认 `@ai` / `＠ai`，大小写不敏感）时，
   先去标记、再剥离最长聊天前缀，剩余内容作为聊天提交；结果为空时回复用法。
2. 否则按命令树解析；`login` 是唯一未认证也可执行的动作。
3. 既无提及也无命令的普通聊天不会触发 Agent，只会执行登录恢复。

`@ai` 优先于命令：`@ai AI 对话 list` 是聊天内容 `对话 list`，不会执行会话命令。
默认命令面是 `#登录`、`AI`（`聊天` / `对话` 子节点）、`切换模型`、`#stop`、`#广播`、`帮助`。

新增命令时：

1. 在 `config.example.json` 的 `command_tree` 和 `_default_command_tree()` 中同步节点；
2. 在 `SUPPORTED_COMMAND_TYPES` 中加入新的 `type`；
3. 在 `HostCommandHandlers.handle_command` 中分派并实现动作；
4. 补相邻测试（编译、别名、冲突、权限）。

## 广播

- `services/gateway/broadcast.py` 的 `BroadcastPolicy` 持有全局策略并负责落盘；启动时由
  `HostGatewayServer` 加载一次，文件缺失或损坏回落默认关闭并记 warning，不阻止 `serve`。
- 游戏内聊天与 DDUI 两条路径在构建 sink 时按 `policy.mode_for(player)` 决定是否包
  `BroadcastSink`；判定只做一次，轮次中途改策略下一轮生效。
- `BroadcastSink` 转发所有事件给内层 `TextDelivery`，只在 `RunCompleted` 时通过请求者连接的
  SDK delivery 向 `@a` 发两条 tellraw（提问与回答）。异常吞掉并记 `broadcast_failed`；
  成功记 `broadcast_sent`。
- `reset()` 转发给内层 `reset`（存在时），并在复用 sink 重排下一轮时停止广播，避免旧提问
  配新回答。
- 管理命令 `#广播` 用 `is_admin(settings, player_name)` 鉴权；`#广播 玩家 <名字> on` 对已存在
  玩家保持幂等，存储保留管理员输入的原始大小写。
- **未实机验证**：`tellraw @a` 在真实 MCBE 服务器上的覆盖范围、请求者副本行为与长回答分片
  尚未实机验证。

## 登录与认证

认证状态属于玩家，不属于 WebSocket 连接：

- [`core/session.py`](../../core/session.py) 的 `PlayerRuntime.authenticated` 记录当前连接的
  玩家认证；`ConnectionRuntime` 不再持有 `authenticated`。
- `#登录 <密码>` 成功后设置 `runtime.authenticated = True`，签发绑定 `sub=player_name`
  的 JWT，并通过 `JWTHandler.remember` 写入 `storage.tokens_file`。
- token 文件格式是 `{"version": 2, "players": {"<玩家名>": {"token": "...", "updated_at": "..."}}}`；
  旧的 `{uuid, token}` 列表格式会告警并视为空，不做迁移。
- `ensure_authenticated` 的顺序是：已认证 → `dev_mode` 自动认证 → 该玩家名存在且未过期的
  token（自动认证并滑动续期）→ 要求登录。
- 每个玩家的第一条消息（命令或聊天）都会走登录恢复，因此重连后不需要重新输入密码。
- 已登录时 `#登录` 只提示「你已登录，无需重复登录」，不重新签发 token。
- 玩家在线期间，连接钩子的后台任务按 `jwt_expiration` 自适应周期检查：持久化 token
  剩余寿命不足一半（至少 30 秒）时换发新 token，避免长时间在线后重连被要求重新登录。
- 新的 `host.*` 业务入口必须调用同一个 `ensure_authenticated`，不要按连接判断认证。

## 会话与存储

会话生命周期由 `AgentApplication` 与 `ConversationStore` 共同管理：

- 新连接不继承 `"default"`；`active_conversation_id` 初始为空，玩家第一次交互时才
  `ensure_session` 创建新会话。
- 会话动作只保留 `list` / `new` / `clear` / `resume` / `history`：
  - `new` 与 `clear` 都创建新的空 active 会话，旧会话保留；
  - `resume <数字>` 按该玩家的数字 ID 切换；
  - `history` 返回当前/指定会话最近若干轮的 user/assistant 文本，供 DDUI 同步。
- 数字 ID 按玩家独立分配，从 `1` 开始、只增不复用；分配在存储层串行化。
- 客户端（DDUI）传入的 `conversation_id` 不是聊天归属的权威来源；宿主使用当前 active
  会话，只有显式 `resume` 才改变它。
- 会话切换（聊天命令或 DDUI 请求）都会发布 `session.changed`。

磁盘格式是每会话一个 JSONL：

```text
<storage.conversations_dir>/<safe_player>/<safe_conversation_id>.jsonl
```

第一行是会话头：

```json
{"kind":"meta","version":1,"player_name":"Alice","conversation_id":"c-1a2b3c4d","numeric_id":1,"title":"你好","created_at":"...","updated_at":"..."}
```

每个成功轮次追加一行：

```json
{"kind":"turn","version":1,"run_id":"...","timestamp":"...","user":"你好","assistant":"你好！","usage":{"i":12,"o":8},"messages":[...]}
```

- 只有 `outcome.success` 时追加；失败、超时、取消不写 JSONL，也不修改下一次成功轮次使用
  的上下文。
- 加载时跳过损坏或半截行，按顺序拼接 `turn.messages`；确定性裁剪只在内存 / prompt 中执行。
  压缩摘要以 `summary` 行追加，详见下文「上下文压缩」。
- 旧的 `data/conversations_v2/**/*.json` 不读取、不迁移。

## 上下文压缩（摘要式 compaction）

长会话不再直接丢弃最旧的历史：超出压缩阈值时，用 LLM 把最旧的整轮摘要成一条紧凑记录，
并按比例保留一段逐字尾部。实现位于 `services/agent/compaction.py`，只使用
`pydantic_ai_harness.compaction` 的公开导出（`SummarizingCompaction` / `compact_now`），
摘要载体是 core 的 `CompactionPart`，不新增自定义消息类型。

配置（`config.json` → `agent`）：

```jsonc
"compaction": {
  "enabled": true,                 // 默认开启；关闭时历史原样送入模型
  "notify_in_game": true,          // 开始 / 失败时游戏内灰色 tellraw
  "summary_max_tokens": 1200,      // 摘要正文上限（estimate_text_tokens 口径）
  "timeout_seconds": 30.0,         // 摘要调用超时
  "provider": null,                // null = 本轮 provider 实例；可填任意已配置实例名
  "trigger_tokens": null,          // 绝对 token 阈值；与 trigger_ratio 互斥
  "trigger_ratio": null,           // 阈值占 context_window 的比例；与 trigger_tokens 互斥
  "keep_ratio": 0.5                // 压缩后保留的逐字尾部占阈值的比例，必须 < 1
}
```

- **阈值**：`threshold = min(配置值, budget)`，配置值是 `trigger_tokens`、
  `floor(context_window × trigger_ratio)` 或 `budget`（两者都为 `null` 时）。与预算取
  `min` 是硬约束：只允许提前压缩，不允许越过真实窗口。
- **惰性触发**：仅当载入历史（含已有摘要）估算 token 超过阈值时才压缩；未超阈值时零额外
  LLM 调用。
- **保留尾部**：`keep_tokens = max(1, floor(threshold × keep_ratio) - summary_max_tokens)`，
  压缩后总量约为 `threshold × keep_ratio`，严格小于阈值，保证下一轮不会立刻再次触发。
  harness 的 `find_token_cutoff` 保证工具调用/结果配对完整；尾部可以从中途消息开始，
  不强制对齐用户轮次。
- **失败处理**：摘要失败 / 超时时本轮在内存内按硬预算（含提醒文本）做一次紧急裁剪，
  本轮照常运行，不会变成 `LLM_ERROR` / `TIMEOUT`；游戏内提示「会话压缩失败，本轮已回退为
  紧急裁剪」。策略原样返回（没有可折叠内容）记为 `skipped`，不提示、不审计为失败。
  `#stop` 或断线取消会中断压缩，不写摘要行、不改变历史，按现有取消语义终止本轮。
- **增量摘要**：已有摘要 + 本次新折叠的轮次生成新摘要；摘要正文超过
  `summary_max_tokens` 时截断，但保留 part 元数据，避免退化为全量摘要。
- **存储**：不改写、不删除任何已有 `turn` 行；成功后追加一行
  `{"kind":"summary","version":1,"messages":[...],"covered_messages":10,"kept_messages":12,"covered_turns":8,...}`。
  `load()` 应用最后一条 summary 行 = 摘要前缀 + `turn` 消息流中 `covered_messages` 之后的
  原文（旧行无该字段时回退为末 `kept_messages` 条）；`AI 对话 list` 轮次计数不变。
  摘要只在成功后写入，失败 / 超时 / 取消不写任何行。
- **并发写入**：`append_summary` 在存储锁内核对压缩前读取的原始有效历史。若另一连接已更新
  同一会话，丢弃旧摘要，用本轮权限重新处理最新历史，计入提醒和故障预留后按整轮裁剪请求副本。
- **审计**：产生 `step.compaction_started` / `step.compaction_finished` /
  `step.compaction_failed` 事件，轨迹新增 `compact` 步骤行（kind=`compact`，标签
  「压缩」）。审计关闭（`logfire.audit_db: null`）时一律 no-op。
- **未实机验证**：真实 MCBE 客户端下的压缩时长、`#stop` 打断与断线取消行为尚未实机验证；
  离线测试使用 `FunctionModel`，不请求真实付费 API。

## 上下文注入（system-reminder）

每轮组装请求时，可以按需向模型追加一段短文本，包在 `<system-reminder>` 里。入口唯一：
`services/agent/reminders.py` 的 `build_reminder_text(items, max_tokens=...)`。

- **条目**：`Reminder(key, text, priority, durability)`。按 `key` 去重（priority 高者胜，
  同 priority 取后出现者）；按 priority 降序累加，超出 `agent.reminder_max_tokens`
  （默认 2048）时丢弃低优先级条目，但始终保留最高优先级的一条。
- **注入位置**：`AgentApplication` 在最终裁剪前组装文本，写入 `AgentDeps.reminder_text`；
  `run_agent` 在 `RunBudget` 之后挂 `SystemReminders(dynamic_reminders=[budget.reminder])`，文本以 request-scoped part
  出现在本次 model request 尾部，不修改 instructions，也不进入下一轮请求。
- **一轮一次**：harness 的动态提醒回调对**每个** model request 都会调用（一次工具调用就会
  产生第二次请求）。本轮提醒属于回合级上下文，`AgentDeps.take_reminder()` 在第一次调用时
  取走文本并置位，后续请求返回 `None`，因此同一轮里不会重复注入。
- **请求级警告**：每次请求独立检查预算与工具连续失败次数。触发时通过
  `with_budget_warning` 追加到同一个 `<system-reminder>` 块；没有回合提醒时只发警告。
  警告不占回合条目配额。模型适配器可能另加 `<system>` 表达系统身份，原始请求保留该结构。
- **volatile / durable**：`volatile` 只本轮可见；`durable` 以结构化条目
  （`key` / `text` / `priority`）写入 `turn` 行的可选 `reminders` 字段，下一轮重新组装。
  渲染后的 `<system-reminder>` 文本、`ReminderPart` / `GeneratedReminderPart` 都不进入
  JSONL 的 `messages`；`run_agent` 在返回 `RunOutcome.messages` 前调用
  `strip_reminder_parts()` 兜底。
- **预算**：提醒文本通过紧急裁剪的 `reserve_text=...` 计入硬预算（压缩阈值口径不含
  提醒），使用与 `token_budget()` 相同的 `estimate_text_tokens` 口径，不引入 tokenizer
  依赖。
- **审计**：每次组装记录 `step.reminder`（`keys` / `chars` / `injected` / `preview`）；
  审计关闭时 no-op。
- **未实机验证**：`<system-reminder>` 在四个真实 provider 协议上的渲染与接受度、真实 MCBE
  客户端下的端到端注入与多轮压缩组合尚未实机验证；离线测试使用 `FunctionModel`。

## 上一轮错误反馈

失败 / 超时 / 取消的轮次不写 JSONL，模型在下一轮上下文里看不到这些结果。
`services/agent/error_feedback.py` 把每轮终态转成一条 `volatile` 提醒，由上面的注入通道
在本轮组装时带上，让模型知道上一轮发生了什么。

- **状态缓存**：`AgentApplication` 以 `(connection_id, player_name)` 为键保存
  `LastOutcome(kind, code, message)`，`kind` 为 `ok` / `failed` / `cancelled` / `timeout`。
  成功轮次记 `ok`；失败（含 `SESSION_ERROR`）、超时、`#stop` 取消分别记对应 kind。
- **一次性**：下一轮组装时若上轮非 `ok`，插入 `Reminder(key="prev_error",
  durability="volatile")` 并在取出时消费；随后再下一轮不再注入。成功轮次不注入。
- **渲染**：`上一轮对话被中断(#stop/CANCELLED)，未完成。` /
  `上一轮对话因超时(TIMEOUT)中断。` / `上一轮对话失败(<code>)：<message>。`。文案由通道
  统一包进 `<system-reminder>`。
- **不落盘**：提醒是 `volatile`，不写 `turn` 行、不进入 `messages`，也不计入
  `AI 对话 list` 的轮次；失败轮次仍不补写成成功历史。
- **保留范围**：只在同连接的玩家运行时内有效。断线重连会重置运行时，提醒随之丢失；
  跨重连或跨重启不做持久化（需要时另存独立文件，本实现未做）。`AI 对话 new/clear/resume`
  会先 `cancel_player` 并清理运行时，因此切换对话也会丢弃待注入的错误反馈——提醒不跨对话
  继续。
- **审计**：由通道产生 `step.reminder`，另记 `step.error_feedback`
  （`kind` / `code` / `message` / `injected`）说明来源终态；审计关闭时 no-op。注入的
  system 消息在轨迹里是独立的 `remind` 行（`<system-reminder>`，`visible=False` 的历史残留
  不画），不会被拼进 `user` 行。
- **未实机验证**：真实客户端下 `#stop` / 断线后重连的错误提醒表现尚未实机验证，离线测试
  使用 `FunctionModel`。
## 回合中途消息（steering / queue）

玩家在 Agent 执行途中再发一条消息时，默认以 `steer` 注入当前 run：实现位于
`services/agent/steering.py` 的 `SteerInbox` + `SteeringCapability`，在
`before_model_request` / `after_model_request` 两个钩子里取走消息并
`ctx.enqueue(..., priority="asap")`。消息出现在下一次 model request（通常是下一次工具调用
之后）；若在最后一条回复流式期间到达，会 redirect 出一次额外请求。steer 不创建新 task、
不改变 `response_id`、不递增 generation，消息随本轮 `new_messages()` 写入 JSONL `turn`。

配置（`config.json` → `agent`）：

```jsonc
"mid_turn": {
  "mode": "steer",        // steer | queue；queue 是旧行为：独立的一轮排在当前轮之后
  "notify_in_game": true  // steer 受理时发一条灰色 tellraw
}
```

- 只有当前轮仍接收补充、且玩家选择的实例与当前轮一致时，`submit` 才返回 `STEERED`。
  比较实例名而非模型 ID；未指定实例时按默认实例判断。切换实例、压缩历史或正在发送终态时，
  新问题作为独立轮次排队。
- 运行中、已排队的请求和未送达的补充共用 `agent.max_pending_per_player`，超限返回 `BUSY`。
- `#stop` / 断线丢弃未送达的补充。正常完成或失败时，残留补充由原实例续跑，排在后到的新问题之前。
  交出玩家锁前完成计划结算和工作区写锁释放，游戏端清理在锁外等待。
- `text.delta` 用于预览，`text.done` 只使用已写入历史的最终答复，不能拼接改口前的内容。
- 审计新增 `step.steered`（`enqueue_id`、`text_chars`），审计关闭时 no-op。
- **未实机验证**：真实 MCBE 客户端下「工具执行中再发一条」与「流式回复中再发一条」的
  端到端行为尚未实机验证；离线测试使用 `FunctionModel`。

## 添加新的 LLM Provider 实例

Provider 实例写在 `config.json` 的 `providers` 下，字段为
`protocol` / `model` / `api_key` / `base_url` / `timeout` / `context_window` /
`thinking`。实例的 `thinking` 省略或为 `null` 时继承 `agent.thinking`，显式 `false` 请求关闭。
`Settings.thinking_for(name)` 是统一解析入口，供 CLI 和 `ModelRegistry.model_settings` 共用。

OpenAI 兼容协议按模型 ID 选择适配器，不按实例名或 `base_url` 猜测。标准 DeepSeek ID 用
`DeepSeekProvider`，带 `组织/模型` 前缀的自定义网关模型用 `OpenAICompatibleProvider`，
由 Pydantic AI 处理模型能力和思考回传。旧 `vendor` 仅支持 OpenAI 兼容协议的 `deepseek`，优先于自动选择。旧 `profile` 字段不再接受。

`protocol` 只接受：

- `openai-chat-completions`
- `openai-responses`
- `anthropic-messages`
- `google-generate-content`

实例名只是身份；第三方服务通过 `base_url` 与所选协议接入。`services/agent/providers.py`
的 `ModelRegistry` 显式构造 Model 与 Provider，不使用实例名拼 `vendor:model` 字符串。
原生 Ollama 已删除；需要 Ollama 时按 OpenAI 兼容协议显式配置。

## 添加一个只读世界能力

1. 产品 Addon 用 `registerCapability("method.name", handler)` 注册；
2. Host 在对应业务层通过 `server.v2.request(connection_id, "method.name", params)` 调用；
3. 在 `services/agent/tools/` 包内新增或扩展工具模块，把结构化结果交给模型；
4. 在 `services/agent/tools/manager.py` 的 `TOOL_REGISTRY` 登记一行（`ToolSpec.name`
   必须等于工具函数的 `__name__`）；`build_agent` 从 `ToolManager` 取工具，不需要改
   `agent_core.py`；
5. 工具必须区分「不可用 / 未执行 / 失败 / 结果未知」，不要返回预格式化字符串；
6. 需要默认关闭时把工具名写进 `agent.disabled_tools`；`agent.enabled_tools` 存在时以它
   为准。两者都只在配置期生效，改完重启。

写入或高权限能力需要先设计审批、超时、失败与回退语义，再接入工具层。

## 审计

本地审计由 `config/observability.py` 接入，数据写入 `logfire.audit_db`（默认
`data/audit.sqlite3`）。审计仍以「一轮 Agent run = 一条 request = 一个 trace」为粒度；
`tools/audit/trajectory.py` 在其上纯函数拼出有序轨迹步骤（`user` / `model` / `think` /
`tool` / `sub` / `answer` / `error` / `compact`），前端按 `(player, conversation)` 聚合
会话、按轮次展示账本，并在右侧抽屉里查看单步详情。工具调用与正文增量以步骤级事件
（`record_step_event`）在 span 结束前就通过 SSE 推出；摘要式压缩另发
`step.compaction_started` / `step.compaction_finished` / `step.compaction_failed`，并在
轨迹中生成 `compact` 步骤。失败轮次会记录错误码、错误消息和已流出的部分输出，取消统一
落 `CANCELLED`。

数据模型、HTTP API、前端结构与测试说明见
[`docs/audit-platform.md`](../audit-platform.md)；启动方式：

```bash
python cli.py serve --audit          # Host + 审计前端
python tools/audit_viewer.py         # 单独启动查看器
```

## 测试

- 离线确定性测试使用 `FunctionModel`；不要请求真实付费 API。
- Gateway / 会话 / 认证测试使用 fake sink、fake registry、临时历史目录和临时 token 文件。
- 审计测试覆盖 SQLite 写入、会话聚合 API、SSE 续传、步骤事件、轨迹拼装与前端静态页；
  不启动真实 MCBE。前端另有 `cd tools/audit/web && pnpm typecheck && pnpm build`，CI
  （`ci-audit-web.yml`）还会校验提交的 `static/index.html` 与源码构建一致；Python 侧由
  `ci-python.yml` 跑 `ruff check` 与 `pytest`。
- 真实 MCBE 验证必须在目标世界单独进行。自动化测试不等于实机通过，未验证项要如实标注。
- 涉及 Addon 时，在 `MCBE-AI-Agent-addon/` 运行 `pnpm test`、`pnpm protocol:check`、
  `pnpm build`；实机冒烟脚本见 [`tools/smoke/README.md`](../../tools/smoke/README.md)。
