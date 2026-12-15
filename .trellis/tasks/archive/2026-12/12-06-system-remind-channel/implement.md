# 执行计划：统一 system_remind 上下文注入通道

需求见 `prd.md`，契约见 `design.md`。按批次执行，每批跑验证。

## 批次 0：模型、纯函数与配置

- [ ] `services/agent/context.py`：`_estimate_text` 改为公开 `estimate_text_tokens`，更新
      `context.py` / `compaction.py` 调用点。
- [ ] `config/settings.py` + `config.example.json`：`agent.reminder_max_tokens`（默认 `400`，
      `ge=1`）。
- [ ] `services/agent/reminders.py`：`Reminder`、`build_reminder_text(items, *, max_tokens)`
      （去重 / 优先级 / token 预算截断 / 渲染 `<system_remind>`）、`strip_reminder_parts(messages)`。
- [ ] `tests/test_reminders.py`：空列表返回 `None`、同 key 去重（priority 高者 / 同 priority 取最新）、
      优先级截断、渲染格式、`max_tokens` 边界（含包装开销）、`strip_reminder_parts` 只剔除
      `ReminderPart` 且保留 `UserPromptPart` 与其他 capability part。
- [ ] 验证：`.venv/bin/python -m pytest tests/test_reminders.py -q`

## 批次 1：harness 接线

- [ ] `services/agent/tools/deps.py`：`AgentDeps.reminder_text: str | None = None`。
- [ ] `services/agent/agent_core.py`：
  - [ ] 新增 `_deps_reminder(ctx) -> str | None`，`build_agent` 挂 `capabilities=[SystemReminders(dynamic_reminders=[_deps_reminder])]`。
  - [ ] `run_agent` 构造 `RunOutcome` 时用 `strip_reminder_parts(final.new_messages())`，保证 `ReminderPart` 不进入持久化。
- [ ] `services/agent/context.py`：`trim_history_with_model` 增加 `reserve_text: str = ""`，只并入 `token_budget()` 的 `instructions` 项。
- [ ] `services/agent/application.py`：`_run` 在 `trim_history_with_model` 之前调用
      `build_reminder_text(..., max_tokens=self._settings.agent.reminder_max_tokens)`（批次 1
      条目来源为空，先留入口），把文本传给 `reserve_text` 和 `AgentDeps`。
- [ ] 测试：未注入时 `new_messages()` 不含 `ReminderPart`、模型请求与现状一致；注入时模型能收到、落库消息被剔除。
- [ ] 验证：`.venv/bin/python -m pytest tests/test_agent_minimal.py tests/test_reminders.py -q`

## 批次 2：审计

- [ ] `application.py` 组装后调用 `record_step_event(response_id, "step.reminder", {"keys", "chars", "injected", "preview"})`；`preview` 调用方截断。
- [ ] 审计关闭时保持 no-op；不新增事件表字段。
- [ ] 验证：`.venv/bin/python -m pytest tests/test_audit_*.py -q`

## 批次 3：durable 语义

- [ ] `services/agent/history.py`：`append_turn(..., reminders=None)` 把**结构化条目**写入 `turn`
      行独立字段（不写渲染文本、不写 `ReminderPart`、不混入 `messages`）；新增
      `latest_durable_reminders()` 读取最后一条 `turn` 行。
- [ ] `application.py`：`_run` 合并上一轮 durable + 本轮条目，成功后把 durable 写回；volatile 永不落盘。
- [ ] 测试：volatile 不落盘、durable 下一轮仍生效、`list()` 轮次计数不变、失败/取消轮次不写行。
- [ ] 验证：`.venv/bin/python -m pytest tests/test_history.py tests/test_agent_minimal.py -q`

## 批次 4：文档与收尾

- [ ] `docs/dev/NEXT.md` 移出该项；`CLAUDE.md` / `docs/dev/development.md` 补注入通道与
      `agent.reminder_max_tokens` 说明。
- [ ] 全量 `.venv/bin/python -m pytest -q`；未实机验证项按 `design.md` 第 9 节标注。

## 评审门

1. 批次 0 后：纯函数边界正确，现有测试不破。
2. 批次 1 后：未注入时行为与现状一致；`ReminderPart` 不进 `RunOutcome.messages`。
3. 批次 3 后：volatile 绝不落盘，durable carry-forward 正确，轮次计数不变。
4. 提交前：`git diff` 不出现无关文件；前端不涉及则无需 typecheck。

## 禁止事项

- 不用 `Reminder(scope='conversation')` 实现 durable：它会把提醒写进模型历史。
- 不把 `ReminderPart`、渲染后的 `<system_remind>` 文本或 reminder 条目混进 `turn.messages`；
  durable 只写 `turn.reminders` 结构化字段。
- 不手插 `ModelRequest(SystemPromptPart)`：provider 渲染差异交给 `SystemReminders`。
- 不剔除所有 capability part：只剔除 `ReminderPart` / `GeneratedReminderPart`。

## 风险文件与回滚

| 文件 | 风险 | 回滚 |
|------|------|------|
| `services/agent/agent_core.py` | capability 挂载与消息过滤影响运行路径 | 移除 `SystemReminders` 与 `strip_reminder_parts` 调用即恢复 |
| `services/agent/application.py` | 组装顺序与预算参数改动 | 恢复原 `run_agent` 调用与 `trim_history_with_model` 参数 |
| `services/agent/context.py` | `reserve_text` 默认 `""`，不影响旧调用 | 删除参数 |
| `services/agent/history.py` | `turn` 行新增可选字段 | 旧行无该字段时按空处理，无需迁移 |

## 提交

- 分支：`feature/system-remind-channel`。Conventional Commits。
- 不自动 push / tag / 开 PR。
