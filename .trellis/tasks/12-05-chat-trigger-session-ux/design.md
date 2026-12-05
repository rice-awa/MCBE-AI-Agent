# 设计：聊天触发、会话生命周期与审计会话视图

## 总原则

- 保持现有分层：`Settings → CommandRegistry/SDK → HostConnectionHook → HostCommandHandlers / HostBusiness → AgentApplication → Agent`。
- 不修改 `mcbe-ws-sdk`；SDK 继续只看到扁平的 `{prefix: {type, ...}}`。
- Host 拥有会话、认证、历史和 active 状态；DDUI 只做展示与提交，不再把本地历史当权威。
- 旧格式、旧命令、旧配置不做兼容层；启动时明确拒绝/忽略并记录告警。

## 1. 命令树配置与编译

### 1.1 Settings 模型

```python
class CommandNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    aliases: list[str] = Field(min_length=1)
    type: str | None = None
    description: str = ""
    usage: str | None = None
    children: dict[str, "CommandNode"] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate(self) -> "CommandNode":
        if self.type is None and not self.children:
            raise ValueError("command node needs a type or children")
        for alias in self.aliases:
            if not alias.strip() or len(alias.split()) != 1:
                raise ValueError("each alias must be a non-empty single token")
        return self


class MinecraftConfig(BaseModel):
    command_tree: dict[str, CommandNode] = Field(default_factory=_default_command_tree)
    chat_mentions: list[str] = Field(default_factory=lambda: ["@ai", "＠ai"])
    ...
```

支持白名单（`command_handlers` 与编译器共享）：

```python
SUPPORTED_COMMAND_TYPES = frozenset({
    "login",
    "chat",
    "conversation",
    "conversation.new",
    "conversation.clear",
    "conversation.resume",
    "conversation.list",
    "switch_model",
    "help",
})
```

`_default_command_tree()` 提供 `ai`、`login`、`model`、`help` 四个根节点。`ai` 根节点 `type="chat"`，`children.chat` 也是 `chat`，`children.conversation` 带四个子命令。

### 1.2 编译算法

`services/gateway/settings_map.py` 新增 `compile_command_tree(tree) -> dict[str, dict]`：

1. 递归遍历每个根节点；对每一层生成 `prefixes × aliases`。
2. 每个带 `type` 的节点产出一条 `CompiledCommand(prefixes, type, description, usage, depth)`。
3. 所有条目按 `(-depth, -max(len(prefix) for prefix in prefixes))` 排序。
4. 按顺序写入扁平 dict；遇到重复 prefix 抛出 `ValueError("duplicate command prefix: ...")`。
5. 只注册 `type in SUPPORTED_COMMAND_TYPES` 的节点；不在白名单的节点记录 warning 后跳过（兼容用户旧 `config.json`）。
6. `build_command_registry(settings)` 只返回 `CommandRegistry(commands_config=compiled)`。

排序是硬约束：SDK 的 `CommandRegistry.resolve_parsed` 按插入顺序返回第一个命中；如果 `AI 对话` 先于 `AI 对话 new`，后者永远无法命中。

### 1.3 帮助输出

`HostCommandHandlers.handle_help` 改为遍历 `settings.minecraft.command_tree`，按根节点分组输出规范路径（只输出主别名）和 `usage`/`description`；不打印所有别名组合。例如：

```text
可用命令:
• #登录 <密码> - 登录服务器
• AI <内容> / AI 聊天 <内容> - 与 AI 对话
• AI 对话 <new|clear|resume|list> - 管理对话
• 切换模型 <实例名|list> - 切换 provider 实例
• 帮助 - 显示帮助
```

## 2. 聊天触发与 `@ai`

### 2.1 分发顺序

`HostConnectionHook._dispatch`：

```text
player_name = event.sender
message = event.message.strip()

1. mention = find_mention(message, settings.minecraft.chat_mentions)
   if mention:
       content = strip_mention(message, mention)
       content = strip_chat_prefix(content, settings.minecraft.command_tree["ai"])
       if content: handle_chat(content)
       else: reply_usage()
       return

2. if parsed is not None:
       if parsed.type == "login": handle_login(...)
       elif not auth: reply_not_logged_in()
       else: handle_command(...)
       return

3. 普通聊天不触发；return
```

`@ai` 优先于命令：`@ai AI 对话 list` 会作为聊天内容 `对话 list`（去掉 mention 与根前缀），不会执行会话命令。

### 2.2 清洗规则

- mention 匹配：对 `chat_mentions` 中每个标记做大小写不敏感查找；取最早出现的位置；移除该标记。
- 移除后 `strip()`。
- 若结果以任一 chat 前缀（根节点 `ai` 的 aliases + `children.chat` 的 aliases 组合）开头，去掉最长匹配前缀；再次 `strip()`。
- 结果为空 → 回复 `用法: AI <内容> 或 @ai <内容>`。
- 不处理 `AI你好` 这类无空格边界；继续沿用 SDK 的整词规则，避免与 `AI对话` 的歧义。

### 2.3 删除项

- `_AI_TAG`、`continuous_mode` 分支、`PlayerRuntime.continuous_mode`、`AGENT *` 默认命令、`REMOVED_COMMAND_TYPES` 拒绝壳。
- 旧 `config.json` 中的 `AGENT 聊天` / `模板` 等条目在编译期被忽略并 warning；不注册为命令，因此不会进入命令分发。

## 3. 登录与 token

### 3.1 状态归属

- `ConnectionRuntime` 删除 `authenticated`。
- `PlayerRuntime` 新增 `authenticated: bool = False`。
- `HostSessionStore.player()` 在 `dev_mode` 下为新玩家 seed `authenticated=True`。

### 3.2 `JWTHandler` 改造

```python
class JWTHandler:
    def issue(self, player_name: str) -> str: ...
    def verify(self, player_name: str, token: str) -> bool: ...
    def remember(self, player_name: str, token: str) -> None: ...
    def restore(self, player_name: str) -> str | None: ...
    def refresh(self, player_name: str) -> str | None: ...  # 滑动续期
    def forget(self, player_name: str) -> None: ...
    def cleanup_expired(self) -> int: ...
```

- JWT payload 增加 `sub=player_name`；`verify` 校验签名、过期和 `sub`。
- 存储格式：

```json
{
  "version": 2,
  "players": {
    "Alice": {"token": "...", "updated_at": "..."}
  }
}
```

- 读取时若根是 list（旧 `uuid → token` 格式），记录 warning 并视为空；不迁移。
- 写入使用临时文件 + `os.replace`，与现有 `ConversationStore` 的做法一致。

### 3.3 认证入口

新增共享 helper（放在 `HostCommandHandlers` 或独立 `services/gateway/auth.py`）：

```python
def ensure_authenticated(self, state, player_name) -> bool:
    runtime = self._session(state).player(player_name)
    if runtime.authenticated:
        return True
    if self._settings.dev_mode:
        runtime.authenticated = True
        return True
    token = self._jwt.restore(player_name)
    if token is not None and self._jwt.verify(player_name, token):
        runtime.authenticated = True
        refreshed = self._jwt.refresh(player_name)
        return True
    return False
```

- `handle_login` 成功后：`runtime.authenticated = True`；`token = jwt.issue(player_name)`；`jwt.remember(player_name, token)`。
- `HostCommandHandlers.check_auth` 改为按 `player_name` 查询。
- `HostBusiness._handle_chat_submit` / `_handle_session_request` 使用同一个 helper（可注入一个 `AuthService` 或复用 handler；避免把命令处理器当成业务依赖）。

## 4. 会话生命周期与数字 ID

### 4.1 状态模型

- `PlayerRuntime.active_conversation_id: str | None = None`。
- `AgentApplication._active: dict[PlayerKey, str]` 在连接结束/玩家取消时清除。
- 新增 `AgentApplication.ensure_session(connection_id, player_name) -> str`：
  - 若 `_active` 有值，直接返回；
  - 否则 `conversation = store.create_conversation(player)`（分配数字 ID、写会话头、但不写 turn）；
  - 设置 `_active`，返回。
- 新增 `AgentApplication.resolve_numeric(player, number) -> str | None`，供 `resume` 使用。

### 4.2 会话动作

`AgentApplication.session` 只保留：

| action | 行为 |
|---|---|
| `list` | `store.list(player, active)`；返回 `conversations`、`active_conversation_id` |
| `new` | 创建新会话并设为 active；返回 `conversation_id`、`numeric_id`、`title` |
| `clear` | 同 `new`（语义上是“清空当前上下文”，实现为开新会话） |
| `resume` | 接受 `conversation_id` 或 `numeric_id`；校验存在后设为 active；返回元信息 |
| `history` | 读取指定/active 会话（最多最近 N 轮），返回 `messages`（user/assistant 文本）给 DDUI |

删除 `save`、`restore`、`delete`、`status`、`saved` 分支。

### 4.3 数字 ID 分配

`ConversationStore` 新增：

```python
def create_conversation(self, player_name: str) -> dict[str, object]:
    # 在玩家目录内读取所有 .jsonl 头的 numeric_id，取 max + 1
    # 生成 conversation_id = f"c-{uuid4().hex[:8]}"
    # 写 meta 头，返回 {conversation_id, numeric_id, title}
```

- 为保证并发安全，`AgentApplication` 在 `ensure_session`/`new` 路径用一个进程内 `asyncio.Lock`（或 `threading.Lock` + `to_thread`）串行化同一玩家的创建。
- 编号只增不减；删除命令移除后不会产生复用。
- 旧 `.json` 文件不参与 max 计算。

### 4.4 客户端 conversation_id 的处理

- `HostBusiness._handle_chat_submit` 忽略 payload 的 `conversation_id`（或仅记录 debug），使用 `player.active_conversation_id`；若为空则 `ensure_session`。
- `HostBusiness._handle_session_request` 的 `resume` 显式设置 active；其他 action 不信任客户端传入的 conversation_id。
- `HostCommandHandlers.handle_conversation` 解析数字 ID 后调用 `session(resume, conversation_id=full_id)`。

## 5. JSONL 存储

### 5.1 文件布局

```text
<root>/<safe_player>/<safe_conversation_id>.jsonl
```

第一行：

```json
{"kind":"meta","version":1,"player_name":"Alice","conversation_id":"c-1a2b3c4d","numeric_id":1,"title":"你好","created_at":"2026-12-05T...","updated_at":"2026-12-05T..."}
```

每轮：

```json
{"kind":"turn","version":1,"run_id":"...","timestamp":"...","user":"你好","assistant":"你好！","usage":{"i":12,"o":8},"messages":[...]}
```

### 5.2 `ConversationStore` API

```python
def create_conversation(player_name) -> dict[str, object]
def append_turn(player_name, conversation_id, *, run_id, user, assistant, usage, messages) -> None
def load(player_name, conversation_id) -> list[ModelMessage]   # 拼接所有 turn.messages
def list(player_name, active_conversation_id=None) -> list[dict]
def resolve_numeric(player_name, numeric_id) -> str | None
def recent_turns(player_name, conversation_id, limit) -> list[dict]
def conversation_exists(player_name, conversation_id) -> bool
```

- `append_turn`：`Path.open("a", encoding="utf-8")` 写一行 JSON + `\n`，`flush`；失败抛 `OSError`，由 `AgentApplication` 转成 `SESSION_ERROR` 或运行失败。
- `load`：逐行 `json.loads`；跳过非 dict、`kind != "turn"`、`messages` 非 list 的行；坏行记录 debug 日志后跳过。
- `list`：读取每个 `.jsonl` 的 meta 头；无 meta 的文件跳过；统计 `turn` 行数；按 `updated_at` 倒序。
- `recent_turns`：返回最后 N 个 turn 的 `{run_id, timestamp, user, assistant, usage}`，供 DDUI 展示；不返回完整 `messages`，避免 payload 过大。

### 5.3 上下文加载

`AgentApplication._run`：

1. `ensure_session`；
2. `history = store.load(...)`（始终开启，不再有 `context_enabled`）；
3. `trim_history_with_model(...)`；
4. 成功后在锁内 `store.append_turn(...)`；
5. 失败不写。

`bound_turns` 不再用于磁盘写入；磁盘保留完整记录，只在内存/prompt 中裁剪。

### 5.4 失败与部分输出

- `run_agent` 在流式循环中累计 `partial_text`（每次 `TextDelta` 追加）。
- `RunOutcome.failed` 增加 `partial_text` 字段；`application._run` 在失败时把它传给 `record_request_finished(..., text=partial_text)`。
- `record_request_finished` 在 `success=False` 且 `text` 非空时写 `output_text`；状态仍是 `error`。
- `asyncio.CancelledError` 路径同样记录部分输出（如果有）。

## 6. 审计会话视图

### 6.1 数据来源

不新增表；会话由现有 `requests` 行聚合：

```sql
SELECT player, conversation,
       COUNT(*) AS turn_count,
       MIN(started_at) AS first_started_at,
       MAX(COALESCE(started_at, created_at)) AS last_started_at,
       SUM(status='ok') AS ok_count,
       SUM(status='error') AS error_count,
       SUM(input_tokens) AS input_tokens,
       SUM(output_tokens) AS output_tokens
FROM requests
WHERE player IS NOT NULL AND conversation IS NOT NULL
GROUP BY player, conversation
```

- 标题：该 `(player, conversation)` 最早一条 `input_preview`；为空时用 conversation id。
- `list_sessions(limit, offset, player)` 返回会话概要；`get_session_turns(player, conversation)` 返回该会话的 request 列表（按 started_at 升序）。
- 如果 `conversation` 为空（旧数据/异常），回落到 `"(default)"` 分组。

### 6.2 HTTP API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/sessions` | `limit`、`offset`、`player`；返回 `{items, total, limit, offset}` |
| GET | `/api/sessions/{player}/{conversation}` | 返回 `{session, turns}`；turns 为 request 概要 |
| GET | `/api/requests` | 保留现有原始视图 |
| GET | `/api/requests/{id}` | 保留现有详情 |

路径参数用 `unquote`；`player`/`conversation` 可能含中文，注意 URL 编码。

### 6.3 前端结构

- 左侧顶部切换：`会话`（默认）/ `请求`。
- 会话视图：会话卡片（标题、`#轮次`、最后活动、成功/失败、tokens）；点击后主区域显示：
  - 会话概要（player、conversation、轮次数、时间范围、token 合计）；
  - 轮次时间线（每轮一行：状态点、用户输入预览、输出预览、耗时、tokens、trace id）；
  - 点击轮次 → 复用现有详情 tabs。
- 请求视图：保留现有扁平列表与详情，作为调试入口。
- SSE：`request.started/updated/finished` 继续刷新当前会话的轮次；新增会话时更新会话列表（可由前端重新拉 `/api/sessions`，或 SSE 里带 `player`/`conversation` 后本地聚合）。
- 去重：前端以 `request.id` 为键；同一会话的多个 trace 只作为多轮出现，不重复渲染同一轮。

## 7. DDUI 同步

### 7.1 Host 契约

`host.session.request` 支持：

```json
{"player_name":"Alice","action":"history","conversation_id":"c-..."}
```

返回：

```json
{
  "ok": true,
  "action": "history",
  "data": {
    "conversation_id": "c-...",
    "numeric_id": 2,
    "title": "你好",
    "messages": [
      {"role":"user","content":"你好","created_at":...},
      {"role":"assistant","content":"你好！","created_at":...}
    ]
  }
}
```

- `messages` 只含 user/assistant 文本；最多最近 `N` 轮（建议 20）。
- `list` 的每个条目增加 `numeric_id`（整数或数字字符串），`short_id` 继续作为展示用的数字字符串。

### 7.2 Addon

- `hostClient.requestSession` 支持 `history`；`SessionConversationInfo` 增加 `numeric_id`。
- `conversationListPanel`：`switch` → `resume`；显示 `#<numeric_id>`。
- `sessionFilesPanel.ts` 删除；`entry.ts` / `routes.ts` / `morePanel.ts` 移除 `sessionFiles` 路由与入口；相关测试删除。
- 新增 `syncActiveConversation(player, uiState)`：
  1. `list` → 找 `is_active`；
  2. 若 active 与本地不同，更新 `activeConversationId`、`conversationOrder`；
  3. `history` → 用返回的 messages 重建 bucket.history；
  4. 更新时间/统计。
- `openAgentUi` 在进入面板循环前 `await syncActiveConversation`；失败时保留本地缓存并提示 `bridgeStatus`。
- `handleSessionChanged`：更新 active 后 `void syncActiveConversation(...)`。
- `agentConsole` 在 `text.done` / `text.failed` 后触发一次 `history` 刷新（或由 `host.events` 的会话变更驱动）。
- 设置面板「清空本地显示记录」删除；如需保留，改为「刷新显示」并调用 `syncActiveConversation`。

## 8. 兼容、回退与风险

- **配置**：`config.json` 旧 `minecraft.commands` 形态不再接受；启动错误信息给出 `command_tree` 示例。用户需要手动改写本地配置（`config.example.json` 提供完整模板）。
- **数据**：旧 `.json` 不读取；不写迁移代码。回退到旧版本时，新 `.jsonl` 不会被旧代码读取。
- **认证**：旧 `tokens.json` 列表格式忽略；用户升级后需要重新登录一次。
- **审计**：现有 SQLite 不需要迁移；会话视图是查询层聚合。
- **回退点**：
  1. 命令树/聊天触发提交；
  2. 登录/会话/JSONL 提交；
  3. 审计 API/前端提交；
  4. DDUI 提交。
  每个提交保持 `pytest` / `pnpm test` 通过，便于单独 revert。
- **风险缓解**：
  - 命令树编译冲突在启动时失败，不静默覆盖；
  - `@ai` 清洗有单元测试覆盖多种位置和大小写；
  - JSONL 坏行跳过而不是让整个会话不可读；
  - DDUI 同步失败时回退本地缓存并提示。

## 9. 测试策略

- Python：
  - `tests/test_gateway_v2.py`：命令树编译、`@ai` 清洗、按玩家登录/恢复、会话动作、`session.changed`。
  - `tests/test_agent_minimal.py`：JSONL 创建/追加/加载、数字 ID、失败不追加、重启恢复、上下文裁剪。
  - `tests/test_jwt_handler.py`：按玩家签发/校验/滑动续期/旧格式忽略。
  - `tests/test_audit_store.py` / `test_audit_api.py`：会话聚合查询、新 API、分页、编码。
- Addon：
  - `pnpm test`：会话列表 `resume`/数字 ID、删除 sessionFiles、`syncActiveConversation`、`session.changed` 刷新。
  - `pnpm build` / `pnpm protocol:check`。
- Smoke：
  - `tools/smoke/run_smoke.py` 删除旧命令断言，加入 `AI 聊天` / `@ai` / `AI 对话 list` 流程。
- 实机：无法实机时在任务记录中标注「未实机验证」，不写成已通过。
