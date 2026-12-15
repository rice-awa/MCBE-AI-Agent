# 实施与验证

- [x] 1. 核对 `feature/long-running-agent` 和在途改动。若 `dev` 仍无 `b26df31` 对应实现，先协调集成基线，不整体回滚或覆盖现有工作。已从 origin/dev 建修复分支，快进至 fd8820c（包含 b26df31 及本地修复）。
- [x] 2. 使用临时存储和模拟执行端回放第 25 号会话，先复现 AC1、AC2。分别覆盖“探查后写”和“直接写”，断言目标角点 `-18 -61 2`、`0 -61 -11`。不复制原始审计或玩家数据。基线 fd8820c 两例均复现：探查和直接 fill 均未到达执行端。
- [x] 3. 移除进度门禁，分离记录失败与执行失败。覆盖旧记录、恢复、存储故障、工作区执行、权限及停止路径（AC1、AC2、AC4）。保留旧测试中的隔离和回执断言。
- [x] 4. 删除重复提醒和强制步骤，检查模型请求、可选计划及中途补充（AC3）。同步 README、CLAUDE.md 和后端规范中的旧行为描述。
- [x] 5a. 执行下列离线检查。另覆盖工作区工具、网关、steering、长程验收和旧历史恢复。
- [ ] 5b. 在获准的测试世界完成 AC5，记录下发和现场效果。用户指定本轮只做离线验收，实机待验。

## 离线检查

```bash
.venv/bin/python -m pytest -q tests/test_progress.py tests/test_progress_history.py tests/test_long_run_replay.py tests/test_reminders.py
.venv/bin/python -m pytest -q tests/test_tool_run_command.py tests/test_command_policy.py tests/test_dynamic_js_tools.py tests/test_dynamic_js_gateway.py tests/test_workspace_execution.py tests/test_stop_command.py tests/test_agent_budget.py
```

重点检查进度包装层、中途指令保存和工作区执行的独立路径。若需回退，仅撤回本任务的行为变更，保留进度数据与其他长程能力。

## 离线结果

- 第 25 号模拟回放：首个铺地脚本超时后，仅发送一次关联取消。探查路径额外执行一次 JS 查块和一次 `testforblock`；直接路径不探查。两条路径重启后问进度均无新增世界调用，随后模型请求的 `fill -18 -61 2 0 -61 -11 stone` 各到达一次，首次脚本仍是 `unknown`。
- 只读检查旧会话：载入前后 44 个工具调用和结果片段的类型、名称和 ID 保持一致；9 条旧进度拒绝仅表示当时未下发，过期 Skill 正文不再传入。没有改写原会话。
- `.venv/bin/python -m pytest -q --tb=short`：807 通过。`.venv/bin/ruff check config services tools tests cli.py`：通过。
- `.venv/bin/mypy --explicit-package-bases <本次变更的 15 个 Python 文件>`：未通过。对 `fd8820c` 用相同文件清单比较，21 条错误一致（既有类型、测试替身及导入路径问题），未新增。
- 首次超时的独立调查见[时间线与故障模拟](research/session-25-timeout.md)。实机 AC5 保留待验，不归档。
