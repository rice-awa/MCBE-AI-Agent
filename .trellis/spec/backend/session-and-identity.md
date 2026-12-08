# 会话与身份隔离

## 身份模型

Minecraft 世界通常只有一条 `/wsserver` WebSocket 连接，因此 `connection_id` 不是玩家身份。
业务状态至少按以下维度理解：

- `connection_id`：SDK/WebSocket 连接（UUID）。
- `player_name` / 入站事件的 `sender`：当前真正发起消息的玩家。
- `conversation_id`：该玩家在当前连接下的对话桶。
- `response_id`：一次提交/运行的关联 id。

MCBEWS/2 的可信桥接玩家 `MCBEWS_BRIDGE` 只证明消息来自可信 Addon，**不是**业务玩家。
Session 与工具调用的业务 `player_name`、`conversation_id` 必须来自已验证 payload 或当前
事件 `sender`，不能把 ToolPlayer 名称回填为业务身份。

## 分桶与锁

统一使用 [`core/session.py`](../../../core/session.py) 中的构造函数：

- 对话历史键为 `(connection_id, player_name, conversation_id)`；空玩家名回落到
  `DEFAULT_PLAYER_KEY`。`active_conversation_id` 初始为 `None`，不再回落到 `"default"`。
- 新连接不继承旧会话：玩家在本次连接第一次交互时由
  `AgentApplication.ensure_session(...)` 创建新会话；旧会话保留，可通过 `list` /
  `resume <数字>` 找回。
- 同一玩家的处理锁为 `(connection_id, player_name)`，所以同一玩家跨对话串行，
  不同玩家可以并行。
- `HostSessionStore` / `ConnectionRuntime` 管理每玩家运行时：`authenticated`、
  `current_provider`、`active_conversation_id`。认证是**玩家级**而不是连接级；同一连接
  下 Alice 登录不影响 Bob。不要把这些值挂在连接本身。
- `#登录 <密码>` 成功后为该玩家签发绑定 `player_name` 的 JWT，并写入
  `storage.tokens_file`（格式 `{"version": 2, "players": {...}}`）。每条入站消息先经
  `ensure_authenticated` 恢复：`dev_mode` 直接通过；有效 token 自动认证并滑动续期；
  旧 `uuid → token` 列表格式视为不存在，不迁移。已登录时 `#登录` 只提示无需重复登录；
  在线期间连接钩子的后台任务在 token 临期时换发，保证重连仍可自动恢复。
- 每个玩家的对话数字 ID 从 1 开始、单调递增、不复用，持久化在会话 JSONL 头。

禁止使用 SDK `ConnectionState.player_name` 做业务分支；该属性不保证代表多人世界中的真实
玩家身份。

## 必须显式传递的路径

修改以下路径时，从事件入口一直传到最终消费者：

1. 游戏内命令 / Addon 业务请求 → `sender` / `player_name`。
2. `AgentApplication.submit(...)` → Agent dependencies → 工具上下文 → `EventSink`。
3. `TextDelivery` → tellraw / `host.events` 的玩家字段。
4. 对话管理、provider 切换。

UI 请求携带的 `conversation_id` 只是建议值：`host.chat.submit` 必须使用本连接的
`active_conversation_id`（为空则 `ensure_session`），不能信任客户端传入的 ID。只有显式
`resume` 才改变 active 会话。文本流的 `response_id` / `conversation_id` 在相关帧保持一致，
usage 只出现在完成帧。

连接级可变状态不得作为业务身份的回退来源：一名玩家的任务写入后等待、另一名玩家覆盖连接
状态，前者若在回退分支读取连接状态，就会得到后者的身份。缺少显式 `player_name` 时，
应拒绝请求或使用非业务性默认值，而不是连接级状态。

## 会话生命周期与 JSONL

- 路径：`<storage.conversations_dir>/<safe_player>/<safe_conversation_id>.jsonl`。
- 第一行是会话头：

  ```json
  {"kind":"meta","version":1,"player_name":"Alice","conversation_id":"c-1a2b3c4d","numeric_id":1,"title":"你好","created_at":"...","updated_at":"..."}
  ```

- 每个**成功**轮次追加一行：

  ```json
  {"kind":"turn","version":1,"run_id":"...","timestamp":"...","user":"...","assistant":"...","usage":{"i":0,"o":0},"messages":[<ModelMessagesTypeAdapter JSON>]}
  ```

- 只有 `outcome.success` 追加；失败、超时、取消不写，内存上下文保持上次成功状态。
- 加载时跳过损坏/半截行，按顺序拼接所有 `turn.messages`；上下文裁剪只在内存按
  `max_history_turns` 与 token 预算执行，磁盘保留完整记录。
- 旧 `data/conversations_v2/**/*.json` 不读取、不迁移；`list` 只返回 `.jsonl` 会话。

## 验证方式

涉及此规则的改动至少覆盖同一连接下两名玩家的隔离测试。现有参考包括
[`tests/test_gateway_v2.py`](../../../tests/test_gateway_v2.py)、
[`tests/test_agent_minimal.py`](../../../tests/test_agent_minimal.py)。检查历史、锁、
provider、上下文和 UI 响应是否都落在正确的玩家桶中。
