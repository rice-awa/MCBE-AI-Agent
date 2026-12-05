# 实施计划：聊天触发、会话生命周期与审计会话视图

## 开工门禁

- [ ] 确认 `prd.md`、`design.md` 与本计划已评审；`task.py start` 只在用户批准最终规划后执行。
- [ ] 当前分支 `refactor/agent-core`，`agent_color` 已提交为 `63db2ee`；确认工作区干净。
- [ ] 记录当前测试基线：`pytest -q`（97 passed）和 `cd MCBE-AI-Agent-addon && pnpm test`（当前基线）。
- [ ] 不修改 `mcbe-ws-sdk` 源码；如发现 SDK 契约不足，先回到规划并说明。
- [ ] 不读取/迁移旧 `data/conversations_v2/**/*.json`；本地验证使用临时目录或新玩家名。

## 里程碑 1 · 命令树与聊天触发

### 1.1 配置模型

- [ ] `config/settings.py`：新增 `CommandNode`、`command_tree`、`chat_mentions`；删除扁平 `MinecraftCommandConfig` / `commands` 形态及旧访问器。
- [ ] 提供默认命令树：`ai`（chat + conversation children）、`login`、`model`、`help`。
- [ ] 定义 `SUPPORTED_COMMAND_TYPES`；非白名单节点在编译期 warning 并跳过。
- [ ] `config.example.json` 改为 `command_tree` + `chat_mentions`；删除 `AGENT *`、旧保存/上下文/连续模式命令。

### 1.2 编译与注册

- [ ] `services/gateway/settings_map.py`：实现 `compile_command_tree()`，按深度/长度排序，重复前缀报错。
- [ ] `build_command_registry()` 只把编译结果传给 `CommandRegistry`。
- [ ] 为编译函数写单元测试：组合生成、排序、冲突、白名单过滤。

### 1.3 Hook 分发

- [ ] `services/gateway/hook.py`：删除 `_AI_TAG`、`continuous_mode`、旧的外部 sender 逻辑保留。
- [ ] 实现 `@ai` 优先、清洗 mention、剥离最长 chat 前缀、空内容提示。
- [ ] 普通聊天不再触发 AI；未认证的聊天/命令统一提示登录。
- [ ] 测试：`@ai` 任意位置、大小写、`AI @ai`、`@ai AI 对话 list`、`AI你好`（不匹配）、空内容。

### 1.4 命令处理

- [ ] `services/gateway/command_handlers.py`：删除 `REMOVED_COMMAND_TYPES`、`_toggle_value`、continuous/context/save 处理。
- [ ] `handle_conversation` 只接受 `new/clear/resume/list`，解析数字 ID。
- [ ] `handle_help` 改为遍历 `command_tree`。
- [ ] 删除 `handle_save`、`handle_continuous_mode`、`handle_context` 及相关测试。
- [ ] 提交 1：`feat(commands): 用命令树重构聊天触发与命令别名`。

## 里程碑 2 · 按玩家登录与 token 持久化

### 2.1 状态模型

- [ ] `core/session.py`：`ConnectionRuntime` 删除 `authenticated`；`PlayerRuntime` 增加 `authenticated`。
- [ ] `services/gateway/session_store.py`：`dev_mode` 在新玩家创建时 seed 认证。
- [ ] 更新所有读取连接级认证的调用点（`hook.py`、`business.py`、`command_handlers.py`）。

### 2.2 `JWTHandler`

- [ ] 重构为按玩家名签发/校验/保存/恢复/滑动续期/清理。
- [ ] JWT payload 带 `sub`；校验签名、过期、`sub`。
- [ ] `tokens.json` 新格式 `{version: 2, players: {...}}`；旧 list 格式 warning 后忽略。
- [ ] 原子写（临时文件 + `os.replace`）。
- [ ] 测试：签发/校验、错误密码、过期、滑动续期、旧格式忽略、两玩家互不影响。

### 2.3 认证入口

- [ ] 新增共享 `ensure_authenticated(state, player_name)`；`host.chat.submit` / `host.session.request` 复用。
- [ ] `#登录` 成功后保存 token；后续消息自动恢复并刷新。
- [ ] 测试：Alice 登录不影响 Bob；重连后新连接的第一条消息自动恢复；过期后要求登录。
- [ ] 提交 2：`feat(auth): 按玩家持久化登录并支持重连自动恢复`。

## 里程碑 3 · 会话生命周期、数字 ID 与 JSONL

### 3.1 存储层

- [ ] 重写 `services/agent/history.py` 为 JSONL：
  - `create_conversation`：分配 `numeric_id`、写 meta 头；
  - `append_turn`：追加一行、`flush`；
  - `load`：拼接 turn.messages、跳过坏行；
  - `list`：读 meta、统计轮次、按 `updated_at` 倒序；
  - `resolve_numeric` / `recent_turns` / `conversation_exists`。
- [ ] 删除 `save_session/list_saved/load_saved/saved_exists/delete_saved/clear/delete` 的旧 API 或改为内部方法。
- [ ] 单测：meta 头、数字 ID 递增/不复用、追加/加载、坏行跳过、旧 `.json` 忽略。

### 3.2 会话状态

- [ ] `core/session.py`：`active_conversation_id: str | None = None`。
- [ ] `services/agent/application.py`：
  - 新增 `ensure_session`、`resolve_numeric`；
  - 删除 `context_enabled` 参数与所有分支；
  - `session` 只保留 `list/new/clear/resume/history`；
  - 成功时 `append_turn`，失败/取消不写；
  - 旧 `bound_turns` 磁盘截断逻辑删除。
- [ ] 新连接不再默认 `"default"`；第一次交互创建新会话。
- [ ] 客户端 `conversation_id` 不作为 `host.chat.submit` 权威来源。

### 3.3 数字 ID 的 list/resume

- [ ] `HostCommandHandlers.handle_conversation`：`resume <数字>` -> `resolve_numeric` -> `session(resume)`。
- [ ] `_format_conversations` 输出 `#<numeric_id>`、标题、轮次、时间、`[当前]`，排版稳定。
- [ ] `host.session.request` 的 `list/new/resume/history` 返回 `numeric_id`/`title`。
- [ ] 会话切换（聊天命令与 DDUI 请求）都发布 `session.changed`。
- [ ] 提交 3：`feat(session): 每次连接新会话并用 JSONL 与数字 ID 管理对话`。

## 里程碑 4 · 失败回滚与审计记录

- [ ] `services/agent/agent_core.py`：累计 `partial_text`，失败 `RunOutcome` 携带。
- [ ] `config/observability.py`：失败时写 `output_text`（部分输出）与错误码。
- [ ] `services/agent/application.py`：失败/取消路径传 partial text；不写 JSONL。
- [ ] 测试：流式失败后 JSONL 行数不变、下次成功仍基于上次成功历史；审计状态 error 且含部分输出。
- [ ] 提交 4：`fix(agent): 失败轮次不写入历史并记录部分输出`。

## 里程碑 5 · 审计会话视图

### 5.1 存储查询

- [ ] `tools/audit/store.py`：新增 `list_sessions(limit, offset, player)` 和 `get_session_turns(player, conversation)`。
- [ ] 标题取最早一条 `input_preview`；空 conversation 归入 `(default)`。
- [ ] 测试：分组、分页、筛选、token/状态汇总、中文 player/conversation。

### 5.2 HTTP API

- [ ] `tools/audit/server.py`：新增 `/api/sessions`、`/api/sessions/{player}/{conversation}`；参数 URL 解码。
- [ ] 保留 `/api/requests`、`/api/requests/{id}`。
- [ ] 测试：会话列表、会话详情、404、编码、分页。

### 5.3 前端

- [ ] `tools/audit/static/index.html`：新增「会话/请求」视图切换；会话列表 + 会话时间线 + 复用现有详情 tabs。
- [ ] SSE 更新会话列表与当前会话轮次；同一 request 不重复渲染。
- [ ] 深色/浅色、窄屏布局保持可用；动态文本继续用 `textContent`。
- [ ] 更新 `docs/audit-platform.md`。
- [ ] 提交 5：`feat(audit): 按会话聚合审计请求并新增会话视图`。

## 里程碑 6 · DDUI 同步与会话面板

### 6.1 协议与状态

- [ ] `MCBE-AI-Agent-addon/scripts/bridge/hostClient.ts`：支持 `history`；`SessionConversationInfo` 增加 `numeric_id`。
- [ ] `hostSync.ts`：`session.changed` 更新 active 并触发同步；`text.done` / `text.failed` 刷新历史。
- [ ] `state.ts` / `storage.ts`：`shortLabel` 使用数字 ID；必要时保留本地缓存作为回退。

### 6.2 面板

- [ ] `conversationListPanel.ts`：`switch` → `resume`；显示 `#<numeric_id>`。
- [ ] 删除 `sessionFilesPanel.ts`、`morePanel` 入口、`entry.ts` 路由、`routes.ts` 类型、相关测试。
- [ ] `agentConsole.ts`：打开时/事件后刷新宿主历史；`new` 使用宿主返回的 `numeric_id`。
- [ ] `conversationPreviewPanel.ts`：使用同步后的 bucket.history。
- [ ] `settingsPanel.ts`：删除「清空本地显示记录」或改为「刷新显示」。
- [ ] 新增 `syncActiveConversation`：`list` + `history`，打开面板前执行。
- [ ] 提交 6：`feat(ddui): 与宿主会话同步并移除保存/恢复面板`。

## 里程碑 7 · 文档、smoke 与全量验证

- [ ] `README.md`：命令表、聊天触发、登录、会话、存储路径。
- [ ] `docs/development.md`：目录/契约变化。
- [ ] `CLAUDE.md`、`.trellis/spec/backend/session-and-identity.md` 等规格中受影响的描述。
- [ ] `tools/smoke/run_smoke.py` / `tools/smoke/README.md`：删除旧命令断言，加入 `AI` / `@ai` / 数字 ID 流程。
- [ ] 全仓搜索：`AGENT 聊天`、`AGENT 对话`、`continuous_mode`、`context_enabled`、`AGENT 保存`、`AGENT 上下文`、`sessionFiles`、`REMOVED_COMMAND_TYPES`、`switch`（仅保留测试/历史归档中的合理引用）。
- [ ] 提交 7：`docs: 更新聊天、会话与审计说明`（可与 6 合并）。

## 验证命令

```bash
# Python
pytest -q
pytest tests/test_gateway_v2.py tests/test_agent_minimal.py tests/test_jwt_handler.py -q
pytest tests/test_audit_store.py tests/test_audit_api.py -q

# Addon
cd MCBE-AI-Agent-addon
pnpm test
pnpm protocol:check
pnpm build

# 静态检查（如项目配置）
ruff check .
mypy services core config tools/audit
```

## 评审门禁

1. 里程碑 1-2 完成后：命令树、`@ai`、按玩家登录的单元测试通过；旧 `AGENT` 命令不再可用。
2. 里程碑 3-4 完成后：JSONL、数字 ID、失败回滚的单元测试通过；临时目录验证重连新会话与 `resume`。
3. 里程碑 5 完成后：审计 API 测试通过；用本地 SQLite 打开前端确认会话分组与多轮展示。
4. 里程碑 6 完成后：Addon `pnpm test` / `pnpm build` 通过；无 `sessionFiles` 残留。
5. 里程碑 7 完成后：全仓搜索干净、`pytest -q` 全绿、文档同步。

## 回退点

- 每个里程碑一个 Conventional Commit；独立 revert 不依赖后续里程碑。
- 数据格式变更（JSONL）与旧 JSON 不兼容；回退到旧版本时新 `.jsonl` 不会被读取，需明确告知。
- 认证格式变更后旧 `tokens.json` 不读；回退会要求重新登录。
- 审计 schema 未变；回退只影响 API/前端。

## 实机验证（未完成前如实标注）

- [ ] `/wsserver` 连接后 `READY_V2`；两名玩家共享连接，各自登录、`AI`/`@ai` 聊天、`AI 对话 list/new/resume`。
- [ ] 重连后自动登录、新会话、旧会话 `resume`。
- [ ] 流式中途断开：聊天显示错误，JSONL 不新增，审计有 error + 部分输出。
- [ ] DDUI 打开时显示宿主当前会话；游戏内切换后 DDUI 同步。
- [ ] 审计前端会话视图正确聚合多轮，无重复 trace。
- 无法实机时在任务记录中写「未实机验证」，不写成已通过。
