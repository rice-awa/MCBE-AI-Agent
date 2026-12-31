# 架构与会话

[模块目录](development.md#目录速览) · [运行时契约](../spec/backend/runtime-architecture.md) · [上下文与中断恢复](../spec/backend/context.md)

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
  已进入 Agent 的聊天按终态追加到 JSONL。
- Agent 不导入 SDK DTO、DDUI 类型或分片逻辑。
- 线协议只有 MCBEWS/2；不保留 V1 双栈、V1 fallback 或旧 Addon 兼容。

## 流控与分片

出站长文本由 SDK `McbeOutboundDelivery` 分片，避免 MCBE 拒绝超长 `commandRequest`。宿主侧
不要再手写 `commandLine` 分片。

`config.json` → `flow_control`：

- `command_line_byte_budget`（默认 400；项目实测兼容预算，不是官方 API 上限）
- `max_chunk_content_length`（默认 400）
- `chunk_sentence_mode`（默认 true）
- `chunk_delays.tellraw / scriptevent`

文本流（`stream/1`）的增量由 `services/gateway/delivery.py` 合并、按句/长度刷新，完成帧只发
一次 `text.done` 与 usage；失败发 `text.failed`。

## 聊天触发与命令分发

[游戏内命令](../../docs/commands.md)由 [Gateway 命令清单](../../services/gateway/commands/) 定义，随 Host 发布。
启动时从完整路径与五个简写生成 SDK `CommandRegistry` 的 12 个整词入口。
例如 `#resume 2` 和 `#session resume 2` 直接指向同一动作，不把简写重新拼成消息。

`READY_V2` 后过滤外部发送者，以连接 ID 和 `event.sender` 确定玩家，每条消息只走一个分支：

1. 先隔离登录凭据。只有 `#login` 免认证，密码原文可以含 `@ai`。旧登录词和误加提及的登录输入不执行、不交给模型；错误提示、日志与审计不得带入口令。
2. 再识别任意位置的 `@ai` 或 `＠ai`（大小写不敏感）。去掉首个提及，再剥离开头独立的 `AI`，剩余正文只用于聊天，不再解释为命令。
3. 无提及时按首词、固定子词和参数解析。独立的 `AI` 后都是正文；命令参数有误只提示用法。普通聊天只尝试恢复登录。
4. 登录以外共用 `ensure_authenticated`，管理员判定复用 `is_admin`。帮助按访问条件过滤，执行时重新检查。通过 Gateway 或 SDK delivery 向本人分片回复。

新增动作时，在 `build_commands` 中登记一次路径、说明、访问条件、处理函数、参数和可选简写。
参数解析与用法共用 `Arguments`，处理函数只接收校验后的值。不要在配置或处理函数中另设别名。
补测完整写法与简写的成功、错误和权限，覆盖重复路径、简写冲突与参数歧义的启动失败。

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
- 管理命令 `#broadcast global …` 用 `is_admin(settings, player_name)` 鉴权；`#broadcast global player <名字> on` 对已存在
  玩家保持幂等，存储保留管理员输入的原始大小写。
- **未实机验证**：`tellraw @a` 在真实 MCBE 服务器上的覆盖范围、请求者副本行为与长回答分片
  尚未实机验证。

## 登录与认证

认证状态属于玩家，不属于 WebSocket 连接：

- [`core/session.py`](../../core/session.py) 的 `PlayerRuntime.authenticated` 记录当前连接的
  玩家认证；`ConnectionRuntime` 不再持有 `authenticated`。
- `#login <密码>` 成功后设置 `runtime.authenticated = True`，签发绑定 `sub=player_name`
  的 JWT，并通过 `JWTHandler.remember` 写入 `storage.tokens_file`。
- token 文件格式是 `{"version": 2, "players": {"<玩家名>": {"token": "...", "updated_at": "..."}}}`；
  旧的 `{uuid, token}` 列表格式会告警并视为空，不做迁移。
- `ensure_authenticated` 的顺序是：已认证 → `dev_mode` 自动认证 → 该玩家名存在且未过期的
  token（自动认证并滑动续期）→ 要求登录。
- 每个玩家的第一条消息（命令或聊天）都会走登录恢复，因此重连后不需要重新输入密码。
- 已登录时 `#login` 只提示「你已登录，无需重复登录」，不重新签发 token。
- 玩家在线期间，连接钩子的后台任务按 `jwt_expiration` 自适应周期检查：持久化 token
  剩余寿命不足一半（至少 30 秒）时换发新 token，避免长时间在线后重连被要求重新登录。
- 新的 `host.*` 业务入口必须调用同一个 `ensure_authenticated`，不要按连接判断认证。

## 会话与存储

会话生命周期由 `AgentApplication` 与 `ConversationStore` 共同管理：

- 新连接不继承 `"default"`；`active_conversation_id` 初始为空，玩家第一次交互时才
  `ensure_session` 创建新会话。
- 结构化会话请求保留 `list` / `new` / `clear` / `resume` / `history`：
  - `new` 与 `clear` 都创建新的空 active 会话，旧会话保留；
  - `resume <数字>` 按该玩家的数字 ID 切换；
  - `history` 返回当前/指定会话最近若干轮的 user/assistant 文本，供 DDUI 同步。
- 数字 ID 按玩家独立分配，从 `1` 开始、只增不复用；分配在存储层串行化。
- 客户端（DDUI）传入的 `conversation_id` 不是聊天归属的权威来源；宿主使用当前 active
  会话；恢复旧会话须显式 `resume`。
- 文字命令只提供 `new`、`list` 和 `resume`；DDUI 不经过文字解析器。切换成功只发布一次 `session.changed`，查询和失败不发布。

磁盘格式是每会话一个 JSONL：

```text
<storage.conversations_dir>/<safe_player>/<safe_conversation_id>.jsonl
```

第一行是会话头：

```json
{"kind":"meta","version":1,"player_name":"Alice","conversation_id":"c-1a2b3c4d","numeric_id":1,"title":"你好","created_at":"...","updated_at":"..."}
```

每个已运行的聊天轮次追加一行：

```json
{"kind":"turn","version":1,"run_id":"...","timestamp":"...","status":"ok","code":null,"user":"你好","assistant":"你好！","usage":{"i":12,"o":8},"messages":[...]}
```

- `status` 为 `ok`（旧行默认）、`failed`、`timeout` 或 `cancelled`，`code` 记录错误码。
  失败、超时和取消保留本次 `run_id` 的有效消息，`assistant` 留空，列表计一轮。
  工具调用缺少回执时由 `repair_messages` 补 `interrupted`，不代表工具未执行。
  中断说明不写入玩家输入，旧轮次的宿主标记在载入时过滤。半截回答仅供审计；未运行的排队请求不生成轮次。
- 加载时跳过损坏或半截行，按顺序拼接 `turn.messages`；确定性裁剪只在内存 / prompt 中执行。
  压缩摘要以 `summary` 行追加，见[上下文压缩](../spec/backend/context.md)。
- 旧的 `data/conversations_v2/**/*.json` 不读取、不迁移。
