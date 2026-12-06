# 执行计划：统一 system_remind 上下文注入通道

需求见 `prd.md`，契约见 `design.md`。按批次执行，每批跑验证。

## 批次 0：模型与纯函数

- [ ] `services/agent/reminders.py`：`Reminder`、`build_reminder_text(items, *, max_tokens)`（去重 / 优先级 / 预算截断 / 渲染 `<system_remind>`）。
- [ ] `tests/test_reminders.py`：空列表返回 None、去重、优先级截断、渲染格式、预算边界。
- [ ] 验证：`.venv/bin/python -m pytest tests/test_reminders.py -q`

## 批次 1：注入接线

- [ ] `services/agent/agent_core.py`：`run_agent(..., reminders: Sequence[str] | None = None)`；非空时在 `message_history` 前插入一条 `ModelRequest(parts=[SystemPromptPart(content=text)])`。
- [ ] `services/agent/application.py`：`_run` 在 `trimmed` 之后、`run_agent` 之前收集条目（首批可为空，留好入口），调用 `build_reminder_text` 并传 `reminders`。
- [ ] 确保注入不进 `outcome.messages`（不落 JSONL）。
- [ ] 验证：`.venv/bin/python -m pytest tests/test_agent_minimal.py -q`

## 批次 2：审计

- [ ] `record_step_event(response_id, "step.reminder", {...})`（审计关闭 no-op）。
- [ ] 轨迹层可选新增 `reminder` step；至少事件可见。
- [ ] 验证：`.venv/bin/python -m pytest tests/test_audit_*.py -q`

## 批次 3：durable 语义（若范围需要）

- [ ] `turn` 行新增 `reminders` 字段（独立于 `messages`）；`load()` 重放上一条 turn 的 durable 条目。
- [ ] 验证轮次计数不变、volatile 绝不落盘。

## 批次 4：文档与收尾

- [ ] `docs/dev/NEXT.md` 移出该项；`CLAUDE.md` / `docs/dev/development.md` 补注入通道说明。
- [ ] 全量 `pytest -q`；未实机验证项标注。

## 评审门

1. 批次 0 后：纯函数边界正确、现有测试不破。
2. 批次 1 后：未注入时行为与现状逐字节一致；注入不进历史。
3. 提交前：`git diff` 不出现无关文件；前端不涉及则无需 typecheck。

## 风险文件与回滚

| 文件 | 风险 | 回滚 |
|------|------|------|
| `services/agent/agent_core.py` | `message_history` 前插消息可能影响 provider | 移除插入逻辑即恢复 |
| `services/agent/application.py` | 组装顺序改动 | 恢复原 `run_agent` 调用 |

## 提交

- 分支：`feature/system-remind-channel`（建议）。Conventional Commits。
- 不自动 push / tag / 开 PR。
