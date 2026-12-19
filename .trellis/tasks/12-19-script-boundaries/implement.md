# T11 · 收敛 Gateway 与进度层的执行状态职责：执行与验证

**前置**：[工作区写锁、构建与导出](../12-19-workspace-export/prd.md)、[脚本执行、停用与回执](../12-19-script-lifecycle/prd.md)、[个人订阅、查询与工具提示](../12-19-script-subscriptions/prd.md)。可先准备夹具，待相关接口及行为确定后串联验证。

## 批次清单

- [ ] 先固定 RPC 次数与状态转换对照，确认哪些逻辑已有唯一所有者。
- [ ] 每次仅移动一组职责并复用原测试，保留现有导入路径；不要同时改变产品行为。
- [ ] 复跑跨层回放和工作区同一快照测试，核对取消、日志脱敏与历史清洗。

## 定向验证（仓库根目录）

```bash
.venv/bin/python -m pytest -q tests/test_dynamic_js_gateway.py tests/test_script_feedback.py tests/test_script_replay.py tests/test_progress.py tests/test_progress_history.py tests/test_workspace_execution.py
(cd MCBE-AI-Agent-addon && pnpm exec vitest run tests/bridge/script-replay.test.ts tests/bridge/eval-lifecycle.test.ts)
```

在本目录 evidence.md 对照 PRD 每条验收，记录提交、夹具、修复前后观测及命令结果。仅通过既有测试不能代替新反例。 受阻项保持未勾选并在原条目注明原因。
