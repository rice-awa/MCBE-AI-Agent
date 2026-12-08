# 设计：回合中途消息（steering / queue）

需求与验收见 `prd.md`。本文只讲机制、边界、数据流与取舍。

## 1. 结论

用 pydantic-ai 2.77 原生的 `RunContext.enqueue(..., priority="asap")`，在
`before_model_request` / `after_model_request` 两个 capability 钩子里把"回合中途消息"注入
当前 run。queue 模式不新增机制，复用现有 per-player `asyncio.Lock` 排队。

不引入 `Agent.iter`、不修改 `run_stream_events` 的驱动方式、不改 JSONL 格式。

## 2. 已实测的 pydantic-ai 行为

用本仓库 venv（pydantic-ai 2.77.0）与 `FunctionModel` 验证：

1. **工具循环中注入**：工具执行时把文本放进 inbox；下一次 `before_model_request` 中
   `ctx.enqueue(text)`，该文本出现在**同一个** model request 末尾的 `UserPromptPart`。
   ```
   request 2:
     ModelRequest  UserPromptPart 'original task'
     ModelResponse ToolCallPart
     ModelRequest  ToolReturnPart 'tool ok'
     ModelRequest  UserPromptPart 'STEER: use the other door'
   ```
2. **最后一条回复流式期间注入**：在 `after_model_request` 中 drain 并 `enqueue(asap)`，
   run 会再发起一次请求（redirect），消息进入 `new_messages()`，不会丢失。
3. 从 `AbstractCapability`（默认 authority `operator`）enqueue 的纯文本仍以普通
   `UserPromptPart` 落库，不会被包装成 capability data part。

## 3. 边界

**新增**
- `services/agent/steering.py`：`SteerInbox`（有界 FIFO）+ `SteeringCapability`。
- `tests/test_steering.py`。
- `config/settings.py` 的 `MidTurnConfig`（嵌在 `AgentConfig`）。
- `SubmitResult.steered()`；审计事件 `step.steered`。

**修改**
`services/agent/agent_core.py`（`build_agent` 挂 capability；事件循环识别
`EnqueuedMessagesEvent`）、`services/agent/tools/deps.py`（`steering` 字段）、
`services/agent/application.py`（inbox 注册 / 注销 / 残留重排）、`config.example.json`、
`prompts/system.md`、`cli.py`、`README.md`、`CLAUDE.md`、`docs/dev/development.md`。

**不改**
JSONL 格式与 `history.py`、`AgentApplication` 的 generation / 取消语义、网关路由、
`TextDelivery`、SDK。

## 4. 数据流

```text
玩家第二次发消息
      │
      ├─ mode=queue ──> 现有 submit 路径：新 task 阻塞在 per-player lock
      │
      └─ mode=steer ──> 活跃 run 的 SteerInbox.push(text)
                              │
                    before_model_request（工具结果之后）
                              │  drain + ctx.enqueue(asap)
                              ▼
                    下一次 model request 末尾的 UserPromptPart
                              │
                    after_model_request（最后一条回复之后）
                              │  drain + ctx.enqueue(asap) → redirect 一次
                              ▼
                    final.new_messages() 随本轮 JSONL 落盘
```

## 5. 关键实现点

### `SteerInbox`

```python
class SteerInbox:
    def __init__(self, capacity: int) -> None: ...
    def push(self, text: str) -> bool: ...   # 满则 False
    def drain(self) -> list[str]: ...
    def __len__(self) -> int: ...
```

只在事件循环内读写，不需要锁。`drain()` 返回并清空，保证每条消息只注入一次。

### `SteeringCapability`

```python
class SteeringCapability(AbstractCapability[AgentDeps]):
    async def before_model_request(self, ctx, request_context):
        self._drain(ctx)
        return request_context

    async def after_model_request(self, ctx, *, request_context, response):
        self._drain(ctx)
        return response
```

`ctx.deps.steering is None` 时 no-op。能力常驻，是否生效由每轮 deps 决定，因此
`build_agent` 不需要按配置分支。

### `AgentApplication`

- `self._steer_inboxes: dict[PlayerKey, SteerInbox]`。
- `submit()` 在 `_pending` 检查之后、创建 task 之前插入：
  ```python
  if self._settings.agent.mid_turn.mode == "steer":
      inbox = self._steer_inboxes.get(player_key)
      if inbox is not None:
          if len(inbox) + self._pending[player_key] >= max_pending:
              return SubmitResult.busy()
          inbox.push(prompt)
          ...  # notify + audit
          return SubmitResult.steered()
  ```
- `_run()` 在 `run_agent` 前创建 inbox 并注册；`deps=AgentDeps(..., steering=inbox)`。
- `_run()` 在 `run_agent` 返回后立即注销 inbox（不等 commit），让 commit 期间到达的消息
  走普通 queue；`finally` 再兜底注销一次。
- 残留消息重排：
  - 正常完成 / 失败 → `submit(..., sink=sink)` 重新入队为下一轮（此时 inbox 已注销，走普通
    queue 路径）。复用同一 `TextDelivery` 前先调用其新增的 `reset()`，清掉 `_pending` /
    `_full` / `_thinking_*`，避免上一轮文本混进新的 `text.done`；
  - `asyncio.CancelledError`（`#stop` / 断线）→ 丢弃，不自动续跑。

> `reset()` 只加在 `TextDelivery` 上；`AgentApplication` 用 `getattr(sink, "reset", None)`
> 判断后调用，测试里的 `Collector` 无需实现。

### 网关

`STEERED` 保持 `accepted=True`，`host.chat.submit` 与 `handle_chat` 无需改分支；addon 只在
`accepted=False` 时提示忙。

### 审计

`run_agent` 事件循环新增：

```python
elif isinstance(event, EnqueuedMessagesEvent):
    _audit_emit(audit, "step.steered", {
        "enqueue_id": event.enqueue_id,
        "text_chars": sum(len(p.content) for m in event.messages
                          for p in m.parts if isinstance(p, UserPromptPart)),
    })
```

审计关闭时 `audit is None`，no-op。

## 6. 取舍

- **不用 `when_idle`**：它把消息折进同一个 run/turn，和"整轮结束后再处理"的 queue 语义不符，
  且会让 JSONL 的轮次边界与用户预期不一致。
- **不做消息撤回**：`dequeue` 属于 UI 交互能力，本任务只做注入。
- **不改 `Agent.iter`**：`run_stream_events` 已能满足注入；改成手动驱动 run 会破坏现有事件、
  超时、取消与审计路径，收益不抵成本。

## 7. 风险

| 风险 | 处理 |
|------|------|
| `before_model_request` 在首轮也触发，可能把注册前就存在的消息注入首请求 | inbox 在 `run_agent` 前创建，首轮 drain 为空；注册前到达的消息走 queue |
| 最后一条回复之后、run 结束之前到达的消息 | `after_model_request` 覆盖流式期间；`run_agent` 返回后立即注销 inbox，commit 期间的消息走 queue；`finally` 残留重排兜底 |
| 残留重排复用 sink 会污染 `TextDelivery` | 新增 `TextDelivery.reset()`，重排前清空缓冲 |
| steer 消息被模型误当成新任务 | 系统提示词明确"执行途中的用户消息是修正/补充" |
| `#stop` 后残留消息自动续跑 | `CancelledError` 分支丢弃残留 |
