# 实施计划

## 0. 基线

- 分支：`feature/audit-tool-status-naming`（从 `origin/dev` 切）。
- 基线命令：`pytest -q`、`cd tools/audit/web && pnpm typecheck`。

## 1. D1 审计状态判定（独立可交付）

- [ ] `tools/audit/trajectory.py`：`tool_status()` 改为 `ok` 权威（见 `design.md` D1）。
- [ ] `tests/test_audit_trajectory.py:769`：补 `{"ok": True, "status": "executed"} == "OK"`、
      `{"ok": False, "status": "rejected"} == "ERROR"`、`{"status": "failed"} == "ERROR"` 三条断言。
- [ ] 用真实库回归：`build_trajectory` 对 `9e2054a0…` 的 `execute_js` 返回 `ok`。

验证：`pytest tests/test_audit_trajectory.py tests/test_audit_api.py -q`

## 2. D2 `read_skill`

- [ ] 新增 `services/agent/tools/skills.py`：`read_skill(ctx, name)`，返回
      `{"ok": true, "status": "loaded", "name": ..., "instructions": ...}`；未知名字
      `{"ok": false, "reason": "UNKNOWN_SKILL", "message": ..., "available": [...]}`。
- [ ] `services/agent/tools/deps.py`：`AgentDeps.skills: Mapping[str, str]`（默认空映射）。
- [ ] `services/agent/tools/manager.py`：`TOOL_REGISTRY` 加 `read_skill`（常开，与 wiki 同级）。
- [ ] `services/agent/skills.py`：更新 docstring（只做解析，不再作为 capability 挂载）；
      新增 `skill_catalog_text(catalog)` 生成「- 名称：描述」段落。
- [ ] `services/agent/application.py`：
      - `__init__` 记 `self._base_instructions`，`self._skills = {}`；
      - `start()` 解析 catalog 后填 `self._skills`、重建 `self._instructions`（base + 目录段）；
      - `capabilities` 不再包含 `skills`；
      - `AgentDeps(...)` 增加 `skills=self._skills`。
- [ ] `prompts/system.md`：`load_capability` → `read_skill`。
- [ ] 测试：
      - `tests/test_workspace_tools.py:53` `SKILL_TOOL_NAMES` → `{"read_skill"}`；
      - `tests/test_mcp_wiring.py::test_build_agent_wires_skills_capability` 改为断言
        `read_skill` 在工具列表、`load_capability` 不在、正文不在 instructions；
      - 新增 `read_skill` 工具单测（命中 / 未知名字 / 空目录）。

验证：`pytest tests/test_mcp_wiring.py tests/test_workspace_tools.py -q`

## 3. D3 MCP 前缀

- [ ] `services/agent/mcp.py`：`MCP_TOOL_PREFIX = "mcp"`、`McpToolset(PrefixedToolset)` 子类保 `id`、
      `start_mcp` 包装、状态里的 `tool_names` 用前缀名、冲突检查改比前缀名、删 `_FRAMEWORK_TOOL_NAMES`。
- [ ] `tools/audit/trajectory.py`：`tool_channel()` 加 `mcp_` → `"mcp"`。
- [ ] 前端 `types.ts` `ToolChannel` 加 `"mcp"`；`Inspector.tsx` `CHANNEL_LABEL` 加 MCP。
- [ ] `prompts/system.md`：sapi-docs 行说明工具名以 `mcp_` 开头并举例。
- [ ] 测试：`tests/test_mcp_wiring.py` 断言工具名带前缀、`cli.py info` 相关断言同步。

验证：`pytest tests/test_mcp_wiring.py -q`；`python cli.py info`（需配置，可只做单测）

## 4. D4 轨迹归位

- [ ] 后端 `trajectory.py`：
      - 时间包含归属（容差 20ms，仅对无祖先的 sub）；
      - 剩余按 `(turn, host)` 合成一条 `sub` 汇总步骤（id `…:sub:setup:<host>`）。
- [ ] `tests/test_audit_trajectory.py`：新增 3 个用例——祖先可解析（不改）、时间包含归属、
      握手汇总（N 条 → 1 条、最坏状态、t0/t1 跨度）。
- [ ] 前端 `Ledger.tsx` / `LedgerRow.tsx` / `ledger.css`：按 `parent_span_id` 嵌套渲染、默认折叠、
      子调用计数徽标；`subLabel` 在父行已知工具时只显示 `POST`。
- [ ] `tools/audit/web/dev/fixtures.ts` 补一条带子行的样例，供 `pnpm harness` 目检。

验证：`pytest tests/test_audit_trajectory.py -q`；`cd tools/audit/web && pnpm typecheck && pnpm build`

## 5. 文档

- [ ] `CLAUDE.md`：Skill 段（`read_skill`、目录进提示）、MCP 段（`mcp_` 前缀）、审计/工具段。
- [ ] `docs/audit-platform.md`：轨迹 sub 行归位与汇总行规则、`ok` 权威判定。
- [ ] `services/agent/tools/dynamic_js.py` 的 `execute_js` docstring：不再要求 `load_capability`。

## 6. 交付前

- [ ] `pytest -q` 全绿。
- [ ] `cd tools/audit/web && pnpm typecheck && pnpm build`。
- [ ] 用真实审计库目检两个历史会话（`8a44d984…`、`9e2054a0…`）轨迹。
- [ ] 未实机验证项在汇报里明确标注（本轮不需要 MCBE 实机）。

## 回滚点

1. D1 单独可回退（一行函数 + 测试）。
2. D2 回退：恢复 `capabilities=[skills]`、删 `read_skill`、提示词改回。
3. D3 回退：去掉 `McpToolset` 包装。
4. D4 回退：轨迹两条规则 + 前端嵌套渲染。
