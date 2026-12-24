有，而且我认为**工具回执值得专门做一次精简**。我对照了最近两场对话的 JSONL、审计记录中的模型输入，以及工具返回代码，确实存在不少冗余。

不过要区分两件事：**审计记录里的重复字段，不一定全部进入了模型上下文。**

## 1. `execute_js`：携带了过多内部运行信息

这是第 47 场对话中一次实际的模型输入，简化了具体数值：

```json
{
  "ok": true,
  "status": "executed",
  "execution_phase": "completed",
  "side_effects": "possible",
  "value_preview": "{\"yaw\":-114.38,\"pitch\":13.57}",
  "value_type": "object",
  "data": {
    "round_trip_ms": 321,
    "queue_ms": 2,
    "execution_ms": 9,
    "transport_estimate_ms": 310,
    "execution_id": "9fabb63a..."
  }
}
```

模型只是想知道玩家朝向，却收到了网络延迟、排队耗时、执行耗时以及内部执行 ID。

我认为这种简单查询返回下面这样就够了：

```json
{
  "status": "completed",
  "value": {
    "yaw": -114.38,
    "pitch": 13.57
  }
}
```

尤其是 `value_preview`，目前还存在 JSON 字符串嵌套 JSON 的情况，增加了不必要的转义。完整且可解析的结果可以直接返回结构化值。

## 2. `run_command`：重复返回输入和错误

第 47 场共调用了 **27 次命令工具**，每次都把命令原文返回给模型。

例如：

```json
{
  "ok": true,
  "status": "ok",
  "executor": "server",
  "command": "fill -35 -61 -45 -29 -61 -39 minecraft:oak_planks",
  "output": "49 个方块已填充"
}
```

模型自己刚生成的命令，没有必要再完整复述一次。工具调用 ID 已经能够关联请求和响应。

建议：

```json
{
  "ok": true,
  "output": "49 个方块已填充"
}
```

失败时还有更明显的重复。实际模型输入中有 **4 次** `message` 和 `output` 内容完全相同：

```json
{
  "ok": false,
  "status": "failed",
  "executor": "server",
  "command": "...",
  "message": "无法放置方块",
  "output": "无法放置方块"
}
```

建议：

```json
{
  "ok": false,
  "error": "无法放置方块"
}
```

## 3. 动态 JS 的原始回执存在显式重复

在 [contracts.py:200](services/agent/contracts.py#L200) 中：

```python
result["data"] = self.data
for key in (
    "typecheck_status", "diagnostics", "type_profile",
    "truncated", "remote_receipt", "execution_id",
):
    if key in self.data:
        result[key] = self.data[key]
```

这里直接把 `data` 中的部分字段又复制到了顶层。

第 46 场某次调用，单份 `diagnostics` 就约有 1,297 个字符，在持久化的原始回执中出现了两份。

不过我核对了模型输入记录，这部分顶层与 `data` 的重复已经没有同时出现，所以不能把它全部算成实际 Token 浪费。

## 4. 哪些字段应该保留？

| 字段 | 建议 |
|---|---|
| `ok`、`status` | 简单结果保留一个即可 |
| `message`、`output` | 相同时只保留一份 |
| `command` | 默认不回显 |
| `executor` | 实际执行通道与预期不同时保留 |
| `round_trip_ms` | 仅审计 |
| `queue_ms` | 仅审计 |
| `execution_ms` | 仅审计，性能异常时可提供 |
| `transport_estimate_ms` | 仅审计 |
| `execution_id` | 默认仅审计，需要追踪时提供 |
| `value_type` | 结构化值可推断时省略 |
| `diagnostics` | 保留有效诊断，去重 |
| `execution_phase` | 保留执行阶段语义 |
| `side_effects` | 失败或结果未知时必须保留 |
| `truncated` | 发生截断时必须保留 |
| 空字符串、空数组、无意义的 null | 默认省略 |

## 5. 我更推荐从架构上解决

现在的问题是，工具回执同时承担了太多职责：

- 给模型做下一步决策。
- 给审计平台排查问题。
- 给宿主判断执行状态。
- 给任务进度系统记录真实回执。
- 给会话历史持久化。

这几者需要的信息并不相同。

建议保留完整的内部结果，在进入模型上下文之前做一次独立的精简：

```text
完整工具执行结果
    ├── 审计平台：完整记录
    ├── 任务进度：完整执行语义
    ├── 宿主逻辑：完整状态
    └── 模型上下文：精简后的决策信息
```

这样也不会为了节省 Token 而破坏现有的错误恢复和执行确认机制。

**我的判断是，这项优化比单纯调整上下文压缩阈值更值得优先做。** 因为冗余工具结果会随着后续模型请求反复进入上下文。即使缓存命中率很高，它们仍然占据上下文窗口，干扰模型判断。

核心原则就一句话：**模型需要知道发生了什么、结果是什么、下一步能做什么，而不是宿主内部如何完成了这次调用。**
