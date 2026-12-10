# SAPI 查询与动态 JS Skill / MCP

## Goal

让模型在编写动态 JS 前能查到当前游戏版本的 `@minecraft/server` 真实 API，并通过一个随仓库发布的 Skill 学会安全使用 `execute_js` / `subscribe_js`。内置 MCP 使用 `https://sapi.dogelake.cn/mcp`（sapi-docs），Skill 由本仓库编写，重点写注意事项与可用示例。

这是父任务 R4 的落地方式：原 PRD 的“本地 d.ts 索引 + 不恢复 MCP”被本任务显式替换为“MCP 查询 + Skill”，因为用户要求优先复用 pydantic-ai 的 MCP / Skills 接口。

## 已确认约束

- MCP 复用 pydantic-ai V2 的 `MCPToolset`（streamable HTTP 与 stdio 两种 transport），不自造 JSON-RPC 客户端。
- Skill 复用 `pydantic_ai_harness.skills.Skills`（延迟加载；operator 权限下模型通过 `load_capability` 加载），不自造技能加载器。
- 内置 MCP 默认 `https://sapi.dogelake.cn/mcp`（HTTP）；配置同时支持用户追加 `stdio` server（`command` / `args` / `env` / `cwd`），两类 transport 共用同一份接入与探测逻辑。
- Skill 随仓库发布，目录 `skills/dynamic-js/SKILL.md`；内容必须包含：前置条件、查询 SAPI 的顺序、`execute_js` / `subscribe_js` 的硬约束、至少 4 个通过 guards 的示例。
- 依赖真实 API Key 做一次端到端冒烟：真实模型 → MCP 查询 → `execute_js` → 设备回包。
- MCP 不可用时不能拖垮聊天：启动探测失败时记警告并跳过 MCP，`info` 明确显示不可用；不影响既有工具。
- 默认开启还是关闭：默认 `enabled=true`（用户要求内置），但配置可关；关闭时零网络请求。
- 更新 `CLAUDE.md` / spec 中“MCP 已删除、不恢复 MCP”的旧约束，改成“仅内置 sapi-docs MCP，只读查询”。

## Requirements

### R1 MCP 配置与接入

- `agent.mcp`（Pydantic，`extra="forbid"`）：`enabled`（默认 true）与 `servers` 列表。
- 每个 server：`name`（唯一，作为 `toolset_id`）、`transport`（`http` | `stdio`）、`enabled`。
  - `http`：`url`（默认内置 sapi-docs）、`timeout_seconds`。
  - `stdio`：`command`、`args`、`env`、`cwd`、`timeout_seconds`。
  - 两种 transport 互斥字段必须校验；缺字段/多字段在启动边界失败。
- 默认 `servers` 包含一个 `sapi_docs` HTTP server（`https://sapi.dogelake.cn/mcp`）。
- `build_agent` 通过 `toolsets=[MCPToolset(...), ...]` 接入；不得复制 MCP 协议代码。
- 逐个 server 做有界启动探测；失败的 server 记结构化 warning 并跳过，其余 server 与聊天不受影响；`python cli.py info` 显示每个 server 的状态与工具名。
- **非阻塞**：MCP 连接/探测/工具调用全部走 pydantic-ai 的异步按 run 生命周期；不得在事件循环里做同步阻塞 I/O、不得 `asyncio.run`、不得让 MCP 连接或探测拖住 `serve` 启动或一条聊天轮次。
- **失败降级**：MCP server 不可达、超时或工具报错时，模型收到结构化工具错误或该 server 被跳过；聊天、已有工具与动态 JS 执行保持可用。优先使用 `MCPToolset` 自带的超时/错误语义，不自造重试循环。
- MCP 工具调用失败应作为工具错误交给模型（`tool_error_behavior` 选择合理值），不把异常抛到聊天终态。
- 关闭 `agent.mcp.enabled` 或单个 server 的 `enabled=false` 时：不构造 client、不发起连接、不显示该 server 的工具。

### R2 Skill

- `skills/dynamic-js/SKILL.md`（Agent Skills 格式，YAML frontmatter：`name` / `description` / `when_to_use`）。
- 内容覆盖：
  - 何时用 `execute_js`、何时用 `subscribe_js`、何时用现有只读工具/命令。
  - 先查 SAPI：`resolve_versions` 用当前游戏版本，`search_docs` / `get_symbol` / `get_examples` 确认 API；不要凭记忆写 API。
  - 硬约束：仅管理员；默认关闭；禁 `import`/`export`/`eval`/`Function`/`while`/`do`/C 风格 `for`；循环用 `ctx.repeat`（≤256），延时用 `ctx.after`；结果 4 KiB、日志 20×200、最多 8 帧。
  - 世界写入与多玩家：写世界前说明影响；多玩家时按玩家文件夹组织工作区文件（共享上层才放根目录），具体结构由模型设计。
  - 订阅：key 幂等、上限 32、只支持 `afterEvents`、回调异常被吞、playerLeave 清理、`/reload` 后失效。
  - 失败语义：`UNKNOWN` 表示可能已执行，不要自动重试有副作用的代码。
  - 至少 4 个示例：读取玩家位置/维度、生成实体、放置方块、订阅 `world.afterEvents.playerSpawn`；示例必须通过共享 guards。
- 通过 `Skills(directories=["skills"], workspace=LocalWorkspaceBackend(<repo>))` 接入；Skill 正文不常驻系统提示，由模型按需通过 `load_capability` 加载。

### R3 提示词与工具协同

- 系统提示词增加一句：SAPI 行为/签名不确定时先用 sapi-docs MCP 查询；动态 JS 任务先加载 `dynamic-js` Skill。
- `execute_js` 的 docstring 指向 Skill，但不复制整段内容。
- 工具名冲突检查：MCP 工具与本地工具重名时启动失败并指出冲突。

### R4 真实冒烟

- 用真实 provider key 启动 Host，MCP 开启，设备进入世界。
- 对话要求模型：查 `world.getAllPlayers` 或 `getDimension` 的签名 → 调用 `execute_js` 返回一个无害值。
- 证据：MCP 工具调用记录（审计/日志）、`execute_js` 成功结果、设备聊天回复、JSONL 轮次。
- MCP 不可达时如实标 `NOT VERIFIED`，不得用本地 mock 冒充实机。

### R5 文档与契约

- 更新 `CLAUDE.md`：工具/依赖、`agent.mcp` 配置、MCP 边界、Skill 位置。
- 更新 `.trellis/spec/backend/`（配置、工具）与 `docs/mcbe-dynamic-js-eval.md`（R4 改为 MCP + Skill）。
- `config.example.json`、`python cli.py info`、相邻测试同步。
- `requirements.txt` 显式声明 MCP 依赖（`fastmcp` 或等价 pydantic-ai extra）。

## Acceptance Criteria

- [ ] `agent.mcp.enabled=false` 时无 MCP 连接、无 MCP 工具、`info` 显示关闭。
- [ ] 默认配置下 `info` 显示 sapi-docs 地址与探测结果；探测失败不影响 Host 启动。
- [ ] `skills/dynamic-js/SKILL.md` 可被 `Skills` 解析；`load_capability` 能列出并读到正文。
- [ ] Skill 中所有代码示例通过 Host/Addon 共享 guards（pytest 逐条断言）。
- [ ] 离线测试覆盖配置、MCP 开关、Skill 解析、工具名冲突；不请求真实网络。
- [ ] 真实 API 冒烟完成并留证据；未实测项明确标注。
- [ ] `CLAUDE.md` / spec / config 示例三处一致，旧“不恢复 MCP”约束已更新。

## Non-goals

- 不做 MCP 服务器管理 UI、不做任意第三方 MCP 市场、不做 MCP 写入工具。
- 不恢复旧 MCP 运行时/配置面；只提供 `agent.mcp.servers` 的静态配置（内置 sapi-docs HTTP，可加 stdio）。
- 不把整份 d.ts 或 MCP 工具全量结果塞进上下文；结果体积由 MCP 与提示词共同约束。
- 不做 Skill 市场；只随仓库发布一个 `dynamic-js` Skill。

## Risks

| 风险 | 处理 |
|---|---|
| sapi-docs MCP 不可达 / 超时 | 启动探测失败即跳过；聊天不受影响；`info` 明示 |
| MCP 工具结果过大 | Skill 要求按 symbol/关键词查询；必要时给 MCPToolset 加结果裁剪（优先用 pydantic-ai 已有选项） |
| 模型跳过查询直接写 API | Skill 与系统提示词双重强调；冒烟检查实际 MCP 调用 |
| Skill 示例触发 guards | pytest 直接复用共享夹具断言示例代码 |
| 默认开启导致离线测试联网 | 测试显式关闭 `agent.mcp.enabled`；默认探测有超时且失败即跳过 |
