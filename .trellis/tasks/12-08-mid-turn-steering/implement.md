# 执行计划：回合中途消息（steering / queue）

需求见 `prd.md`，契约见 `design.md`。按批次执行，每批结束跑对应验证。

## 批次 0：配置与依赖确认

- [ ] `config/settings.py`：新增 `MidTurnConfig`（`mode: Literal["steer","queue"] = "steer"`、
      `notify_in_game: bool = True`，`extra="forbid"`），以 `mid_turn` 嵌入 `AgentConfig`。
- [ ] `config.example.json`：`agent.mid_turn` 块。
- [ ] `cli.py info`：打印 `mid_turn` 模式。
- [ ] 确认 venv 内 API：`RunContext.enqueue`、`AbstractCapability.before_model_request` /
      `after_model_request`、`EnqueuedMessagesEvent` 均可导入。

验证：`python cli.py info`；`pytest tests/test_cli_config_validation.py -q`。

## 批次 1：注入核心

- [ ] 新增 `services/agent/steering.py`：`SteerInbox`（有界 FIFO）+ `SteeringCapability`
      （两个钩子都 drain 后 `ctx.enqueue(text, priority="asap")`）。
- [ ] `services/agent/tools/deps.py`：`AgentDeps.steering: SteerInbox | None = None`。
- [ ] `services/agent/agent_core.py`：`build_agent` 增加 `capabilities=[SteeringCapability()]`。
- [ ] `services/agent/events.py`：`SubmitResult.steered()`。
- [ ] `services/agent/agent_core.py` 事件循环：`EnqueuedMessagesEvent` → 审计 `step.steered`。

验证：新增 `tests/test_steering.py`（工具循环注入、末尾 redirect、queue 模式 no-op）。

## 批次 2：接入 `AgentApplication`

- [ ] `_steer_inboxes: dict[PlayerKey, SteerInbox]`。
- [ ] `submit()`：活跃 inbox 时容量检查 + `push` + 通知 + `SubmitResult.steered()`。
- [ ] `_run()`：`run_agent` 前注册 inbox、构造 `AgentDeps(steering=inbox)`；
      `run_agent` 返回后立即注销；`finally` 兜底注销。
- [ ] 残留重排：正常完成/失败 → `TextDelivery.reset()` 后 `submit(..., sink=sink)`；
      `CancelledError` → 丢弃。
- [ ] `services/gateway/delivery.py`：`TextDelivery.reset()`。

验证：扩展 `tests/test_agent_minimal.py`（steer/queue 行为、BUSY、stop 不续跑）。

## 批次 3：提示词与文档

- [ ] `prompts/system.md`：执行途中用户消息是修正/补充，应立即采用。
- [ ] `README.md` 配置表、`CLAUDE.md` 配置段、`docs/dev/development.md` 补 `agent.mid_turn`。
- [ ] `CHANGELOG.md` 记一条。

验证：`pytest -q`；`python cli.py info`。

## 批次 4：实机 smoke（实现完成后单独做）

- [ ] 两名玩家各自 `AI ...`；其中一人在工具执行中再发一条，确认模型下一步引用新消息。
- [ ] 切 `mode=queue` 重启，确认第二条在第一轮结束后才处理。
- [ ] `#stop` 后确认残留 steer 不自动续跑。
- [ ] 未实机验证项在任务收尾时如实标注。
