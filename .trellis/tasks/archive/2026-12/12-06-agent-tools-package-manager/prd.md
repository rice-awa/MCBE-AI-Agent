# Agent 工具集中到 tools 包并引入工具管理器

## Goal

把散落在 `services/agent/` 顶层的工具定义收进一个 `services/agent/tools/` 包，引入一个
工具管理器作为工具注册与启用/禁用的唯一入口，并把文档里过期或过渡性的表述改成描述当前
架构的通用表述。

## Background（已确认事实）

- 工具定义散在四个顶层模块：`tools.py`（`AgentDeps` + `get_player_snapshot`）、
  `tools_world.py`、`tools_command.py`、`tools_wiki.py`。
- 注册硬编码在 `services/agent/agent_core.py:build_agent` 的 `tools=[...]`（7 个工具）。
- 测试从 `services.agent.tools` / `services.agent.tools_world` / `services.agent.tools_command`
  / `services.agent.tools_wiki` 导入（`tests/test_agent_minimal.py`、`test_tool_world_read.py`、
  `test_tool_run_command.py`、`test_wiki_tools.py`）。
- `services/agent/application.py` 在启动时加载一次系统提示词，同一份文本用于 Agent 构造与
  上下文预算（`application.py:84`、`:254`）。
- pydantic-ai 2.77 支持 `Agent(tools=[...])`、`FunctionToolset`、per-run `toolsets=[...]` 与
  `FilteredToolset`。
- 文档中的过期/过渡表述：`README.md:8` 升级提示称"已移除 … Wiki"（Wiki 工具已回归）；
  `README.md:44` "内置只读工具"只列 `get_player_snapshot`（实际 7 个工具）；
  `docs/dev/development.md:173` 指引新工具加到 `services/agent/tools.py`；
  `docs/dev/agent-tools-migration.md` 的"迁移状态"表指向即将移动的路径；
  `.trellis/spec/backend/directory-structure.md` 把 `tools.py` 描述为"世界工具注册与只读工具实现"。
- 工作区已有 3 个与本任务无关的改动（`services/gateway/delivery.py`、`tests/test_gateway_v2.py`、
  `tools/smoke/run_smoke.py`），不在本任务范围内。

## Requirements

1. **工具定义集中**：所有工具函数与 `AgentDeps` 位于 `services/agent/tools/` 包内，按职责
   分模块；`agent_core.py` 不再直接 import 各工具模块。
2. **工具管理器**：单一注册表，每项至少包含工具函数与稳定工具名；`build_agent` 只从管理器
   取得要注册的工具，不再维护硬编码列表；新增工具 = 在包内加模块 + 在注册表登记一行。
3. **配置开关**：`config.json` 的 `agent` 段同时支持 `enabled_tools` 与 `disabled_tools`；
   `enabled_tools` 存在时以它为准；默认全部启用；未知工具名在启动阶段失败并指出字段。
4. **提示词一致**：存在被禁用工具时，给系统提示词追加一行"本次未启用"说明，且该字符串仍
   同时用于 Agent 构造与上下文预算；`prompts/system.md` 文件本身不需要改。
5. **行为不变**：默认配置下注册的工具集合、工具名、参数 schema、返回结构与现状一致；
   不保留指向旧模块路径的转发层，测试改为从新包导入。
6. **文档**：把当前状态描述改成通用表述（工具集、Wiki、工具包与新增工具的指引），修正指向
   已移动文件的路径；已发布的历史记录（`CHANGELOG.md` 已发布条目、migration 文档的历史章节）
   保留原样。
7. **配置面同步**：`config.example.json`、`config/settings.py`、相邻配置测试、`README.md` /
   `CLAUDE.md` 配置表与 `.trellis/spec/backend/*` 同步更新。

## Acceptance Criteria

- [x] `pytest` 全部通过；受影响测试从 `services.agent.tools` 包导入。
- [x] 默认配置下 `build_agent` 注册的工具名与顺序与改动前一致（7 个）。
- [x] `agent.disabled_tools = ["run_command"]` 时 Agent 不注册 `run_command`，instructions
      含未启用说明；`agent.enabled_tools = ["wiki_search"]` 时只注册 `wiki_search`。
- [x] `enabled_tools` / `disabled_tools` 出现未知工具名时，启动失败并指出字段与工具名。
- [x] `config/` 不 import `services/`（工具名校验放在管理器/启动边界，不放进 Settings）。
- [x] 文档不再把当前工具集描述为"只有 `get_player_snapshot`"或"Wiki 已移除"；新增工具的
      指引指向 tools 包与管理器。
- [x] 提交只包含本任务相关文件，不含上述 3 个无关改动。

## Out of Scope

- 写入/高权限能力、审批流、SubAgent、Code Mode。
- SDK / Addon 侧改动；线协议与业务方法契约。

## Decisions

- **只做配置期开关**（用户确认）：改 `config.json` 的 `agent.enabled_tools` / `agent.disabled_tools`
  后重启生效；不做游戏内运行时（按玩家）开关。pydantic-ai 2.77 的 per-run `toolsets` /
  `FilteredToolset` 留作以后扩展，本轮不接线。
- `enabled_tools` 与 `disabled_tools` 同时支持；`enabled_tools` 存在时以它为准。

## Notes

- 遵守 `CLAUDE.md`：不新增兼容层；`config/` 不承载 Agent 业务逻辑；失败在启动边界快速暴露。
- 不引入新依赖。
