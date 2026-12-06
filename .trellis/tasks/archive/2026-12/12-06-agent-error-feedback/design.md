# 设计：让 Agent 看见错误反馈

## 1. 现状（接入点）

| 事实 | 证据 |
|------|------|
| `_run` 的终态：成功 emit `RunCompleted`、失败/取消 emit `RunFailed(code, message)` | `services/agent/application.py` |
| 失败/取消/超时不写 JSONL；只有成功 `append_turn` | `services/agent/application.py` / `history.py` |
| 每玩家运行时在 `PlayerRuntime` / `AgentApplication` 的 `_active`/`_locks` 等内存结构 | `core/session.py` / `application.py` |
| 注入通道由 `system-remind-channel` 提供 | `services/agent/reminders.py` |

## 2. 边界

**新增**
- 每玩家「上一轮终态」缓存（`dict[PlayerKey, LastOutcome]`），记录 code/message/kind。
- 在成功/失败/取消路径写入该缓存；成功轮次后清空「错误」标记。

**修改**
- `services/agent/application.py`：`_run` 结束处记录/清除上一轮终态；下一轮 `_run` 组装时若有
  上一轮错误，构造一条 `Reminder(volatile)` 交给注入通道。

**不改**
终态语义、JSONL 写入规则（仍只成功轮次入库）、游戏内提示（已存在）。

## 3. 数据模型

```python
@dataclass(frozen=True, slots=True)
class LastOutcome:
    kind: Literal["ok", "failed", "cancelled", "timeout"]
    code: str | None = None
    message: str | None = None
    turn_index: int = 0   # 递增，避免重复注入同一轮
```

## 4. 数据流

```
_run 结束：
  成功  -> _last_outcome[key] = ok
  取消  -> _last_outcome[key] = cancelled(code)
  失败  -> _last_outcome[key] = failed(code, message)
_run 开始（下一轮，组装注入）：
  prev = _last_outcome.get(key)
  if prev and prev.kind != "ok" and not prev.consumed:
      reminders.append(Reminder(key="prev_error", text=_render(prev), durability="volatile"))
      mark consumed（volatile 只在紧接的下一轮注入一次）
```

- **保留范围**：同连接内有效；断线重连后 `PlayerKey` 变化或运行时重置，错误提醒丢失（可接受，
  文档写明）。若需跨重连，另存独立文件（本任务可不做，写明取舍）。
- **一次性**：注入一次后标记 consumed，不长期驻留（volatile 语义）。

## 5. 渲染

- 取消：`上一轮对话被中断(#stop/CANCELLED)，未完成。`
- 超时：`上一轮对话因超时(TIMEOUT)中断。`
- 失败：`上一轮对话失败(<code>)：<message>。`
- 包进 `<system_remind>`（由注入通道统一渲染，本任务只提供条目）。

## 6. 审计

- 注入走 `step.reminder`（由通道产生）；本任务可额外发 `step.error_feedback` 记录来源终态。

## 7. 失败与回滚

| 情况 | 行为 |
|------|------|
| 上一轮成功 | 不注入 |
| 无上轮状态（首次） | 不注入 |
| 注入失败 | 不影响本轮终态 |
| 回滚 | 移除注入调用即恢复 |

## 8. 未实机验证

- 真实客户端下 `#stop` / 断线后重连的错误提醒表现（重连会重置运行时，提醒可能丢失）。
