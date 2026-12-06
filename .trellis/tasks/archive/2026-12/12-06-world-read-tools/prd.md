# 只读世界工具：look_block / inventory / entities

## Goal

恢复三个只读世界能力，并保持「玩家由 Host 绑定」的身份设计：

- `get_look_block`：当前玩家视线命中的方块；
- `get_inventory_snapshot`：当前玩家背包；
- `find_entities`：以当前玩家为中心检索实体。

## Requirements

- R1 新增 `services/agent/tools_world.py`：
  - `async def get_look_block(ctx, max_distance: int = 8,
    include_liquid_blocks: bool = False, include_passable_blocks: bool = False) -> dict`
    - `max_distance` 1..32；Host 固定传 `ctx.deps.player_name`。
  - `async def get_inventory_snapshot(ctx) -> dict`（无参数）。
  - `async def find_entities(ctx, entity_type: str, radius: int = 32) -> dict`
    - `radius` 1..128；空 `entity_type` → `not_executed`。
  - 全部返回 `WorldQueryOutcome.as_tool_result()`。
- R2 Addon 移植（从 `dev` 分支）：
  - `MCBE-AI-Agent-addon/scripts/bridge/capabilities/getLookBlock.ts`
  - `MCBE-AI-Agent-addon/scripts/bridge/capabilities/findEntities.ts`
  - 适配 MCBEWS/2 `CapabilityHandler(payload)`：不依赖 ScriptEvent；玩家由 payload `target` 指定。
  - 在 `bootstrap.ts` 用 `registerCapability("get_look_block", ...)`、
    `registerCapability("find_entities", ...)` 注册。
- R3 删除 `bootstrap.ts` 的 `get_inventory_snapshot` 拒绝桩，使用 SDK 默认 handler。
- R4 测试：
  - `tests/test_tool_world_read.py`：三个工具的调用、参数边界、gateway 结果映射。
  - Addon：从 dev 移植 `getLookBlock.test.ts`、`findEntities.test.ts`，改为新 handler 签名。
- R5 不修改共享基座文件（`contracts.py`、`agent_gateway.py`、`tools.py`、`agent_core.py`）。

## Acceptance Criteria

- [ ] 三个工具可被 Agent 调用，返回 `{status,target,message,data?}`。
- [ ] 模型无法通过参数查询其他玩家；Host 始终使用 `AgentDeps.player_name`。
- [ ] 产品 Addon 注册 `get_look_block` / `find_entities`，且 `get_inventory_snapshot` 不再被拒绝。
- [ ] `pytest tests/test_tool_world_read.py`、`cd MCBE-AI-Agent-addon && pnpm test` 通过。
- [ ] 未引入方块写入能力。

## Constraints

- 不移植 `blocks/**`、`inspect_block`、`edit_blocks`。
- 不恢复旧 `@a`/任意 target 语义。
- Addon handler 返回 `{ok:true,payload}` 或 `{ok:false,error:{code,message}}`。
