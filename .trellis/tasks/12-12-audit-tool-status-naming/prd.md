# 审计工具状态判定、read_skill 工具与 MCP 前缀

## Goal

修掉审计轨迹把「执行成功」误报成失败的问题，并把工具命名整理成一眼能分层的形状：

1. 工具成败以结果里的 `ok` 布尔为准，`status` 不再被当成成功判据。
2. Skill 加载工具改名 `read_skill`，语义自解释，不再和 MCP / 内置工具混淆。
3. MCP 工具统一加 `mcp_` 前缀，模型与审计界面都能区分来源。
4. 轨迹里的 HTTP 子调用挂到产生它的工具 / 模型行下面；无归属的 MCP 握手请求合成一条汇总行。

## Background（已核实事实）

| 事实 | 证据 |
|------|------|
| 轨迹按 `result["status"] != "ok"` 判失败 | `tools/audit/trajectory.py:157`（`tool_status`） |
| `execute_js` 成功结果是 `{"ok": true, "status": "executed"}` | `services/agent/contracts.py:195`（`DynamicCodeOutcome.as_tool_result`） |
| 该轮审计记录 `outcome=success`、`result.ok=true`，轨迹算成 `error` | `data/audit.sqlite3` request `9e2054a07b0a4d6ab885b14ddd013816` event seq 2403 |
| 同一会话另有 3 个假失败（`subscribe_js` ×2、`list_js_subscriptions`），1 个真失败（`ok:false, status:rejected`） | request `8a44d9840dd84f6b96cfcda0fac59214` |
| 所有工具结果都显式带 `ok` 布尔 | `services/agent/contracts.py:70`、`:93`、`:195`；`services/agent/wiki.py:113`；`services/agent/tools/workspace.py:70` |
| `load_capability` 是框架保留名，任何 deferred capability 存在时强制注入 | `.venv/.../pydantic_ai/toolsets/_deferred_capability_loader.py:41`、`capabilities/_deferred_capability_loader.py:125` |
| harness `Skills` 给每个 skill 硬编码 `defer_loading = True` | `.venv/.../pydantic_ai_harness/skills/_capability.py`（`_Skill.__init__`） |
| 已解析的 Skill 目录可直接复用 | `services/agent/skills.py`（`build_skills` / `load_skill_catalog`）、`cli.py:281` |
| `PrefixedToolset` 已内置，`call_tool` 自动去前缀 | `.venv/.../pydantic_ai/toolsets/prefixed.py`（`PrefixedToolset`） |
| MCP HTTP span 的父 span 是根 span，不是 `tools/call` | request `8a44d984…`：16 条 `POST https://sapi.dogelake.cn/mcp` 的 `parent_id` 均为根 span |
| 轨迹已算出 `parent_span_id`，前端未使用 | `tools/audit/trajectory.py`（sub 行解析祖先）、`tools/audit/web/src/types.ts:99`（字段存在，`Ledger.tsx` 平铺渲染） |

## Requirements

### R1 工具成败判定以 `ok` 为准

- `tool_status()`：结果 dict 里 `ok` 是 bool 时，`ok=true → OK`、`ok=false → ERROR`，不再看 `status`。
- 结果没有 `ok`（MCP 文本结果、旧数据）时保持现有行为：`status` 非 `"ok"` 视为 ERROR，否则沿用 span 状态。
- `data/audit.sqlite3` 里已有的历史行不做迁移：轨迹是读时计算，修复后旧会话重新打开即正确。

### R2 Skill 加载工具改名 `read_skill`

- 模型可见工具名从 `load_capability` 改为 `read_skill`，入参 `name`（技能名）。
- 不再把 `Skills` 作为 capability 挂载；`Skills` 只用于启动期解析（与 `cli.py info` 一致）。
- 技能目录（名称 + 描述）进入系统提示；正文按需由工具返回。
- 未知技能名返回 `ok:false` + `reason: UNKNOWN_SKILL`，并列出可用名字。
- `prompts/system.md` 里 `load_capability` 的引用同步改成 `read_skill`。

### R3 MCP 工具加 `mcp_` 前缀

- 模型看到的 MCP 工具名统一为 `mcp_<原名>`（如 `mcp_search_docs`、`mcp_get_symbol`）。
- 前缀只影响模型可见名与审计展示，调用仍然透传到原工具名。
- 同一 server 内工具名冲突、两个 server 之间的工具名冲突仍然在启动期报错。
- `tool_channel()` 对 `mcp_` 前缀返回新通道值 `mcp`；审计前端通道标签同步。
- `prompts/system.md` 的 sapi-docs 行按新名字描述。

### R4 轨迹 HTTP 子调用归位

- 有 tool / model 祖先的 sub 行：前端按 `parent_span_id` 渲染为父行的子行（缩进、默认折叠、父行显示子调用数）。
- 祖先解析不到、但时间窗口落在某个 `execute_tool` span 内的 sub：后端归到该工具行（容差 20ms）。
- 仍无归属的 sub（MCP 会话 / 握手 / `tools/list`）：每轮每 host 合成一条汇总行，保留条数与时间跨度，可展开看明细。

## Acceptance Criteria

- [ ] `build_trajectory` 对 `{"ok": true, "status": "executed"}` 返回 `ok`，对 `{"ok": false, "status": "rejected"}` 返回 `error`；`{"status": "failed"}`（无 `ok`）仍是 `error`。
- [ ] 重开 request `9e2054a0…` 与 `8a44d984…`，`execute_js` / `subscribe_js` / `list_js_subscriptions` 显示成功，唯一真失败仍显示失败。
- [ ] Agent 工具列表里有 `read_skill`，没有 `load_capability`；`read_skill("dynamic-js")` 返回 SKILL.md 正文，未知名字返回 `ok:false`。
- [ ] 系统提示包含技能目录（名称 + 描述），不包含技能正文（`ctx.repeat(n, fn)` 不出现）。
- [ ] 启动后 MCP 工具名全部带 `mcp_` 前缀；`python cli.py info` 显示前缀名；调用链路正常。
- [ ] 轨迹前端：sub 行缩进挂在工具 / 模型行下，默认折叠；MCP 握手合成一条汇总行，不再出现轮次开头的散落 `POST sapi.dogelake.cn/mcp`。
- [ ] `pytest` 全绿；`cd tools/audit/web && pnpm typecheck` 通过。
- [ ] `CLAUDE.md`、`docs/audit-platform.md`、`prompts/system.md` 与新行为一致。

## Out of Scope

- 不改 `DynamicCodeStatus` 的取值（`executed` 同时用于订阅 / 列表操作），`ok` 已经足够表达成败。
- 不改 `step.tool_finished.outcome` 语义（它记录的是「函数是否抛异常」，不是业务结果）。
- 不迁移历史审计数据，不做 JSONL / 配置兼容层。
- 不新增工具级开关，`read_skill` 与 wiki 工具一样常开。
