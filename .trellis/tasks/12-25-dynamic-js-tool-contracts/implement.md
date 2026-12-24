# 实施与验证

- [x] R1：模型入口、同名目标和 Python 兼容测试。
- [x] R2：按轮过滤工具，检查模型所见名单及撤权。
- [x] R3：共享校验，计数验证类型检查、编译和桥请求。
- [x] R4：修正进度目标，验证空格和脱敏反例。
- [x] 更新使用说明、变更日志及契约，复核完整差异并运行离线回归。

`.venv/bin/python -m pytest -q tests/test_{dynamic_js_tools,dynamic_js_gateway,tool_manager,skills,agent_prompts,progress,workspace_execution}.py`，对改动路径运行 Ruff 与 mypy。未实机验证；本任务以复审文档的离线标准验收。

## 2026-12-25 离线验收

- 上述 7 个文件共 277 项，分组通过。`FunctionModel` 实测：开启动态 JS 后 Alice 17、Bob 8，撤权后 Alice 8；关闭后两人均 8。停用、删除漏参时网关调用均为 0，两种显式目标各只调用 1 次。
- 网关对非法世界 ID 不调用类型检查或桥；工作区缺 ID、非法 ID 或禁用持久化时均不编译、不派发。`execute_js` 和 `run_workspace` 的调度回执都保留双空格并拒绝单空格误匹配。
- 扩展回放覆盖 `long_run_acceptance`、`long_run_replay`、`script_feedback`、`script_model_view`、`script_replay`、`model_receipts`、`workspace_admission`、`dynamic_js_guards`。238 项通过；并行时 9 项出现等待或类型检查超时，降低并发后按原阈值逐项复测通过。
- 改动路径 `ruff check` 通过。`.venv/bin/mypy --explicit-package-bases` 在改动路径及其导入中报 147 项错误；用 `--shadow-file` 对照 `dev@56624c4`，按路径、错误内容和数量逐项相同，无新增。未调用付费模型，未实机验证。
