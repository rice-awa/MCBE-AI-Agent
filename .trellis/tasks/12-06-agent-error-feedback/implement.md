# 执行计划：让 Agent 看见错误反馈

需求见 `prd.md`，契约见 `design.md`。**前置：`12-06-system-remind-channel` 的注入入口就绪。**

## 批次 0：上一轮终态缓存

- [ ] `services/agent/application.py`：新增 `_last_outcome: dict[PlayerKey, LastOutcome]`；
      成功/失败/取消路径写入。
- [ ] `tests/test_error_feedback.py`：状态流转单测（成功→ok、取消→cancelled、失败→failed）。
- [ ] 验证：`.venv/bin/python -m pytest tests/test_error_feedback.py -q`

## 批次 1：注入接线

- [ ] `_run` 组装阶段：若上一轮非 ok 且未 consumed，构造 `Reminder(volatile)` 交给注入通道；
      注入后标记 consumed。
- [ ] 集成测试：上一轮 `#stop` 取消 → 下一轮模型请求注入内容含取消提醒；成功轮次不注入。
- [ ] 验证：`.venv/bin/python -m pytest tests/test_agent_minimal.py tests/test_error_feedback.py -q`

## 批次 2：审计与文档

- [ ] `step.error_feedback`（或复用 `step.reminder`）记录来源终态。
- [ ] `docs/dev/NEXT.md` 移出该项；`CLAUDE.md` / `docs/dev/development.md` 补说明与保留范围。
- [ ] 全量 `pytest -q`；未实机验证项标注（重连后提醒丢失）。

## 评审门

1. 批次 0 后：状态流转正确、现有测试不破。
2. 批次 1 后：错误提醒只注入紧接的下一轮一次；不写 JSONL、不计轮次。
3. 提交前：`git diff` 无无关文件。

## 风险文件与回滚

| 文件 | 风险 | 回滚 |
|------|------|------|
| `services/agent/application.py` | 终态路径新增写入/清理 | 移除缓存与注入调用即恢复 |

## 提交

- 分支：`feature/agent-error-feedback`。Conventional Commits。不自动 push / tag / 开 PR。
