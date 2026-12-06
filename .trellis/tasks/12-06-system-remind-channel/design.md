# 设计：统一 system_remind 上下文注入通道

## 1. 现状（接入点）

| 事实 | 证据 |
|------|------|
| 每轮 `_run` 从 JSONL `load()` 历史，压缩/裁剪后 `run_agent(history=trimmed, prompt=text)` | `services/agent/application.py` `_run` |
| `run_agent` 用 `agent.run_stream_events(prompt, message_history=list(history), ...)`，`prompt` 是本轮用户输入 | `services/agent/agent_core.py` |
| 系统提示词是构造期 `instructions`（启动读一次，不热重载） | `services/agent/prompts.py` |
| 审计步骤事件通道 `record_step_event(request_id, type, payload)`，同步、不抛异常、关闭时 no-op | `config/observability.py` |
| 失败/取消轮次不写 JSONL | `services/agent/application.py` |

## 2. 边界

**新增**
- `services/agent/reminders.py`：`Reminder` 条目模型、`ContextReminder` 组装器、`build_reminder_text()` 纯函数（预算/去重/优先级/渲染 `<system_remind>`）。
- `tests/test_reminders.py`。

**修改**
- `services/agent/application.py`：在 `_run` 最终组装阶段调用组装器，把提醒文本作为**额外的 history 前缀消息**注入（`ModelRequest` + `SystemPromptPart`，不改 `instructions`、不写历史）。
- `services/agent/agent_core.py`：`run_agent` 接受可选的 `reminders: Sequence[str]`，内部转成一条注入消息拼到 `message_history` 之前（若是 `SystemPromptPart` 则作为本轮系统提示增量）。
- `config/observability.py`：注入内容走 `record_step_event(request_id, "step.reminder", {...})`（或复用既有事件类型，二选一，实现时确认）。

**不改**
SDK、`--audit` 语义、三张表 schema、游戏内命令树、压缩算法本身。

## 3. 数据模型

```python
@dataclass(frozen=True, slots=True)
class Reminder:
    key: str                 # 去重键（同 key 只保留最新）
    text: str                # 提醒正文
    priority: int = 0        # 越大越优先保留
    durability: Literal["volatile", "durable"] = "volatile"
```

- **volatile**：只在本轮请求可见，绝不进入 JSONL；下一轮不再出现（除非再次注入）。
- **durable**：随本轮成功轮次持久化——但因为失败/取消不写 JSONL，durable 也只在成功轮次写入。
  实现：durable 条目在成功 `append_turn` 时作为该 turn 的附加字段（`reminders: [...]`），
  `load()` 时把上一条 turn 的 durable 提醒重新注入到下一轮；**不混入 assistant 文本**。

## 4. 组装与渲染

`build_reminder_text(items, *, max_tokens) -> str | None`：
1. 按 `key` 去重（保留 priority 最高/最新）。
2. 按 priority 降序，逐条累加估算 token，超 `max_tokens` 截断或丢弃低优先级。
3. 渲染：
   ```
   <system_remind>
   - <text1>
   - <text2>
   </system_remind>
   ```
   空列表返回 `None`（不注入，行为与现状逐字节一致）。
4. `_estimate_text` 复用 `services/agent/context.py` 的口径做预算。

## 5. 注入方式（不污染历史）

- 注入是**每轮组装期的瞬态**，不是历史。实现为在传给 `run_stream_events` 的
  `message_history` 前插一条 `ModelRequest(parts=[SystemPromptPart(content=<system_remind 文本>)])`。
  这样模型能看到它，但它不属于上一轮，也不会被 `append_turn` 的 `outcome.messages` 收进去。
- `durable` 语义（如需跨轮）：把 durable 条目写进 `turn` 行的独立字段，`load()` 仅用于重放注入，
  不进 `messages` 数组，故不污染会话正文、不计入 `list()` 轮次。

## 6. 审计

- `record_step_event(response_id, "step.reminder", {keys, chars, injected: bool})`；审计关闭 no-op。
- 轨迹层：可选新增 `reminder` step（低优先级，默认不渲染也可）；本任务至少保证事件可见。

## 7. 与压缩/裁剪的关系

- 注入**发生在最终 prompt 组装阶段**（`trim_history_with_model` 之后、`run_agent` 之前），
  不会被 `split_turns` 当成历史轮次；压缩只作用于历史，注入不干扰其轮次边界。

## 8. 失败与回滚

| 情况 | 行为 |
|------|------|
| 无条目 | 不注入，行为与现状逐字节一致 |
| 超预算 | 按优先级截断，至少保留最高优先级一条（或全丢，配置决定） |
| 注入发送失败 | 不影响本轮终态（与事件同理，best-effort） |
| 回滚 | 移除组装调用即恢复现状（纯加法） |

## 9. 未实机验证

- 真实 MCBE 客户端下 `<system_remind>` 注入是否被 provider 正确处理（各协议对 SystemPromptPart
  的位置/数量限制不同，需逐 provider 冒烟）。
