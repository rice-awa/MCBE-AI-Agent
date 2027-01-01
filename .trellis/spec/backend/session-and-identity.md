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
- `#login <密码>` 成功后为该玩家签发绑定 `player_name` 的 JWT，并写入
  `storage.tokens_file`（格式 `{"version": 2, "players": {...}}`）。每条入站消息先经
  `ensure_authenticated` 恢复：`dev_mode` 直接通过；有效 token 自动认证并滑动续期；
  旧 `uuid → token` 列表格式视为不存在，不迁移。已登录时 `#login` 只提示无需重复登录；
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

## 玩家轮次交接

`AgentApplication.submit(..., provider_name=...)` 按实例名（省略时为默认实例）选择当前玩家的
消息去向。新消息先清除失权的非默认选择。未送达补充保留原实例，若失权就明确拒绝。不能仅凭存在 `SteerInbox` 就向正在运行的模型注入新问题。

| 场景 | 预期行为 |
|---|---|
| `steer`、同实例、公开范围相同、仍接受补充 | 返回 `STEERED`，沿用当前 `response_id` |
| 切换实例、公开范围变化或已进入收尾 | 独立排队，按提交时的实例与可见范围执行；未送达的补充仍占容量，满额返回 `BUSY` |
| A 结束时 B 尚未送达，随后提交 C | B 在 C 前由原实例续跑；`#stop` 和断线则丢弃未送达消息 |

在 `tests/test_agent_minimal.py` 中分别暂停终态发送和游戏清理，核对模型请求的顺序、实例及次数。
不能只检查任务创建顺序：等待玩家锁的顺序才决定实际执行顺序。

## 会话生命周期与 JSONL

- 路径：`<storage.conversations_dir>/<safe_player>/<safe_conversation_id>.jsonl`。
- 第一行是会话头：

  ```json
  {"kind":"meta","version":1,"player_name":"Alice","conversation_id":"c-1a2b3c4d","numeric_id":1,"title":"你好","created_at":"...","updated_at":"..."}
  ```

- 每个已进入 Agent 的聊天轮次追加一行：

  ```json
  {"kind":"turn","version":1,"run_id":"...","timestamp":"...","status":"ok","code":null,"user":"...","assistant":"...","usage":{"i":0,"o":0},"messages":[<ModelMessagesTypeAdapter JSON>]}
  ```

- `turn.status` 为 `ok`（旧行默认）、`failed`、`timeout` 或 `cancelled`，`code` 记录错误码。
  [中断轨迹](./error-handling.md#结构化结果)只写原会话，计入列表；未启动的排队任务不落盘。
- 加载时跳过损坏/半截行，按最后一条 `summary.covered_messages` 拼接摘要和未覆盖的
  `turn.messages`。写摘要时在存储锁内比较 `expected_history` 和当前有效历史，不能用
  脱敏后的模型副本比较。冲突时返回最新历史，不写旧摘要，也不覆盖任何 `turn` 行。
- 旧 `data/conversations_v2/**/*.json` 不读取、不迁移；`list` 只返回 `.jsonl` 会话。

## 进度只记录事实，工具独立授权

`ProgressStore.bind(world_id=…, player_name=…, conversation_id=…, is_admin=…, prompt=…)`
按 `(world, player, conversation)` 绑定 `<storage.conversations_dir>/progress.sqlite3`
中的 `progress_v1`。世界 UUIDv4 由 Addon 的 `get_world_identity` 返回，按连接缓存；
解析失败不缓存，下一轮重新解析，不回退到 `default`。网关日志记录
`world_identity_resolved`（`connection_id` / `world_id` / `source`）与
`world_identity_unavailable`（`stage` / `reason`），校验失败记 `world_identity_invalid`，
不记录非法原值；绑定结果记 `workspace_bound` / `workspace_bind_failed`。
`prompt` 仅用于新任务的脱敏目标，不解析查询或续做口令。进度独立于成功历史和审计开关。

| 条件 | 进度行为 | 工具与运行行为 |
|---|---|---|
| 切换玩家、世界或对话 | 不读取其他作用域；身份缺失、旧记录只有管理员标记或有效能力变化时拒绝访问旧进度 | 按当前事件身份、权限、策略、文件版本和预算判定 |
| 同作用域重建运行 | `owner` 接管；旧运行迟到的回执不能覆盖当前记录 | 不因重连、恢复或提问自动下发操作 |
| 计划修订号过期 | `todo(update)` 返回 `conflict` 和当前版本 | 冲突只影响这次计划更新 |
| 意图或回执保存失败 | `checkpoint_record_failed` 记录阶段及关联 ID，独立通知；`todo` 如实返回读写错误 | 获准的调用仅下发一次，保留实际结果或取消 |
| 补充要求保存失败 | 单独报告，不声称已保存 | `SteerInbox` 仍按顺序注入，停止或断线丢弃未送达消息 |

`todo(read|update)` 可选，更新使用 `expected_revision`。不要每轮注入目标或计划。对话可跨世界
恢复，`_history_messages` 将历史中的 `todo` 参数与结果替换为 `{}` 和「任务详情已省略。」，
保留调用 ID 与结果配对。检查点只写脱敏摘要，不写思考原文、凭据或完整源码。

恢复旧对话时，`prepare_history` 在压缩前处理内存副本。历史请求不沿用旧系统指令，已过期或
本轮不可用的 Skill 正文不再作为指南传入。旧 `blocked` 中只有能确认属于下发前的进度拦截才
改为「当时被进度规则拦截，未下发」。不能把所有 `blocked` 判为未执行：旧版回执保存失败也
返回这个状态，操作可能已生效。保留真实工具回执和原始 JSONL。

`ProgressGuard` 按操作 ID 关联意图（初始 `unknown`）和实际回执，只有明确未发送才记
`not_sent`。模型标记步骤完成不能消除未决记录。比如脚本超时，模型新请求的 `fill` 可以执行，
但它的成功不能把原脚本记成失败或成功。旧记录中的签名不参与授权。工作区运行的编译版本、
执行 ID 和实际下发的快照必须对应。仅当玩家、部署、轮次、执行 ID 匹配且运行中的周期任务有
成功 tick、无错误时，才可将对应的未知操作记为 `observed_running`。

回归见 `tests/test_long_run_replay.py`（第 25 号会话的下发参数和次数）、
`tests/test_progress.py`（故障、迟到、旧记录和版本冲突）、`tests/test_progress_history.py`
（权限和历史配对）、`tests/test_long_run_acceptance.py`（补充与终态）和
`tests/test_workspace_execution.py`（编译快照与执行 ID）。

## 验证方式

涉及此规则的改动至少覆盖同一连接下两名玩家的隔离测试。现有参考包括
[`tests/test_gateway_v2.py`](../../../tests/test_gateway_v2.py)、
[`tests/test_agent_minimal.py`](../../../tests/test_agent_minimal.py)。检查历史、锁、
provider、上下文和 UI 响应是否都落在正确的玩家桶中。

脚本故障以可信世界、发布玩家、原会话、发布执行 ID 和有效运行实例核对。投递前复查 `mcai.script` 和原活动会话，不同会话即使属于同一玩家也不共享错误正文。显式恢复后复用世界身份查询；模型已消费、私聊已提交是不同的证据，均不能代替实机效果验证。
