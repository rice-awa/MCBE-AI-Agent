# 重构聊天触发、会话生命周期与审计会话视图

## Goal

把当前偏「命令驱动」的聊天机器人体验收敛成主流聊天 Agent 的体验：玩家用 `AI` 前缀或任意位置的 `@ai` 直接对话，上下文始终开启；每次重连自动开始新会话；每轮聊天自动落盘；DDUI 与游戏内聊天看到同一个会话；本地审计平台按会话而不是按 trace 平铺展示。

同时把命令触发从扁平 prefix/alias 重构成可维护的层级配置，方便后续增加多语言别名。

## 背景与已确认事实

- 命令前缀来自 `config.json` 的 `minecraft.commands`，由 SDK `CommandRegistry` 解析后进入 `services/gateway/hook.py:132`（`_dispatch`）。该 registry 只做整词前缀匹配，按插入顺序返回第一个命中（`mcbe-ws-sdk/src/mcbe_ws_sdk/command/registry.py:87-110`）。
- 当前普通聊天只有在 `PlayerRuntime.continuous_mode` 为真时才进入 Agent（`services/gateway/hook.py:175-179`）；`@AI` 是硬编码的单一标记（`services/gateway/hook.py:40`）。
- 登录只把 `ConnectionRuntime.authenticated` 置真（`services/gateway/command_handlers.py:162-173`），认证挂在连接上而不是玩家上；`JWTHandler` 的 token 生成/保存/校验在业务路径中没有调用者，`data/tokens.json` 是按连接 UUID 存的，重连后必然失配。
- 原生聊天 `PlayerMessageEvent` 只有 `sender`（玩家名）是可用的稳定身份；WebSocket 连接 id 是每次连接新生成的 `uuid4()`；MCBEWS/2 `identity` 元数据明确不用于授权；`Player.persistentId` 在当前稳定的 `@minecraft/server 2.8.0` 中不可用。
- 历史目前是 `data/conversations_v2/<player>/<conversation>.json`，每轮覆盖写整份 pydantic-ai `ModelMessages`，并按 `max_history_turns` 截断（`services/agent/history.py`）。重连继续旧上下文的三层原因：`active_conversation_id` 默认 `"default"`、`_load_history` 读取 `default.json`、Addon 持久化并回传旧的 `activeConversationId`。
- 审计是「一次 Agent run = 一条 `requests` 行 = 一个 trace」（`services/agent/application.py:133-162`、`services/agent/agent_core.py:130-133`）。本地库里没有重复请求行，也没有一个 trace 多个根 span；「同一会话显示多个 trace」是因为每个会话的多轮各自成 trace，而前端是扁平请求列表。
- `HostBusiness` 会在会话操作后发布 `session.changed`（`services/gateway/business.py:196-204`），但 `HostCommandHandlers` 不会，所以游戏内 `AI 对话 new/resume` 后 DDUI 不知道。
- DDUI 的会话列表使用 `switch` action（`MCBE-AI-Agent-addon/scripts/ui/panels/conversationListPanel.ts:96`），「更多」里还有保存/恢复/删除的会话文件面板（`sessionFilesPanel.ts`）；DDUI 历史来自 DynamicProperty 本地持久化，不会在打开时从 Host 同步。
- 当前工作分支 `refactor/agent-core`；`agent_color` 改动已提交为 `63db2ee feat(gateway): 支持配置 Agent 回复与错误颜色`。

## 已确认决策

1. **保留聊天前缀，新增 `@ai`**：默认根前缀从 `AGENT` 改为 `AI`；`@ai` 在消息任意位置出现即触发聊天，大小写不敏感；`@ai` 优先于命令。
2. **命令树**：配置采用稳定 ID + `aliases` 的层级结构，启动时编译成扁平命令表，最长/最深路径优先匹配；不修改 SDK 源码。
3. **默认命令面**：`#登录`、`AI 聊天`（`AI` 根节点本身也可触发）、`AI 对话 new|clear|resume|list`、`切换模型`、`帮助`。
4. **登录按玩家持久化**：认证状态归属玩家；登录成功后签发绑定玩家名的 JWT 并持久化，重连后第一条消息自动恢复；滑动续期；旧 `uuid → token` 文件不兼容。
5. **每次连接新会话**：新 WebSocket 连接中，每个玩家第一次交互时创建新的空会话；旧会话保留并可通过 `list` / `resume` 找回。
6. **数字 ID**：每个玩家独立编号，从 1 开始、不复用，持久化在会话文件头；`list` 展示数字 ID，`resume <数字>` 切换。
7. **`clear` 等价于 `new`**：切到新的空会话，旧会话不删除。
8. **JSONL 持久化**：每会话一个 JSONL，第一行会话头，之后每成功一轮追加一行；保存完整 pydantic-ai messages；保留完整聊天记录，不自动压缩。
9. **失败回滚**：流式失败/超时/取消不写 JSONL；失败与部分输出写入审计；上下文只保留上次成功的数据。
10. **旧对话不兼容**：`data/conversations_v2/**/*.json` 不读取、不迁移，新存储从零开始。
11. **审计会话视图**：保留「一轮一个 trace」，前端按 `(player, conversation)` 聚合会话，会话内展示轮次时间线；保留按请求查看的原始视图。
12. **DDUI 与聊天同步**：打开 DDUI 时从 Host 拉取当前 active 会话与历史；游戏内切换会话发布 `session.changed`；移除保存/恢复/删除面板。

## Requirements

### R1. 聊天触发与命令树

- `minecraft` 配置新增层级 `command_tree` 与 `chat_mentions`；删除旧的扁平 `commands` 形态。
- `command_tree` 每个节点包含 `aliases`、可选 `type`、可选 `description`/`usage`、可选 `children`；节点 key 是稳定 ID，不参与匹配。
- 启动时递归编译所有 `根别名 × 子别名 × …` 组合；按深度从深到浅、再按 token 长度从长到短排序后注册到 `CommandRegistry`；重复前缀直接报配置错误。
- 默认根别名：`AI`；默认聊天动作别名：`聊天`、`chat`、`聊`；默认对话动作别名：`对话`、`会话`、`conversation`、`conv`；子命令默认别名：
  - `new`：`new`、`新建`、`新`
  - `clear`：`clear`、`清空`、`清除`
  - `resume`：`resume`、`恢复`、`切换`、`switch`
  - `list`：`list`、`列表`
- `AI <内容>` 与 `AI 聊天 <内容>` 都进入聊天；`AI 对话 ...` 进入会话管理。
- 消息含 `chat_mentions` 中的任一标记（默认 `@ai`、`＠ai`，大小写不敏感）时，优先进入聊天：去掉标记；若剩余内容仍以任一聊天前缀开头，去掉最长匹配前缀；结果为空时回复用法。
- 普通聊天（既无 `@ai` 也无可识别命令）不触发 AI。
- 旧命令类型（`template`、`variable`、`mcp`、`broadcast`、`approve`、`run_command`）不在支持白名单内；旧本地 `config.json` 中残留时启动告警并忽略，不注册。

### R2. 登录与身份

- 认证状态从连接级迁移到玩家级：同一连接下 A 登录不影响 B。
- `#登录 <密码>` 成功后：
  - 将当前玩家标记为已认证；
  - 签发绑定玩家名的 JWT，写入 `storage.tokens_file`；
  - 返回成功提示。
- 每个玩家第一条入站消息（命令或聊天）先执行登录恢复：
  - `dev_mode` 直接认证；
  - 当前玩家已认证则通过；
  - 存在该玩家名且未过期的 token 则自动认证并滑动续期；
  - 否则要求 `#登录`。
- 旧 token 文件格式（列表，元素为 `{uuid, token}`）视为不存在；新的存储格式按玩家名索引。
- `host.chat.submit` 与 `host.session.request` 使用同一套按玩家认证判断。

### R3. 会话生命周期

- 新连接不继承 `"default"` 会话；每个玩家在本次连接第一次交互时创建一个新会话（内部 id 仍可为 `c-xxxxxxxx`）。
- `AgentApplication` 与 `HostSessionStore` 的 active 会话初始为空，不再默认 `"default"`。
- 客户端（DDUI）传入的 `conversation_id` 不作为 `host.chat.submit` 的权威来源；宿主使用本连接的 active 会话。显式 `resume` 才会改变 active 会话。
- `new` / `clear`：创建新的空会话并设为 active；旧会话保留。
- `resume <数字>`：按玩家数字 ID 找到会话并设为 active；找不到时返回错误并提示 `list`。
- `list`：列出该玩家所有会话，显示数字 ID、标题、轮次数、最后活动时间、当前标记；按最后活动时间倒序。
- 删除 `save` / `restore` / `delete` / `status` / `saved` 动作及对应命令。
- 会话切换（无论来自聊天命令还是 DDUI 请求）都发布 `session.changed`，payload 至少包含 `player_name`、`conversation_id`、`numeric_id`、`title`、`data`。

### R4. JSONL 存储

- 路径：`<storage.conversations_dir>/<safe_player>/<safe_conversation_id>.jsonl`。
- 第一行会话头：
  ```json
  {"kind":"meta","version":1,"player_name":"...","conversation_id":"...","numeric_id":1,"title":"...","created_at":"...","updated_at":"..."}
  ```
- 之后每成功一轮追加一行：
  ```json
  {"kind":"turn","version":1,"run_id":"...","timestamp":"...","user":"...","assistant":"...","usage":{"i":0,"o":0},"messages":[<ModelMessagesTypeAdapter JSON>]}
  ```
- 只在 `outcome.success` 时追加；失败、超时、取消不写。
- 加载时跳过损坏/半截行，读取所有 `turn` 行并按顺序拼接 `messages`；上下文裁剪仍在内存中按 `max_history_turns` 与 token 预算执行。
- 旧 `.json` 文件不读取；`list` 只返回 `.jsonl` 会话。
- 数字 ID 分配：读取该玩家已有会话头的最大 `numeric_id`，新会话取 `max + 1`；并发创建时在存储层串行化，避免重复。

### R5. 失败回滚与审计

- `run_agent` 在失败/超时路径保留已流出的部分文本（`partial_text`），随 `RunOutcome` 返回。
- `record_request_finished` 在失败时也写入 `output_text`（部分输出）与错误码/错误消息，状态为 `error`。
- JSONL 不写失败轮次；内存历史不被失败运行修改。
- 审计仍记录 `request.started` / `request.finished` / `request.failed`；不会因失败产生成功行。

### R6. 审计会话视图

- 新增会话聚合 API：
  - `GET /api/sessions`：按 `(player, conversation)` 聚合，返回标题、轮次数、最后活动时间、成功/失败数、token 合计；支持 `player`、`limit`、`offset`。
  - `GET /api/sessions/{player}/{conversation}`：返回会话概要 + 轮次列表（每轮对应一个 request/trace）。
- 前端默认以会话列表为主视图，展开/进入会话后显示轮次时间线；点某一轮进入现有的 Overview / Messages / Tools / Usage / Raw 详情。
- 保留 `/api/requests` 与「按请求」视图作为切换项。
- 会话标题取该会话最早一条请求的 `input_preview`；无输入时回落到 conversation id。
- 同一会话的多轮不再作为多条顶层重复记录展示；每轮仍是一个独立 trace。
- 失败轮次在时间线中显示失败状态；部分输出在轮次详情中可见。
- 前端实现允许使用 React 19 + Ant Design 6 + Vite 构建链，但构建产物必须是可由现有
  stdlib `tools/audit/server.py` 原样返回的单个 `tools/audit/static/index.html`；运行时
  不得新增 Node 服务，也不得依赖 CDN 或外部静态资源。SQLite、`/api/*` 与 SSE 契约不变。

### R7. DDUI 同步

- `switch` action 重命名为 `resume`；会话列表显示数字 ID（`#1` 形式）。
- 删除 `sessionFilesPanel`、「会话文件管理」入口、相关路由和测试；删除 `save` / `restore` / `delete` / `saved` 的 UI 调用。
- 打开 DDUI 时：
  - 调 `list` 获取宿主 active 会话与数字 ID；
  - 调新增的 `history` action 获取当前会话最近轮次，覆盖本地 bucket；
  - 宿主不可用时才回退到本地缓存，并给出连接状态提示。
- 收到 `session.changed` 时更新 active 会话，并异步重新拉取 `history`。
- 每轮 `text.done` / `text.failed` 后刷新宿主历史，确保游戏内聊天与 DDUI 显示一致。
- 设置面板中「清空本地显示记录」删除或改为「刷新显示」，避免与宿主权威历史冲突。

### R8. 文档与测试

- 更新 `README.md`、`docs/development.md`、`docs/audit-platform.md`、`config.example.json`、`CLAUDE.md` 中受影响的命令、存储、认证、审计描述。
- 更新 Python 测试、Addon Vitest、`tools/smoke/run_smoke.py` 与 `tools/smoke/README.md`。
- 新增/调整测试覆盖：命令树编译与冲突、`@ai` 清洗、按玩家登录与恢复、数字 ID、JSONL 追加/失败不追加、会话切换事件、审计会话 API、DDUI 同步。

## Acceptance Criteria

- [ ] `AI 你好`、`AI 聊天 你好`、`@ai 你好`、`你好 @ai`、`AI @ai 你好` 都提交同一段聊天内容 `你好`；`@AI`、`@Ai` 同样有效。
- [ ] `AI 对话 list`、`AI 会话 列表`、`Assistant conv list` 都能列出会话；`AI 对话 resume 2` 与 `AI 对话 切换 2` 都能切到数字 ID 2 的会话。
- [ ] `AI 对话 new` 和 `AI 对话 clear` 都创建新的空 active 会话；旧会话仍在 `list` 中，并可 `resume`。
- [ ] 同一连接下 Alice 登录后，Bob 仍被要求 `#登录`；Alice 重连后第一条消息自动恢复登录，不需要重新输入密码。
- [ ] 每次新连接中，玩家第一次聊天使用新的空上下文；旧会话历史不会进入 prompt，除非 `resume`。
- [ ] 每轮成功聊天后 JSONL 增加一行；流式失败/超时/断线取消不增加行，下一次成功轮次仍基于上次成功历史。
- [ ] 失败请求在审计中显示 `error` 且包含错误码/消息；如有部分输出，详情中可见。
- [ ] 审计前端以会话列表为主视图；同一会话的多轮显示在一个会话下，每轮对应一个 trace；不出现同一轮重复多条记录。
- [ ] 审计前端由 `tools/audit/web/` 构建为单个 `tools/audit/static/index.html`，由现有 stdlib `server.py` 原样返回；产物无外部 script/stylesheet URL，运行时不需要 Node；`pnpm typecheck` 与 `pnpm build` 通过。
- [ ] DDUI 打开时显示宿主当前 active 会话的历史；游戏内 `AI 对话 new` 后重新打开面板不再显示旧历史。
- [ ] `pytest`、`cd MCBE-AI-Agent-addon && pnpm test`、`pnpm build` 通过；未实机验证项明确标注。
- [ ] 全仓搜索不到 `AGENT 聊天`、`AGENT 对话`、`continuous_mode`、`AGENT 保存`、`AGENT 上下文`、`sessionFiles` 的活引用（历史归档/CHANGELOG 除外）。

## Out of Scope

- 不修改 `mcbe-ws-sdk` 源码；不引入 MCBEWS/1 或兼容层。
- 不迁移或读取旧 `data/conversations_v2/**/*.json`。
- 不保留 `continuous_mode`、`AGENT 保存`、`AGENT 上下文`、`save/restore/delete/status/saved`。
- 不把所有普通聊天默认送给 AI；必须使用 `AI` 前缀或 `@ai`。
- 不把多轮合并成一个 trace；trace 粒度仍为一轮。
- 不做自动摘要、向量记忆、写世界工具或审批。
- 不做 JSONL 自动压缩/轮转。
- ~~不引入 Web 框架；审计前端继续使用 stdlib HTTP + 单页静态文件。~~
  **已被本任务的新决策取代**：允许 React 19 + Ant Design 6 + Vite 构建链；运行时仍由
  stdlib HTTP 提供单个静态 `index.html`，不新增 Node 服务，不依赖 CDN。
- 不新增或替换审计后端服务：继续使用 stdlib HTTP + SQLite 与现有 `/api/*` 契约；前端
  构建链只用于生成静态产物。

## Risks and Deferred Items

- **玩家名作为登录凭据**：同一世界内玩家名由原生事件提供，但不具备密码学强度；这是当前服务端唯一稳定标识。若未来 Addon 能提供经过授权的持久 ID，可替换 token 键。
- **命令别名组合增长**：默认规模只有几十个前缀；后续语言很多时需在编译期加数量上限和冲突提示。
- **JSONL 无限增长**：已确认保留完整记录；长期运行需要人工归档，后续可另立压缩/轮转任务。
- **审计 schema**：会话聚合基于现有 `player` + `conversation` 字段，不新增表；如果未来需要会话级连接 id，需要另做 schema 迁移。
- **DDUI 同步延迟**：打开面板时先拉 `history`，网络/桥接慢时会短暂等待；需要保留本地缓存回退和超时提示。

## Open Questions

无。产品、范围、兼容性和验收决策已确认。
