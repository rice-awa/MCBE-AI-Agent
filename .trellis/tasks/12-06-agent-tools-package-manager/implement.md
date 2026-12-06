# 执行计划

分支：沿用当前 `refactor/agent-core`。工作区已有的 3 个无关改动
（`services/gateway/delivery.py`、`tests/test_gateway_v2.py`、`tools/smoke/run_smoke.py`）
不动，提交时只暂存本任务文件。

## 步骤

1. **建包并移动工具定义**
   - 新建 `services/agent/tools/`：`deps.py`（`AgentDeps`）、`world.py`（四个只读世界工具，
     含 `get_player_snapshot`）、`command.py`、`wiki.py`，内容从 `tools.py` /
     `tools_world.py` / `tools_command.py` / `tools_wiki.py` 原样搬入，模块内 import 改为
     `from services.agent.tools.deps import AgentDeps`。
   - 删除四个旧顶层模块。
   - `__init__.py` 导出 `AgentDeps`、7 个工具函数、`ToolSpec`、`ToolManager`、
     `ToolConfigurationError`。
   - 检查：`grep -rn "services.agent.tools_" --include=*.py .` 无残留；`python -c "import services.agent.tools"`。

2. **实现管理器**（`services/agent/tools/manager.py`）
   - `ToolSpec` / `TOOL_REGISTRY`（7 项，顺序见 design）/ `ToolConfigurationError` / `ToolManager`。
   - `from_settings` 实现 design 的解析表；未知工具名抛 `ToolConfigurationError`（含字段名、
     未知名、可用名）；同时设置两个字段时 `enabled_tools` 生效并 `structlog` warning。
   - `functions()` / `disabled_names()` / `disabled_prompt_note()`。

3. **接线**
   - `config/settings.py`：`AgentConfig` 加 `enabled_tools` / `disabled_tools` 与形状校验器。
   - `config.example.json`：`agent` 段加两个字段（`enabled_tools: null`，`disabled_tools: []`）。
   - `services/agent/agent_core.py`：`build_agent(settings, *, instructions, tools: ToolManager)`。
   - `services/agent/application.py`：构造 `ToolManager`、拼接未启用说明、传入 `build_agent`。
   - `cli.py`：`serve` 捕获 `ToolConfigurationError` 并以非零码退出；`info` 打印启用/未启用工具。

4. **测试**
   - 新增 `tests/test_tool_manager.py`：默认顺序、禁用、启用、两者同时设置、未知工具名（两个
     字段各一例）、重复项折叠、`[]` 零工具、注册表 name == `func.__name__`、未启用说明文案。
   - `tests/test_cli_config_validation.py`：两个新字段的默认值、空白条目被拒、去首尾空白。
   - `tests/test_agent_minimal.py`：用 `FunctionModel` 的 `AgentInfo.function_tools` 断言被禁用
     工具不会提供给模型；`build_agent` 调用点补 `tools=`。
   - 更新导入：`tests/test_tool_world_read.py`、`tests/test_tool_run_command.py`、
     `tests/test_wiki_tools.py`、`tests/test_audit_integration.py`。

5. **文档**（范围见 design「文档改动范围」）
   - `README.md`、`CLAUDE.md`、`docs/dev/development.md`、`docs/dev/agent-tools-migration.md`、
     `CHANGELOG.md`（仅 `[Unreleased]`）、`.trellis/spec/backend/directory-structure.md`、
     `.trellis/spec/backend/configuration-and-secrets.md`。

## 验证命令

```bash
pytest
ruff check .        # 环境可用时
mypy .              # 环境可用时
python -c "import json; json.load(open('config.example.json'))"   # 示例配置可解析
# 用示例配置构造 Settings（不触碰已有 config.json / .env）：
python -c "from config.settings import Settings; Settings.model_validate(json.load(open('config.example.json')))"
```

不涉及 Addon 与 SDK，本轮不需要 `pnpm test` / `tools/check_sdk_wheel.py`。

## 评审门

- 工具函数体与 docstring 只有位置变化，`git diff -M` 应显示为移动而非重写。
- 默认配置下工具名与顺序不变（由 `tests/test_tool_manager.py` 断言）。
- `config/` 没有新增对 `services/` 的 import。
- 文档 diff 中没有把当前工具集写死为"只有 `get_player_snapshot`"，也没有保留"Wiki 已移除"。
- 提交内容不含 3 个无关改动。

## 回滚点

- 步骤 1–3 完成后先跑一次 `pytest` 再动文档；文档步骤独立，可单独回滚。
- 整体回滚：`git revert <commit>`，并从 `config.json` 删除 `agent.enabled_tools` /
  `agent.disabled_tools`（`extra="forbid"`）。
