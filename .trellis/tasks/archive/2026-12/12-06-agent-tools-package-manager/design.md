# 设计：tools 包 + 工具管理器

## 边界与不变量

- 工具函数体、参数、返回结构与模型看到的工具说明（函数 docstring）**不改**；本次只移动
  位置并改变注册方式。模块级 docstring 去掉"把旧工具收敛为一个入口"一类过渡表述，按现有
  工具直接描述。
- 默认配置下 `Agent(tools=[...])` 的工具名与顺序不变：
  `get_player_snapshot` → `get_look_block` → `get_inventory_snapshot` → `find_entities` →
  `run_command` → `wiki_search` → `wiki_get_page`。
- 不保留指向旧顶层模块（`services/agent/tools.py`、`tools_world.py`、`tools_command.py`、
  `tools_wiki.py`）的转发层；调用方与测试改为从 `services.agent.tools` 包导入。
- 系统提示词仍是单文件、启动时读取一次；"Agent 构造与上下文预算共用同一份文本"的不变量
  继续成立（未启用说明在 `AgentApplication` 里一次性拼进同一个字符串）。
- `config/` 不 import `services/`：工具名是否合法由管理器在启动边界判断，不放进 Settings。
- 只做配置期开关（改 `config.json` + 重启），不做游戏内运行时开关。

## 目录布局

```text
services/agent/tools/
├── __init__.py     # 公共 API：AgentDeps、7 个工具函数、ToolSpec、ToolManager、ToolConfigurationError
├── deps.py         # AgentDeps
├── world.py        # get_player_snapshot / get_look_block / get_inventory_snapshot / find_entities
├── command.py      # run_command
├── wiki.py         # wiki_search / wiki_get_page
└── manager.py      # ToolSpec、TOOL_REGISTRY、ToolManager、ToolConfigurationError
```

- `services/agent/tools/wiki.py`（工具层）与 `services/agent/wiki.py`（HTTP 客户端）同名但
  不同层；包内一律绝对导入（`from services.agent.wiki import …`），不存在遮蔽。
- `agent_core.py` 只 import `services.agent.tools`（`AgentDeps`、`ToolManager`），不再 import
  各工具模块。

## 管理器契约（`services/agent/tools/manager.py`）

```python
ToolFunc = Callable[..., Awaitable[dict[str, object]]]

@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str          # 必须等于 func.__name__，构造注册表时校验
    func: ToolFunc

TOOL_REGISTRY: tuple[ToolSpec, ...]   # 注册顺序 = 默认注册顺序

class ToolConfigurationError(ValueError): ...

@dataclass(frozen=True, slots=True)
class ToolManager:
    enabled: tuple[ToolSpec, ...]
    disabled: tuple[ToolSpec, ...]

    @classmethod
    def from_settings(cls, config: AgentConfig) -> "ToolManager": ...
    def functions(self) -> list[ToolFunc]: ...          # 交给 Agent(tools=...)
    def disabled_names(self) -> tuple[str, ...]: ...
    def disabled_prompt_note(self) -> str: ...           # 无禁用时返回 ""
```

解析规则：

| `enabled_tools` | `disabled_tools` | 结果 |
|---|---|---|
| `null`（默认） | `[]`（默认） | 全部注册 |
| `null` | `["run_command"]` | 全部 − `run_command` |
| `["wiki_search"]` | 任意 | 只注册 `wiki_search`；`disabled_tools` 被忽略并记一条 warning |
| `[]` | 任意 | 不注册任何工具（纯聊天模式，合法） |

- 输出顺序一律按 `TOOL_REGISTRY` 顺序，不按配置书写顺序；重复项折叠。
- 任一列表出现未知工具名 → `ToolConfigurationError`，消息同时给出字段名、未知名与全部可用名。
- 新增工具 = 在包内加模块 + 在 `TOOL_REGISTRY` 追加一行；不需要改 `agent_core.py`。

## 接线

- `config/settings.py` `AgentConfig` 新增：
  - `enabled_tools: list[str] | None = None`
  - `disabled_tools: list[str] = Field(default_factory=list)`
  - 校验器只做形状规范化：条目必须是非空字符串，去首尾空白；不校验名字是否存在于注册表。
- `services/agent/agent_core.py`：
  `build_agent(settings, *, instructions: str, tools: ToolManager)`，`tools=tools.functions()`。
  参数必填，不设默认值兜底；两个调用点（`application.py`、`tests/test_audit_integration.py`）显式传入。
- `services/agent/application.py` `__init__`：

  ```python
  self._tools = ToolManager.from_settings(settings.agent)
  instructions = load_system_prompt(settings.agent.system_prompt_file)
  note = self._tools.disabled_prompt_note()
  self._instructions = f"{instructions}\n\n{note}" if note else instructions
  self._agent = build_agent(settings, instructions=self._instructions, tools=self._tools)
  ```

  `self._instructions` 仍是上下文预算（`application.py` 的 `context_budget` 调用）使用的同一字符串。
- 未启用说明文案（管理器常量）：
  `本次未启用以下工具：{names}。不要尝试调用，也不要声称已经调用；需要它们才能回答时，直接说明这些工具未启用。`
  `prompts/system.md` 文件本身不改。
- 启动边界：`serve` → `_run` → 应用构造 → `AgentApplication.__init__` → `ToolManager.from_settings`
  抛 `ToolConfigurationError`，发生在 `ws_server.start()` 之前；`serve` 捕获后打印一行并
  `SystemExit(1)`（与 `PromptConfigurationError` 同样处理）。
- `cli.py info` 增加两行：启用工具 / 未启用工具（无则显示"无"），方便运维确认开关结果。

## 取舍

- **不做运行时开关**：pydantic-ai 2.77 支持 per-run `toolsets=[...]` 与 `FilteredToolset`，
  但按玩家开关需要新增命令树节点、每玩家工具状态、动态提示词与相应测试，且会改变"单个无状态
  Agent + 启动时固定工具集"的现状。本轮按用户决定只做配置期。
- **管理器不产出 `FunctionToolset`**：配置期只需要函数列表；不预先搭运行时通道。
- **`enabled_tools` 优先而非报错**：同时设置时以 `enabled_tools` 为准，`disabled_tools` 被忽略
  并记 warning，避免"看起来配了却没生效"的静默行为。
- **Settings 不校验工具名**：避免 `config/` → `services/` 的反向依赖；错误在启动边界暴露，
  仍然早于监听。

## 兼容与回滚

- 新字段可选：旧 `config.json` 不含这两个字段时行为与今天一致。
- 无数据迁移；无 wire 协议变化；无 SDK / Addon 改动。
- 回滚 = revert 本次提交；`config.json` 中新增字段在回滚后会被 `extra="forbid"` 拒绝，需要同时
  删除。

## 文档改动范围

当前状态描述改为通用表述（不写死工具数量、不把已回归的能力写成"已移除"）：

- `README.md`：升级提示中不再声称 Wiki 已移除；"内置只读工具"改为列出全部工具及其职责；
  配置表补 `agent.enabled_tools` / `agent.disabled_tools`。
- `CLAUDE.md`：Agent 约束与 Key Files 改为 tools 包 + 管理器；Configuration 段补两个字段。
- `docs/dev/development.md`：新增只读世界能力的步骤 3 指向 tools 包与 `TOOL_REGISTRY`；目录速览补一行。
- `docs/dev/agent-tools-migration.md`：历史章节保留；"迁移状态"表的文件列改为新路径，并注明
  工具由管理器注册、可在配置中禁用。
- `CHANGELOG.md`：在 `[Unreleased]` 追加本次条目；已发布条目（含"最小 Agent 重构"）作为历史
  记录不动。
- `.trellis/spec/backend/directory-structure.md` 与 `configuration-and-secrets.md`：同步 tools 包
  与两个新字段。
- `prompts/system.md`：不改（未启用说明在运行时追加）。
