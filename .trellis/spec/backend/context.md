# 上下文与轮次控制

## 上下文压缩（摘要式 compaction）

长会话不再直接丢弃最旧的历史：超出压缩阈值时，用 LLM 把最旧的整轮摘要成一条紧凑记录，
并按比例保留一段逐字尾部。实现位于 `services/agent/compaction.py`，只使用
`pydantic_ai_harness.compaction` 的公开导出（`SummarizingCompaction` / `compact_now`），
摘要载体是 core 的 `CompactionPart`，不新增自定义消息类型。

配置（`config.json` → `agent`）：

```jsonc
"compaction": {
  "enabled": true,                 // 默认开启；关闭时历史原样送入模型
  "notify_in_game": true,          // 开始 / 失败时游戏内灰色 tellraw
  "summary_max_tokens": 1200,      // 摘要正文上限（estimate_text_tokens 口径）
  "timeout_seconds": 30.0,         // 摘要调用超时
  "provider": null,                // null = 本轮 provider 实例；可填任意已配置实例名
  "trigger_tokens": null,          // 绝对 token 阈值；与 trigger_ratio 互斥
  "trigger_ratio": null,           // 阈值占 context_window 的比例；与 trigger_tokens 互斥
  "keep_ratio": 0.5                // 压缩后保留的逐字尾部占阈值的比例，必须 < 1
}
```

- **阈值**：`threshold = min(配置值, budget)`，配置值是 `trigger_tokens`、
  `floor(context_window × trigger_ratio)` 或 `budget`（两者都为 `null` 时）。与预算取
  `min` 是硬约束：只允许提前压缩，不允许越过真实窗口。
- **惰性触发**：仅当载入历史（含已有摘要）估算 token 超过阈值时才压缩；未超阈值时零额外
  LLM 调用。
- **保留尾部**：`keep_tokens = max(1, floor(threshold × keep_ratio) - summary_max_tokens)`，
  压缩后总量约为 `threshold × keep_ratio`，严格小于阈值，保证下一轮不会立刻再次触发。
  Harness 在选择尾部时保证工具调用/结果配对完整；尾部可以从中途消息开始，
  不强制对齐用户轮次。
- **失败处理**：摘要失败 / 超时时本轮在内存内按硬预算（含提醒文本）做一次紧急裁剪，
  本轮照常运行，不会变成 `LLM_ERROR` / `TIMEOUT`；游戏内提示「会话压缩失败，本轮已回退为
  紧急裁剪」。策略原样返回（没有可折叠内容）记为 `skipped`，不提示、不审计为失败。
  `#stop` 或断线取消会中断压缩，不写摘要行、不改变历史，按现有取消语义终止本轮。
- **增量摘要**：已有摘要 + 本次新折叠的轮次生成新摘要；摘要正文超过
  `summary_max_tokens` 时截断，但保留 part 元数据，避免退化为全量摘要。
- **存储**：不改写、不删除任何已有 `turn` 行；成功后追加一行
  `{"kind":"summary","version":1,"messages":[...],"covered_messages":10,"kept_messages":12,"covered_turns":8,...}`。
  `load()` 应用最后一条 summary 行 = 摘要前缀 + `turn` 消息流中 `covered_messages` 之后的
  原文（旧行无该字段时回退为末 `kept_messages` 条）；`#list` 轮次计数不变。
  压缩成功才写入摘要行；压缩失败、超时或取消不写摘要。
- **并发写入**：`append_summary` 在存储锁内核对压缩前读取的原始有效历史。若另一连接已更新
  同一会话，丢弃旧摘要，用本轮权限重新处理最新历史，计入提醒和故障预留后按整轮裁剪请求副本。
- **审计**：产生 `step.compaction_started` / `step.compaction_finished` /
  `step.compaction_failed` 事件，轨迹新增 `compact` 步骤行（kind=`compact`，标签
  「压缩」）。审计关闭（`logfire.audit_db: null`）时一律 no-op。
- **未实机验证**：真实 MCBE 客户端下的压缩时长、`#stop` 打断与断线取消行为尚未实机验证；
  离线测试使用 `FunctionModel`，不请求真实付费 API。

## 上下文注入（system-reminder）

每轮组装请求时，可以按需向模型追加一段短文本，包在 `<system-reminder>` 里。入口唯一：
`services/agent/reminders.py` 的 `build_reminder_text(items, max_tokens=...)`。

- **条目**：`Reminder(key, text, priority, durability)`。按 `key` 去重（priority 高者胜，
  同 priority 取后出现者）；按 priority 降序累加，超出 `agent.reminder_max_tokens`
  （默认 2048）时丢弃低优先级条目，但始终保留最高优先级的一条。
- **注入位置**：`AgentApplication` 在最终裁剪前组装文本，写入 `AgentDeps.reminder_text`；
  `run_agent` 在 `RunBudget` 之后挂 `SystemReminders(dynamic_reminders=[budget.reminder])`，文本以 request-scoped part
  出现在本次 model request 尾部，不修改 instructions，也不进入下一轮请求。
- **一轮一次**：harness 的动态提醒回调对**每个** model request 都会调用（一次工具调用就会
  产生第二次请求）。本轮提醒属于回合级上下文，`AgentDeps.take_reminder()` 在第一次调用时
  取走文本并置位，后续请求返回 `None`，因此同一轮里不会重复注入。
- **请求级警告**：每次请求独立检查预算与工具连续失败次数。触发时通过
  `with_budget_warning` 追加到同一个 `<system-reminder>` 块；没有回合提醒时只发警告。
  警告不占回合条目配额。模型适配器可能另加 `<system>` 表达系统身份，原始请求保留该结构。
- **volatile / durable**：`volatile` 只本轮可见；`durable` 以结构化条目
  （`key` / `text` / `priority`）写入 `turn` 行的可选 `reminders` 字段，下一轮重新组装。
  渲染后的 `<system-reminder>` 文本、`ReminderPart` / `GeneratedReminderPart` 都不进入
  JSONL 的 `messages`；`run_agent` 在返回 `RunOutcome.messages` 前调用
  `strip_reminder_parts()` 兜底。
- **预算**：提醒文本通过紧急裁剪的 `reserve_text=...` 计入硬预算（压缩阈值口径不含
  提醒），使用与 `token_budget()` 相同的 `estimate_text_tokens` 口径，不引入 tokenizer
  依赖。
- **审计**：每次组装记录 `step.reminder`（`keys` / `chars` / `injected` / `preview`）；
  审计关闭时 no-op。
- **未实机验证**：`<system-reminder>` 在四个真实 provider 协议上的渲染与接受度、真实 MCBE
  客户端下的端到端注入与多轮压缩组合尚未实机验证；离线测试使用 `FunctionModel`。

## 区分模型等待和工具超时

一轮可以持续输出、思考和调用工具，不设累计时限。`run_agent` 只限制等待模型首次输出
和网络响应的时间。`RunBudget` 从出流后开始计算相邻增量间的空闲时间，不把工具执行和
消息交付算进去。用 `MCBE_LONG_REPLAY=1 pytest tests/test_agent_budget.py::test_continuous_progress_survives_idle_timeout`
可验证旧配置 `run_timeout=180` 下的持续输出。

OpenAI Chat Completions 和 Responses 在收到 502、503、504 时使用 SDK 的短退避，
最多重试两次。首次输出时限包含退避和重试，实例 `timeout` 优先于 `agent.request_timeout`。
429 仍遵循限流策略。停止请求会取消等待；已经出流后断开，不重放输出或工具调用。

若 `agent.tool_timeout` 配为 60，模型调用 `get_player_snapshot` 时传
`{"timeout_seconds": 2}`，Host 只为这一次查询等待最多 2 秒。下一次传 `{}` 则仍用 60 秒，
并受网关自身时限约束。未配置时默认 120 秒。

单次工具超时看审计中的工具结果和同轮下一次模型请求。`services/agent/tool_timeout.py`
在工具集内返回结构化失败，保留调用 ID 和用量计数。查询超时没有可用数据，已发出的写入
则可能生效，不能自动重放。若模型随后正常作答，这一轮仍成功，不产生 `prev_error`。

## 上一轮错误反馈

玩家先建好小屋，再要求建一个中式建筑群。如果第二轮超时，原对话会保留建筑群的建造请求和已收到的工具回执。
玩家说“继续”时，下一轮的首次模型请求还会带上 `prev_error` 提醒，说明中断原因，
不重复引用已保存的请求。旧消息只作背景，以当前问题为准。

- **轨迹未保存时的后备线索**：`services/agent/error_feedback.py` 的 `LastOutcome` 保存终态和脱敏摘录。
  失败（含 `SESSION_ERROR`）、超时或 `#stop` 时，记录本轮请求和 `EnqueuedMessagesEvent`
  已确认注入的玩家补充。仍在排队的补充由交接逻辑处理，不从进度表推断送达情况。
  摘录沿用进度摘要的脱敏规则，并在凭据字段前截断（包括 `API key`、`Token是…` 等写法）。
  不引用半截回答、工具调用或思考内容。
- **一次性与预算**：`AgentApplication` 在玩家锁内取走上轮终态，按 `volatile` 提醒注入。
  连续中断时按时间顺序记录，合并相邻重复摘录，每条最多摘录 192 字。超过五条时只保留
  最近四条，并标明有省略。超出 `agent.reminder_max_tokens` 时先缩短摘录，再退回原错误提示。
- **提醒内容**：例如 `上一轮请求超时（REQUEST_TIMEOUT）。`。是否续做、查询回执或重试工具由模型决定。
- **临时提醒的保留范围**：只在当前连接、玩家、对话内有效。成功后清空，切换对话或断线时丢弃。
  提醒不写入 `turn` 或 `messages`，也不增加 `#list` 轮次。
- **审计**：`step.error_feedback` 记录来源终态；`step.reminder` 的预览不复制玩家摘录。
  核对实际注入内容时，查看下一轮首次模型请求的输入实录。
- **未实机验证**：`tests/test_error_feedback.py` 用 `FunctionModel` 检查请求内容、中断轨迹和成功历史；
  真实模型如何续做、游戏内的最终效果仍需实机确认。

## 回合中途消息（steering / queue）

玩家在 Agent 执行途中再发一条消息时，默认以 `steer` 注入当前 run：实现位于
`services/agent/steering.py` 的 `SteerInbox` + `SteeringCapability`，在
`before_model_request` / `after_model_request` 两个钩子里取走消息并
`ctx.enqueue(..., priority="asap")`。消息出现在下一次 model request（通常是下一次工具调用
之后）；若在最后一条回复流式期间到达，会 redirect 出一次额外请求。steer 不创建新 task、
不改变 `response_id`、不递增 generation，消息随本轮 `new_messages()` 写入 JSONL `turn`。

配置（`config.json` → `agent`）：

```jsonc
"mid_turn": {
  "mode": "steer",        // steer | queue；queue 是旧行为：独立的一轮排在当前轮之后
  "notify_in_game": true  // steer 受理时发一条灰色 tellraw
}
```

- 只有当前轮仍接收补充、且玩家选择的实例与当前轮一致时，`submit` 才返回 `STEERED`。
  比较实例名而非模型 ID；未指定实例时按默认实例判断。切换实例、压缩历史或正在发送终态时，
  新问题作为独立轮次排队。
- 运行中、已排队的请求和未送达的补充共用 `agent.max_pending_per_player`，超限返回 `BUSY`。
- `#stop` / 断线丢弃未送达的补充。正常完成或失败时，残留补充由原实例续跑，排在后到的新问题之前。
  交出玩家锁前完成工作区草稿处理和计划结算，游戏端清理在锁外等待。
- `text.delta` 用于预览，`text.done` 只使用已写入历史的最终答复，不能拼接改口前的内容。
- 审计新增 `step.steered`（`enqueue_id`、`text_chars`），审计关闭时 no-op。
- **未实机验证**：真实 MCBE 客户端下「工具执行中再发一条」与「流式回复中再发一条」的
  端到端行为尚未实机验证；离线测试使用 `FunctionModel`。

## 终态与历史

- 已运行的聊天在原会话追加 JSONL，`status` / `code` 单独记录终态。中断保留有效消息，
  缺失工具回执按 `interrupted` 配对，不向玩家输入追加中断说明。只有成功才写最终回答。公开轮次实时发送正文，终态不重复广播。
  失败时保留 `partial_text` 并写入审计（状态 `error`）。
- 成功只来自 `AgentRunResultEvent`；超时、取消、usage limit、异常都转成明确的终止状态。
- 离线测试用 `FunctionModel`，不要请求真实付费 API。
