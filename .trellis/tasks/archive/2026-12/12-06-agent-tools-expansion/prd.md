# Agent 工具增强：命令、Wiki 与只读世界能力

## Goal

在 `refactor/agent-core` 的 MCBEWS/2 + Pydantic AI 2.x 架构上，恢复并收敛重构前
（`dev` 分支）最有价值的 Agent 工具：

1. 合并的 `run_command`（默认服务端原生执行，可选 Addon 执行），命令策略由宿主负责；
2. 优化后的 Wiki 工具（搜索 + 分页取页，2 个而不是 5 个）；
3. 只读世界工具：`get_look_block`、`get_inventory_snapshot`、`find_entities`。

方块写入工具（`place_block` / `fill_block` / `inspect_block` / `edit_blocks`）本轮不做。

## Requirements

- R1 `run_command(command, executor="server"|"addon")`：默认 `server`；`addon` 时宿主传
  当前绑定玩家；两条路径都先经过宿主命令策略。
- R2 宿主命令策略：配置化 denylist，默认沿用旧 SDK 列表；拒绝时返回结构化结果，不执行。
- R3 Wiki：`wiki_search(query, limit)` 与 `wiki_get_page(page_name, format, offset, max_chars)`；
  删除 health/exists/namespaces 工具；`use_cache`/`pretty` 不作为模型参数。
- R4 只读世界工具：玩家由宿主绑定，模型不能自由指定其他玩家；Addon 侧补齐
  `get_look_block`、`find_entities`，并解除 `get_inventory_snapshot` 拒绝桩。
- R5 结构化结果：工具返回 dict，包含 status 与可读 message；失败/未知/未执行要区分。
- R6 不引入审批流；写世界能力不在本轮范围。
- R7 所有新增能力有离线测试；Addon 侧用 vitest，Host 侧用 pytest + `FunctionModel`。
- R8 更新 `docs/dev/agent-tools-migration.md`、`prompts/system.md` 与相关 spec，记录新工具与边界。

## Acceptance Criteria

- [ ] `run_command` 在 server/addon 两种 executor 下行为明确，denylist 命中时不发请求。
- [ ] Wiki 两个工具可搜索、可翻页，API 不可用/页面不存在时返回结构化错误。
- [ ] `get_look_block`、`get_inventory_snapshot`、`find_entities` 可从 Agent 调用并返回真实结构。
- [ ] 产品 Addon 不再拒绝 `run_world_command` 与 `get_inventory_snapshot`。
- [ ] `pytest` 与 `MCBE-AI-Agent-addon` 的 `pnpm test` / `pnpm build` 通过。
- [ ] 未新增方块写入工具；未引入旧 Harness/审批兼容层。
- [ ] 文档与提示词列出新工具及「server 无玩家上下文」的限制。

## Constraints

- 只使用 MCBEWS/2；不恢复 MCBEWS/1、broker、Harness 或旧审批。
- SDK 不负责命令策略；策略在 Host。SDK 侧黑名单已移除（见迁移文档）。
- 服务端执行走 `NativeCommandClient`，没有 player 参数；`@s`/`~` 需要 `addon` executor。
- 身份只来自 `AgentDeps`，工具不接受任意 `target` 玩家名。
- `AgentApplication` 先于 SDK server 构造，新 Gateway 使用晚绑定（仿 `SnapshotBinding`）。

## Out of Scope

- `place_block` / `fill_block` / `inspect_block` / `edit_blocks`。
- 命令审批 UI、超时确认、幂等键。
- `send_*` 消息工具、`send_script_event`、`list_available_providers`、MC Wiki 的
  health/exists/namespaces 工具。
- MCP 工具集。
