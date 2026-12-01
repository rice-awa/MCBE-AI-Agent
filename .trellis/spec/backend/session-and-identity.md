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
  `DEFAULT_PLAYER_KEY`，空对话 ID 回落到 `default`。
- `default` 是可被显式选择的真实 conversation ID，不是"字段缺失"哨兵。
- 同一玩家的处理锁为 `(connection_id, player_name)`，所以同一玩家跨对话串行，
  不同玩家可以并行。
- `HostSessionStore` / `ConnectionRuntime` 管理连接级登录态和每玩家运行时：
  `context_enabled`、`current_provider`、`active_conversation_id`、`continuous_mode`。
  通过 `player(connection_id, player_name)` 获取，不要把这些值挂在连接本身。
- `#登录` 是连接级认证；同一连接下所有玩家共享登录态。`dev_mode` 自动认证。

禁止使用 SDK `ConnectionState.player_name` 做业务分支；该属性不保证代表多人世界中的真实
玩家身份。

## 必须显式传递的路径

修改以下路径时，从事件入口一直传到最终消费者：

1. 游戏内命令 / Addon 业务请求 → `sender` / `player_name`。
2. `AgentApplication.submit(...)` → Agent dependencies → 工具上下文 → `EventSink`。
3. `TextDelivery` → tellraw / `host.events` 的玩家字段。
4. 对话管理、上下文开关、provider 切换。

UI 请求的 `conversation_id` 必须沿 SDK 请求 → Host adapter → `AgentApplication` 传递；
文本流的 `response_id` / `conversation_id` 在相关帧保持一致，usage 只出现在完成帧。

连接级可变状态不得作为业务身份的回退来源：一名玩家的任务写入后等待、另一名玩家覆盖连接
状态，前者若在回退分支读取连接状态，就会得到后者的身份。缺少显式 `player_name` 时，
应拒绝请求或使用非业务性默认值，而不是连接级状态。

## 验证方式

涉及此规则的改动至少覆盖同一连接下两名玩家的隔离测试。现有参考包括
[`tests/test_gateway_v2.py`](../../../tests/test_gateway_v2.py)、
[`tests/test_agent_minimal.py`](../../../tests/test_agent_minimal.py)。检查历史、锁、
provider、上下文和 UI 响应是否都落在正确的玩家桶中。
