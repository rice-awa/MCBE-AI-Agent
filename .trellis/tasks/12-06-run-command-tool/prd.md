# run_command 合并工具与宿主命令策略

## Goal

把旧 `run_minecraft_command` / `run_minecraft_commands` / `run_world_command` 收敛为一个
`run_command(command, executor)` 工具：默认服务端原生执行，可选 Addon 执行；命令策略由
Host 负责，SDK/Addon 不再过滤。

## Requirements

- R1 新增 `services/agent/command_policy.py`：
  - `command_entrypoints(command)`：去前导 `/`，按 `;`/换行切段，取每段首词；遇到 `run` 追加其后的词。
  - `find_denied_command(command, denylist)`：大小写不敏感；返回第一个命中项或 `None`。
- R2 新增 `services/agent/tools_command.py`：
  - `async def run_command(ctx, command: str, executor: Literal["server","addon"]="server") -> dict`
  - 空命令/非法 executor → `not_executed`；
  - 命中 denylist → `{ok:false, status:"denied", executor, command, message}`，不调用 gateway；
  - 否则调用 `ctx.deps.world.run_command(...)`，返回 `CommandOutcome.as_tool_result()`。
- R3 产品 Addon：
  - `scripts/bridge/sdk.ts` 导出 `handleRunWorldCommand`；
  - `scripts/bootstrap.ts` 删除 `run_world_command` 拒绝桩，改为 `registerCapability`
    注册 SDK handler（`replace: true` 不影响其他能力）；
  - 保留 `get_inventory_snapshot` 拒绝桩（由子任务 C 处理）。
- R4 测试：
  - `tests/test_command_policy.py`：entrypoint 解析、`execute as @a run say x`、大小写、空命令。
  - `tests/test_tool_run_command.py`：denied 不发请求；server/addon 结果映射；gateway 异常。
  - Addon 侧测试确认 `run_world_command` 被注册且 handler 可执行（复用现有 bootstrap 测试模式）。

## Acceptance Criteria

- [ ] `run_command` 在 server/addon 两种 executor 下调用正确的 gateway 方法。
- [ ] denylist 命中时 gateway 未被调用，返回 `denied`。
- [ ] 空命令、非法 executor、gateway 超时/关闭都有结构化结果。
- [ ] 产品 Addon 的 `run_world_command` 不再返回 `UNSUPPORTED_CAPABILITY`。
- [ ] `pytest tests/test_command_policy.py tests/test_tool_run_command.py` 与
      `cd MCBE-AI-Agent-addon && pnpm test` 通过。

## Constraints

- 不修改 `services/agent/contracts.py`、`agent_gateway.py`、`tools.py`、`agent_core.py`
  （共享基座由主代理先落地）。
- 不恢复批量命令工具；一次只执行一条。
- 不在 SDK/Addon 里做 denylist；策略只在 Host。
- 不做审批。
