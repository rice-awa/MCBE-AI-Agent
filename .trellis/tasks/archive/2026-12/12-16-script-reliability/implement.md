# 集成顺序

- [x] A：按子任务（离线验收通过，实机待验证） implement.md 通过离线时序、预算与隔离验证，确定发布关联字段。
- [x] B：在 A 的基础上（离线验收通过，实机待验证）完成兼容、恢复、失败回退和工具文案验收。
- [x] 联调：运行 `.venv/bin/python -m pytest -q tests/test_script_feedback.py tests/test_workspace_execution.py tests/test_dynamic_js_gateway.py` 与 `(cd MCBE-AI-Agent-addon && pnpm test && pnpm build)`。
- [ ] 实机：同一测试世界保存、重进、触发故障、重连、换版、停用及删除，核对双玩家输出与审计。未实机验证，完成后再核销父子验收项。
