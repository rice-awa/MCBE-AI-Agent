# Agent 工具迁移记录（dev → refactor/agent-core）

> 目的：记录重构前 `dev` 分支的 Agent 工具全集、旧执行链路与 Addon 能力映射，
> 作为后续逐项迁移的参照。本文是历史记录，不代表当前架构承诺这些工具都会回归。

## 来源与版本

- 旧实现分支：`dev`，tip `c8a4300`（重构提交 `67413d4` 删除了旧工具与 Harness）。
- 旧依赖：`pydantic-ai~=1.94.0`、`mcbe-ws-sdk>=0.2.1,<0.3.0`（MCBEWS/1）。
- 当前依赖：`pydantic-ai==2.77.0`、`mcbe-ws-sdk==0.4.1`（MCBEWS/2）。
- 旧工具全部定义在 `services/agent/tools.py`，风险/意图元数据在
  `services/agent/harness/catalog.py`。

旧工具不能逐行照搬：注册方式从 `@chat_agent.tool` 变为 `Agent(tools=[...])`，
出站通道从 MCBEWS/1 `commandRequest` 代理变为 MCBEWS/2 `NativeCommandClient` /
Addon capability，审批框架已整体删除。

## 旧工具全集（21 个）

行号均指 `dev` 分支的 `services/agent/tools.py`；catalog 行号指
`dev:services/agent/harness/catalog.py`。

| # | 工具 | 职责 | 参数 | 只读/副作用 | 旧审批 | 返回形态 | 依赖 | 定义行 | catalog |
|---|---|---|---|---|---|---|---|---|---|
| 1 | `run_minecraft_command` | 执行单条基岩版命令 | `command: str` | 可能写世界 | 命令根命中审批/硬拒绝表时拦截；**其他命令根自动允许** | 文本 | 宿主 broker → `RunCommandOutbound` → 原生 `commandRequest` | 180 | 81 |
| 2 | `run_minecraft_commands` | 批量执行命令 | `commands: list[str]`，上限 20 | 可能写世界 | 同单条；>20 直接拒绝 | 逐条文本 | 同上 | 230 | 91 |
| 3 | `send_game_message` | tellraw 普通消息 | `message`，`broadcast=False` | 展示副作用 | 无 | 文本 | `run_command` | 298 | 101 |
| 4 | `send_colored_message` | 彩色 tellraw | `message`，`color`，`broadcast=False` | 展示副作用 | 广播需审批 | 文本 | `run_command` | 343 | 111 |
| 5 | `send_title_message` | 标题/副标题 | `title`，`subtitle`，淡入/停留/淡出，`broadcast` | 展示副作用 | 广播需审批 | 文本 | 3 条 `title` 命令 | 391 | 121 |
| 6 | `send_actionbar_message` | Actionbar 提示 | `message`，`broadcast` | 展示副作用 | 无 | 文本 | `run_command` | 451 | 131 |
| 7 | `send_script_event` | 发送 `/scriptevent` | `content`，`message_id` | 脚本事件副作用 | 需审批（MEDIUM） | 文本 | `run_command` | 496 | 141 |
| 8 | `mcwiki_search` | 搜索 Minecraft 中文 Wiki | `query`，`limit=10`，`namespaces`，`use_cache`，`pretty` | 只读 | 无 | 文本摘要 | HTTP `mcwiki_base_url` | 547 | 151 |
| 9 | `mcwiki_get_page` | 读取 Wiki 页面 | `page_name`，`format`，`use_cache`，`include_metadata`，`pretty`，`max_chars=2000` | 只读 | 无 | 文本 | HTTP `/api/page` | 635 | 161 |
| 10 | `mcwiki_check_page_exists` | 页面存在性 | `page_name` | 只读 | 无 | 文本 | HTTP `/exists` | 775 | 171 |
| 11 | `mcwiki_check_health` | Wiki 服务健康 | 无 | 只读 | 无 | 文本 | HTTP `/health` | 848 | 181 |
| 12 | `mcwiki_list_namespaces` | 命名空间映射 | 无 | 只读 | 无 | 文本 | HTTP `/api/search/namespaces` | 910 | 190 |
| 13 | `list_available_providers` | 列出 provider | 无 | 只读 | 无 | 文本 | 本地 settings | 969 | 199 |
| 14 | `get_player_snapshot` | 玩家快照 | `target="@a"` | 只读 | 无 | JSON 文本 | Addon `get_player_snapshot` | 985 | 208 |
| 15 | `get_look_block` | 视线命中方块 | `target`，`max_distance`，`include_liquid/passable/details` | 只读 | 无 | JSON | Addon `get_look_block` | 1009 | 219 |
| 16 | `get_inventory_snapshot` | 背包快照 | `target="@a"` | 只读 | 省略/`@a` 需审批；本人免审批 | JSON | Addon `get_inventory_snapshot` | 1073 | 239 |
| 17 | `find_entities` | 附近实体 | `entity_type`，`radius=32`，`target="@s"` | 只读 | 查他人/全体需审批 | JSON | Addon `find_entities` | 1097 | 249 |
| 18 | `run_world_command` | 经 Addon 执行命令 | `command` | 写世界 | 需审批（HIGH） | JSON `{output, successCount}` | Addon `run_world_command` | 1127 | 259 |
| 19 | `inspect_block` | 单点/区域方块查询 | `target`（单点或双角点） | 只读 | 无 | JSON | Addon `inspect_block` | 1156 | 269 |
| 20 | `place_block` | 单格写方块 | `pos`，`block`，`expect="air"`，`states` | 写世界 | 需审批（HIGH） | JSON | Addon `edit_blocks(mode=place)` | 1176 | 283 |
| 21 | `fill_block` | 区域填充 | `from`，`to`，`block`，`expect="air"`，`states` | 写世界 | 需审批（HIGH） | JSON | Addon `edit_blocks(mode=fill)` | 1218 | 299 |

另有 MCP 动态工具集（`dev:services/agent/mcp.py`）。MCP 工具不在静态目录中，
未编目且不在 allowlist 时 DENY；本次不纳入迁移范围。

## 旧执行链路

| 组件 | 位置 | 职责 |
|---|---|---|
| 注册入口 | `dev:services/agent/core.py:322-360` | `ChatAgentManager._create_agent()` 建 `Agent(capabilities=[HarnessCapability], toolsets=MCP)`，再注册内置工具 |
| 工具定义 | `dev:services/agent/tools.py:173-1268` | 21 个 `@chat_agent.tool`；结果统一字符串化 |
| 目录真相源 | `dev:services/agent/harness/catalog.py` | `intent/risk/when_to_use/preview`，`POLICY_VERSION` |
| 执行边界 | `dev:services/agent/harness/execution.py` | `HarnessCapability` 包装全部工具；预检 → 幂等缓存 → 回退拦截 → `PolicyEngine.decide()` → 执行 → 审计 |
| 审批存储 | `dev:services/agent/harness/approvals.py:2392` | `PendingApprovalStore`，按 `(connection, player, conversation, approval_id)`，TTL 120s |
| 审批交互 | `dev:services/agent/worker.py:2198-2405` | 落库 `DeferredToolRequests`，提示 `AGENT 同意\|拒绝` |
| 审批命令 | `dev:services/gateway/command_handlers.py:987-1363` | 记录决策，恢复 run |
| 进程组件 | `dev:services/agent/runtime.py:656-723` | 持有审批存储、MCPManager、审计 writer |
| MCP | `dev:services/agent/mcp.py:487-623` | 动态 `MCPServer*` toolset |

关键旧语义：

- `run_minecraft_command` 的审批是“命令根命中特判表才拦截”，其余根自动允许；
  这在当前标准下偏松，不应照搬。
- `place_block`/`fill_block` 审批恢复只携带 `{plan_id}`，由
  `HarnessCapability.wrap_tool_validate()` 还原冻结参数。
- 方块编辑失败且禁止回退后，Harness 阻止模型改用 `setblock/fill/clone` 命令回退。

## 旧 Addon 能力映射

`dev:MCBE-AI-Agent-addon/scripts/bridge/capabilities/registry.ts` 注册了 8 个能力：

| 能力 | 产品 Addon 旧实现 | 当前 SDK 0.4.0 | 当前产品 Addon |
|---|---|---|---|
| `get_player_snapshot` | `getPlayerSnapshot.ts` | 默认注册 | 可用 |
| `get_inventory_snapshot` | `getInventorySnapshot.ts` | 默认注册 | 可用（SDK 默认） |
| `find_entities` | `findEntities.ts` | 无 | 已移植并注册 |
| `run_world_command` | `runWorldCommand.ts` | 导出，产品注册 | 已注册 |
| `get_look_block` | `getLookBlock.ts` | 无 | 已移植并注册 |
| `inspect_block` | `blocks/inspect.ts` | 无 | 无 |
| `edit_blocks` | `blocks/{place,batch,fill}.ts` | 无 | 无 |
| `get_capabilities` | `getCapabilities.ts` | 无 | 无 |

旧方块能力还包括 `blocks/{coords,dimensions,multiblock,protect,repair,snapshot,common,types}.ts`，
以及测试 `dev:MCBE-AI-Agent-addon/tests/bridge/blocks/*.test.ts`、
`getLookBlock.test.ts`、`commandSafety.test.ts`。迁移方块工具时这些文件是主要来源。

## 当前架构差异

| 维度 | dev | 当前 |
|---|---|---|
| 工具注册 | `@chat_agent.tool` + Harness wrapper | `Agent(tools=[...])`（工具列表由 `ToolManager` 给出），`AgentDeps` 注入身份 |
| 命令执行 | 宿主 broker → MCBEWS/1 `commandRequest` | `NativeCommandClient`（原生 `commandRequest`）或 Addon `run_world_command` |
| Addon 协议 | MCBEWS/1 | MCBEWS/2 `v2.request` |
| 审批 | 完整审批流 | 已删除，未重建 |
| 结果形态 | 统一字符串化 | 结构化 dict，模型自行解释 |
| 身份 | 工具参数可传 `target` | 玩家由宿主绑定，模型不能自由选玩家 |
| 工具目录 | `harness/catalog.py` | 无（提示词描述工具用法） |

当前可用的原生命令入口：

- `mcbe-ws-sdk/src/mcbe_ws_sdk/gateway/commands.py:33` `NativeCommandClient.run()`
- 每连接实例：`gateway/runtime.py:89`，挂在 `ConnectionState.command_client`
  （`gateway/connection.py:106`），通过 `ConnectionManager.get_connection(id)`
  （`gateway/connection.py:272`）取得。
- 该路径以 WebSocket 连接对应的玩家身份执行原生命令，**没有 player 参数**。

## 迁移建议

| 旧工具 | 建议 | 说明 |
|---|---|---|
| `run_minecraft_command` + `run_minecraft_commands` + `run_world_command` | **合并为 `run_command`** | `executor="server"`（默认，`NativeCommandClient`）/ `"addon"`（`run_world_command`）；批量不保留 |
| `get_look_block` | 迁移 | 只读，需从 dev Addon 移植 handler |
| `get_inventory_snapshot` | 迁移 | 只读，SDK 已实现，删除产品拒绝桩 |
| `find_entities` | 迁移 | 只读，建议只允许本人/显式路径，移植 handler |
| `inspect_block` | 随方块工具一起延后 | 只读但依赖 blocks 目录移植 |
| `place_block` / `fill_block` | 延后到审批设计完成 | 写世界，体积/保护边界必须先定 |
| `mcwiki_search` / `mcwiki_get_page` | **优化后迁移** | 5 个 Wiki 工具压缩为 2 个，见下文 |
| `mcwiki_check_page_exists` | 删除 | 搜索/取页失败即可判断 |
| `mcwiki_check_health` | 删除 | 运维关注点，不是模型工具 |
| `mcwiki_list_namespaces` | 删除 | 静态表；需要时在参数说明里给出常用值 |
| `send_*`（5 个） | 删除 | Agent 正文已走 `host.events → delivery.py`，再拼命令会重复/乱序 |
| `send_script_event` | 删除 | MCBEWS/2 已改用 packet |
| `list_available_providers` | 删除 | 切模型是玩家命令，不是 Agent 职责 |

### 迁移状态（2026-12-06）

已落地到当前分支：

| 当前工具 | 文件 | 状态 |
|---|---|---|
| `get_player_snapshot` | `services/agent/tools/world.py` | 保留 |
| `get_look_block` | `services/agent/tools/world.py` + Addon `getLookBlock.ts` | 已迁移 |
| `get_inventory_snapshot` | `services/agent/tools/world.py` | 已迁移（SDK 默认能力） |
| `find_entities` | `services/agent/tools/world.py` + Addon `findEntities.ts` | 已迁移 |
| `run_command` | `services/agent/tools/command.py` + `V2WorldGateway` | 已合并迁移 |
| `wiki_search` / `wiki_get_page` | `services/agent/tools/wiki.py` + `services/agent/wiki.py` | 已优化迁移 |

上表的工具定义已集中到 `services/agent/tools/` 包，由 `manager.py` 的 `TOOL_REGISTRY` /
`ToolManager` 统一注册；`agent.enabled_tools` / `agent.disabled_tools` 可在配置期启用或
禁用其中任意工具（改 `config.json` 后重启）。工具函数体与 docstring 只做了位置迁移。

下轮再做：`inspect_block`，以及 `place_block` / `fill_block`（需先设计审批与
体积/保护边界）。`send_*`、`send_script_event`、`list_available_providers`、
`mcwiki_check_*` / `mcwiki_list_namespaces` 按上表删除，不迁移。

## Wiki 工具优化依据（2026-12-06 实际探测）

服务：`https://mcwiki.rice-awa.top`（`/health` 返回 healthy）。

| 端点 | 实测 |
|---|---|
| `GET /api/search?q=信标&limit=3` | 返回 `title/url/snippet/namespace`，snippet 可直接用 |
| `GET /api/page/{name}?format=wikitext` | 「信标」wikitext 13,242 字符，约 21.9 KB |
| 同上 `format=markdown` | 20,341 字符，约 39.4 KB，含图片 URL/表格标记 |
| `GET /api/page/{name}/exists` | 返回 `pageName/exists/pageInfo` |
| `GET /api/search/namespaces` | 返回完整数字 ID 映射（静态） |

建议只保留两个工具：

1. `wiki_search(query, limit=5)` — 返回标题、URL、200 字内 snippet；不暴露
   `use_cache` / `pretty` / `namespaces`。
2. `wiki_get_page(page_name, format="wikitext", offset=0, max_chars=4000)` —
   返回 `title/url/total_chars/content/next_offset`；按 `offset` 分页读取，
   避免一次把 13k+ 字符塞进上下文。

`format` 默认 `wikitext`；`markdown` 仅在明确需要时使用。`use_cache` 由宿主
HTTP 客户端/服务端缓存决定，不作为模型参数；`pretty` 是调试开关，删除。

## SDK 黑名单移除记录（2026-12-06）

已从 `mcbe-ws-sdk`（独立仓库）移除 Addon 侧命令策略，提交 `367390c`，
tag `v0.4.0`，release workflow `47609568829`：

- 删除 `addon/scripts/bridge/capabilities/commandSafety.ts`（denylist、entrypoint 解析）。
- `runWorldCommand.ts` 改为纯执行通道：`handleRunWorldCommand(payload: {command?, player?})`，
  不再接受 `allowlist` 参数。
- 更新 `addon/tests/*`、README、`docs/extension-authors*`、`docs/getting-started*`、
  `examples/addon-server/README*`、`AGENTS.md`、`CHANGELOG.md`（Unreleased）。
- 离线检查：`npm --prefix addon test`（163 passed）、`typecheck`、`lint`、
  `mkdocs build --strict` 均通过；未做实机 smoke。
- 兼容性：`handleRunWorldCommand` 第二参数被移除，属于破坏性变更，已按 minor
  版本发布为 `0.4.0`；SDK Addon 的 manifest 同步升到 `[1,1,2]`（产品 Addon 仍为
  `[2,6,0]`）。

由此，`run_command` 的两条执行路径都必须由宿主在调用前决定策略；SDK 不再提供兜底过滤。

## 已决问题与遗留项

已决（2026-12-06）：

1. “服务端执行”即 `NativeCommandClient` 的原生 `commandRequest`，以连接玩家身份执行；
   Addon 路径可以传 `player`。`run_command` 用 `executor` 参数显式选择，默认 `server`。
2. 同一连接多玩家身份暂不额外校验：两条通道都不接受模型自选 `player`（Addon 路径也
   固定使用 `AgentDeps.player_name`）。需要跨玩家操作时再设计审批。
3. 命令策略放在宿主工具层：`services/agent/command_policy.py` +
   `agent.command_denylist`。本轮不做审批，宿主 denylist 是唯一防线。
4. SDK 已按独立仓库流程发布 `v0.4.0`；主仓库依赖升级后只消费公开 API。

遗留：

- Wiki 服务是否长期可用/是否自建；页面分页默认大小是否需要按模型上下文预算调整。
- 未做实机 MCBE smoke；自动化测试通过不等于实机通过。
