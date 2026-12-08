# 设计：统一 system_remind 上下文注入通道

需求与验收见 `prd.md`。本文只讲机制、边界、数据流与取舍。

## 1. 结论

用项目已依赖的 `pydantic-ai-harness==0.77.0`（与 `pydantic-ai==2.77.0` 严格同版本配对，
见 `requirements.txt:7-9`）的 `SystemReminders` 作为注入通道：

- `build_agent` 挂 `SystemReminders(dynamic_reminders=[...])`，回调读取
  `ctx.deps.reminder_text`。
- `services/agent/reminders.py` 仍是唯一组装入口：去重、优先级、预算、渲染
  `<system_remind>`，结果写入 `AgentDeps.reminder_text`。
- volatile 由 harness 的 request-scoped `ReminderPart` 承载，只出现在本次 model request；
  durable 继续走 `turn` 行独立字段 + `load()` 重放。**不用** `Reminder(scope='conversation')`
  ——它会把提醒写进模型历史，污染 JSONL 与轮次边界。
- 不手插 `ModelRequest(SystemPromptPart)`，不改 `instructions`，不改 JSONL 既有 schema。

## 2. 已实测的 harness 行为

本仓库 venv（Python 3.14、pydantic-ai 2.77.0、pydantic-ai-harness 0.77.0）用
`FunctionModel` 离线验证：

1. **注入位置**：`dynamic_reminders` 回调每个 model request 求值一次，返回文本作为
   request-scoped `ReminderPart` 追加在请求尾部；前面的历史不变。
2. **落库风险**：`final.new_messages()` 包含 `ModelRequest(parts=[ReminderPart])`，且
   `ModelMessagesTypeAdapter.dump_python/validate_python` 可无损 round-trip。当前
   `run_agent` 把 `new_messages()` 直接交给 `append_turn`
   （`services/agent/agent_core.py:466`、`services/agent/application.py:379`），不处理就会
   把 volatile 提醒写进 JSONL。必须在持久化边界剔除。
3. **事件**：`run_stream_events` 能收到 `ReminderFiredEvent`（实测序列
   `ReminderFiredEvent, EnqueuedMessagesEvent, PartStartEvent, ...`），可用于审计核对。
4. **标签**：动态提醒原样注入；回调返回 `<system_remind>...</system_remind>` 被接受，不触发
   `check_operator_text`。`Reminder.tag` 在 0.77.0 的默认值已是 `None`（省略会告警）。
5. **触发频率**：每个 model request 都求值；带工具调用的一轮会注入多次，
   `new_messages()` 可能出现多条 `ReminderPart` 消息。
6. **构造约束**：`SystemReminders` 要求 `reminders` 与 `dynamic_reminders` 至少一个非空；
   只挂动态回调、返回 `None` 时不会注入。

## 3. 边界

**新增**

- `services/agent/reminders.py`：`Reminder`、`build_reminder_text()`（去重/优先级/预算/渲染）、
  `strip_reminder_parts()`（持久化前剔除 harness part）。
- `tests/test_reminders.py`。

**修改**

- `services/agent/agent_core.py`：`build_agent` 挂 `SystemReminders`；`run_agent` 用
  `strip_reminder_parts()` 处理 `final.new_messages()` 后再放进 `RunOutcome.messages`。
- `services/agent/tools/deps.py`：`AgentDeps.reminder_text: str | None = None`。
- `services/agent/application.py`：`_run` 在裁剪前组装提醒并放进 `AgentDeps`；裁剪预算计入
  提醒文本；成功轮次把 durable 条目交给 `append_turn`。
- `services/agent/context.py`：`trim_history_with_model` 增加可选 `reserve_text: str = ""`，
  只用于预算，不改变裁剪算法；`_estimate_text` 改为公开的 `estimate_text_tokens`，同步更新
  `context.py` / `compaction.py` 的调用点，供提醒预算复用同一口径。
- `config/settings.py` + `config.example.json`：`agent.reminder_max_tokens`（默认 `400`，
  `ge=1`）。
- `services/agent/history.py`：`append_turn` 增加可选 `reminders` 字段；新增
  `latest_durable_reminders()`。
- `config/observability.py`：沿用 `record_step_event`，新增 `step.reminder` 事件，不改事件表
  结构。

**不改**

SDK、`--audit` 语义、既有 `turn` / `summary` schema（只加可选字段）、游戏内命令树、
压缩算法本身、四个 provider 的构造方式。

## 4. 数据流

```text
_run
 ├─ history = store.load(player, conversation)
 ├─ durable = store.latest_durable_reminders(player, conversation)
 ├─ items    = durable + 本轮来源（批次 1 留空入口）
 ├─ reminder_text = build_reminder_text(items, max_tokens=settings.agent.reminder_max_tokens)
 ├─ trimmed  = trim_history_with_model(history, ..., reserve_text=reminder_text)
 ├─ run_agent(..., deps=AgentDeps(..., reminder_text=reminder_text))
 │     └─ SystemReminders.dynamic_reminders(ctx) -> ctx.deps.reminder_text
 │           └─ ReminderPart 追加到本次 model request 尾部
 ├─ new_messages 经 strip_reminder_parts() 剔除 ReminderPart
 └─ 成功：append_turn(messages=..., reminders=本轮 durable)
```

## 5. 关键实现点

### `Reminder` 与 `build_reminder_text`

```python
@dataclass(frozen=True, slots=True)
class Reminder:
    key: str
    text: str
    priority: int = 0
    durability: Literal["volatile", "durable"] = "volatile"


def build_reminder_text(
    items: Sequence[Reminder], *, max_tokens: int
) -> str | None: ...
```

- 按 `key` 去重：保留 priority 最高者；同 priority 保留后出现者（最新覆盖）。
- 按 priority 降序累加，超 `max_tokens` 丢弃低优先级；至少保留最高优先级一条。
- 空列表，或全部超预算且策略不允许保留 → `None`（不注入）。
- 预算按 `max_tokens` 计：每条候选按“渲染后的单行 + bullet”用
  `services/agent/context.estimate_text_tokens` 估算，`<system_remind>` 包装开销单独计入；
  与裁剪预算同一口径，不引入 tokenizer 依赖。
- 渲染固定为：

  ```text
  <system_remind>
  - text1
  - text2
  </system_remind>
  ```

- 纯函数，不抛异常。`max_tokens` 来自 `agent.reminder_max_tokens`；`estimate_text_tokens`
  对 ASCII 约 4 字符/token、非 ASCII 约 1 字符/token，与 `token_budget()` 完全一致。

### 注入回调

```python
def _deps_reminder(ctx: RunContext[AgentDeps]) -> str | None:
    return ctx.deps.reminder_text
```

`build_agent` 内：

```python
capabilities=[SystemReminders(dynamic_reminders=[_deps_reminder])]
```

回调必须 total：`reminder_text` 为 `None` 或空串时返回 `None`。回调抛异常会让整轮失败，
因此不在回调里做 I/O。

### 持久化边界

`strip_reminder_parts(messages)` 只剔除 `ReminderPart`（以及未来可能的
`GeneratedReminderPart`），**不要**剔除所有 capability part——steering 等能力可能合法地产生
其他 capability part。过滤放在 `run_agent` 构造 `RunOutcome` 之前，保证所有调用方拿到的
`messages` 都可落库。

### 预算

提醒文本在裁剪前算好，通过 `reserve_text` 进入 token 预算，避免“裁完再注入”导致实际请求
超窗。`reserve_text` 只参与 `token_budget()` 的 `instructions` 项，不改变 `split_turns` /
工具配对保留逻辑。

### durable

- **不把 reminder 写进 JSONL 的 `messages`**：`ReminderPart` 是 request-scoped，重放时不会再
  发送；写进去只会让历史膨胀、让压缩按轮切分时多出非对话消息。审计已经记录本轮注入内容
  （`step.reminder`），会话 JSONL 只承载真正的对话。
- durable 只写**结构化条目**（`key` / `text` / `priority`）到 `turn` 行独立字段，不写渲染后的
  `<system_remind>` 文本，也不写成 capability part；下一轮重新组装，去重/预算仍然生效。
- `append_turn(..., reminders=[...])` 不混入 `messages`，不影响 `list()` 轮次计数。
- `latest_durable_reminders()` 读最后一条 `turn` 行；`_run` 把它与本轮条目合并后再写回，
  形成 carry-forward。失败/取消轮次不写行，上一轮 durable 自然保留。
- volatile 条目永不进入 `append_turn`。

## 6. 审计

`_run` 在组装后调用 `record_step_event(response_id, "step.reminder", {...})`：

```json
{"keys": ["..."], "chars": 123, "injected": true, "preview": "…"}
```

- 审计关闭时 `step_event_recorder` 返回 `None`，no-op。
- `preview` 在调用方截断（如 200 字符），避免绕过 `_step_payload` 的字段限长；完整文本不写入
  长期审计。
- `ReminderFiredEvent` 作为交叉核对：若事件流出现而 `step.reminder.injected=false`，说明接线
  异常。

## 7. 与压缩/裁剪

提醒在 `trim_history_with_model` 之前组装，只通过 `reserve_text` 影响预算；注入发生在 harness
的 `before_model_request`，不会被 `split_turns` 当成历史轮次。`compaction.enabled=false` 时
路径相同，只是不调用摘要。

## 8. 失败与回滚

| 情况 | 行为 |
|------|------|
| 无条目 / 全部超预算 | `reminder_text=None`，回调返回 `None`，无 `ReminderPart`，行为与现状一致 |
| 单条超预算 | 按优先级截断；至少保留最高优先级一条 |
| 回调异常 | 视为编程错误；`build_reminder_text` 保证不抛，回调只读 deps |
| provider 拒绝注入 part | 走现有 `LLM_ERROR` 终态；失败轮次不写 JSONL |
| 回滚 | 移除 `SystemReminders` 挂载与 `reminder_text` 字段即恢复现状；纯加法 |

## 9. 未实机验证

- `<system_remind>` 在四个真实 provider 协议（OpenAI Chat Completions / Responses /
  Anthropic Messages / Google GenerateContent）上的渲染与接受度。`FunctionModel` 下它被包成
  `<system>…</system>` 用户 part；Anthropic 原生支持时走 `clear_at` 系统消息，其他协议行为
  需真实请求冒烟。
- 真实 MCBE 客户端下的端到端注入与多轮压缩组合。
- harness 版本升级：`pydantic-ai-harness` 与 `pydantic-ai` 必须同步升级
  （`requirements.txt:7-9` 已注明），升级后需重跑本文第 2 节的实测项。
