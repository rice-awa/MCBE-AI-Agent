# 设计：上下文自动压缩（摘要式 compaction）

本文只讲边界、契约、数据流与取舍。需求与验收见 `prd.md`，执行顺序见 `implement.md`。

## 1. 现状（已核实）

| 事实 | 证据 |
|------|------|
| 当前只有确定性整轮裁剪，无摘要 | `services/agent/context.py:158-268`；`services/agent/application.py:10-11` |
| 每轮：载入 → `bound_turns(20)` → `trim_history_with_model` → `run_agent` | `services/agent/application.py:258-282` |
| 预算 = `context_window - context_output_reserve_tokens - estimate(instructions)` | `services/agent/context.py:87-92` |
| 压缩点在 `run_agent` 之前，`response_id` 已由 `record_request_start` 建好 | `services/agent/application.py:177-184` |
| 审计步骤事件通道可用且同步、不抛异常 | `config/observability.py:279-311` |
| 轨迹 `StepKind` 封闭，`format.ts` 用 `Record<StepKind,string>` | `tools/audit/web/src/types.ts:9`、`tools/audit/web/src/format.ts:71` |
| 游戏内事件封闭 union，`TextDelivery.handle` 分发 | `services/agent/events.py:45`、`services/gateway/delivery.py:127-140` |
| harness 0.77.0 与 pydantic-ai 2.77.0 严格配对；`compact_now` 可在 run 外驱动策略 | PyPI 元数据；`pydantic_ai_harness/compaction/_manual.py` |
| `SummarizingCompaction.compact()` 输出 = 摘要 `ModelRequest(CompactionPart)` + 保留后缀 | `pydantic_ai_harness/compaction/_summarizing_compaction.py:863-920` |
| 摘要 part 带私有元数据标记，才能被 `extract_previous_summary` 识别为"自己写的" | `pydantic_ai_harness/compaction/_summary.py:29-80` |

## 2. 边界

**新增**
- `services/agent/compaction.py`：触发判断、尾部轮次选择、`compact_now` 编排、摘要提取/截断、失败降级。
- `tests/test_compaction.py`：纯函数 + `FunctionModel` 集成测试。
- `config/settings.py` 的 `CompactionConfig`（嵌在 `AgentConfig`）。
- `ConversationStore.append_summary` + `load` 应用摘要。
- `services/agent/events.py` 的 `Notice`。
- 审计事件 `step.compaction_*` 与轨迹 kind `compact`。

**修改**
`requirements.txt`、`config.example.json`、`services/agent/application.py`、
`services/agent/history.py`、`services/gateway/delivery.py`、`config/observability.py`（仅导出/注释）、
`tools/audit/trajectory.py`、`tools/audit/server.py`、`tools/audit/web/src/types.ts`、
`tools/audit/web/src/format.ts`、`cli.py`、`CLAUDE.md`、`README.md`、`docs/dev/development.md`。

**不改**
`services/agent/context.py`（复用其 `split_turns` / `estimate_tokens` / `token_budget` /
`trim_history_with_model`）、SDK、`--audit` 语义、三张表 schema、游戏内命令树、审计前端账本渲染
（由 `12-06-audit-trajectory-ui` 负责）。

## 3. 依赖

```text
pydantic-ai==2.77.0
pydantic-ai-harness==0.77.0   # 新增；该版本 pin pydantic-ai-slim==2.77.0
```

`requirements.txt:8` 的注释由 "Core only; the Harness is intentionally not installed."
改为说明：只使用 harness 的 `pydantic_ai_harness.compaction` 子模块，升级必须与
`pydantic-ai` 严格同版本（0.77.x ↔ 2.77.x）。

导入面（全部来自 `pydantic_ai_harness.compaction`）：
`SummarizingCompaction`、`SlidingWindowCompaction`、`FallbackCompaction`、`compact_now`。
不导入私有模块；摘要消息原样序列化落盘，避免依赖 `_summary.py` 的私有元数据键。

## 4. 数据流

```
AgentApplication._run
  ├─ store.load(player, conversation)            # 已应用最后一條 summary 行
  ├─ if compaction.enabled:
  │     outcome = await maybe_compact(history, model, settings, response_id, sink)
  │     history = outcome.history                # 成功=摘要历史；失败=原历史
  │   else:
  │     history = bound_turns(history, max_history_turns)
  ├─ trimmed = await trim_history_with_model(history, 预算)   # 最终兜底，始终执行
  └─ run_agent(history=trimmed, ...)
```

- **`maybe_compact`**（`services/agent/compaction.py`）：
  1. `budget = token_budget(...)`；`estimate_tokens(history) <= budget` → 直接返回，零模型调用。
  2. 选尾部：最后 `max_history_turns` 轮；若尾部自身估算 > `budget - summary_max_tokens`，
     从最旧开始丢整轮，至少保留 1 轮。`keep_messages = 尾部消息数`。
  3. `asyncio.timeout(compaction.timeout_seconds)` 内调用
     `compact_now(strategy, history, model=summary_model, usage=usage, conversation_id=conversation)`。
  4. 结果里找最后一个 `CompactionPart`：找到 → 摘要前缀 + 保留后缀；按
     `summary_max_tokens` 截断摘要正文（保留 part 元数据）；没有 part → 视为降级。
  5. 返回 `CompactionOutcome(history=..., status="skipped|summarized|failed", ...)`。
- 触发是**惰性**的：只在第 1 步超预算时发生；未超预算不构造策略、不调用模型。

## 5. 策略构造

```python
FallbackCompaction(
    fallback_chain=[
        SummarizingCompaction(
            max_tokens=budget,            # 仅为满足构造语义，compact_now 不读触发器
            keep_messages=keep_messages,
            model=summary_model,          # None → 继承 compact_now 的 model
            model_settings=summary_settings,
            incremental=True,
            preserve_first_user_message=False,
            keep_user_messages=False,
            receipts=False,
            bridge_prefix=False,
            tool_return_max_chars=500,
        ),
        SlidingWindowCompaction(max_tokens=budget, keep_messages=keep_messages),
    ],
    fallback_on=(ModelAPIError, UnexpectedModelBehavior),
)
```

- `preserve_first_user_message=False`：保证压缩结果恒为「摘要 + 后缀」，落盘只存摘要前缀 +
  `kept_messages` 即可精确重建；首条用户消息仍在摘要里。
- `keep_user_messages=False` / `receipts=False` / `bridge_prefix=False`：不引入额外的保留消息，
  维持同一不变式。
- `compact_now` 不应用策略自身触发器；触发完全由 `maybe_compact` 决定。
- 摘要模型：默认 `model=None` → 本轮解析出的 model；`compaction.provider` 非空时用该实例的
  model + `model_settings`（启动时解析，配置错误在监听前失败）。

## 6. 摘要提取与截断

- 压缩结果形如 `[summary_message, *preserved]`（无系统提示，因为历史来自 JSONL）。
- `part_index = 最后一个含 CompactionPart 的消息下标`；
  `summary_messages = result[:part_index+1]`；`kept_messages = len(result)-part_index-1`。
- 截断：`estimate_tokens(summary_messages) > summary_max_tokens` 时，按 `_estimate_text` 的
  同口径把 `CompactionPart.content` 截到上限；用 `dataclasses.replace` 重建 part 与消息，
  保留 `metadata`（否则 harness 不再认它为摘要，增量摘要退化为全量摘要）。
- 摘要正文同时写入审计事件（限长后）与 summary 行。

## 7. 存储契约

summary 行（追加，原子重写文件，与 `append_turn` 同模式）：

```jsonc
{
  "kind": "summary",
  "version": 1,
  "run_id": "<触发压缩的 response_id>",
  "timestamp": "<ISO8601>",
  "messages": [ /* ModelMessagesTypeAdapter JSON，摘要前缀（通常 1 条） */ ],
  "covered_messages": 10,
  "kept_messages": 12,
  "covered_turns": 8,
  "provider": "main",
  "model": "deepseek-v4-flash",
  "usage": {"i": 0, "o": 0}
}
```

`load()`：

1. 逐行解析；收集全部 `kind=="turn"` 的 messages（现有逻辑）。
2. 记住**最后一条**合法 summary 行（`messages` 是 list，且 `covered_messages` 或
   `kept_messages` 是非负 int）。
3. 有 summary → `history = summary_messages + turn_messages[covered_messages:]`；否则返回
   全部 turn 消息。
4. `_flatten` 同款守卫：剥掉前导孤立的 `ToolReturnPart`。

> **实现修订（以代码为准）**：原设计用「末 `kept_messages` 条」重建尾部，但在摘要落盘后、
> 下一次压缩前若有新轮次追加，`turn_messages[-K:]` 会随窗口滑动而**静默丢掉**原保留的尾部
> 轮次（它们在磁盘上、却不在历史里；若新轮次未超预算则永远不会被重新摘要）。改为记录绝对
> 边界 `covered_messages`（被摘要替换掉的前导 turn 消息数，即 `len(压缩输入) - kept_messages`），
> `load()` 取 `turn_messages[covered_messages:]`，未被摘要覆盖的尾部原样保留、绝不静默丢失。
> `kept_messages` 仍随行存储，仅供可读性/审计，并在旧行（无 `covered_messages`）时回退为
> 「末 K 条」。`tests/test_compaction.py::test_storage_summary_boundary_keeps_tail_after_appended_turns`
> 覆盖该场景。

`covered_turns` = 上一条 summary 的 `covered_turns` + 本次被摘要掉的用户轮次数
（在压缩输入里统计含 `UserPromptPart` 的 `ModelRequest`，排除摘要消息本身）。仅用于审计/展示，
不参与重建。

`list()` / `recent_turns()` 不变：summary 行没有 `messages` 之外的轮次语义，且 `kind != "turn"`。
`remove_turn` 不变；被回滚的轮次只可能是最后一条 turn 行，永远在 summary 覆盖范围之后。

## 8. 审计

`AgentApplication._run` 直接调用 `record_step_event(response_id, ...)`：

| 事件 | payload |
|------|---------|
| `step.compaction_started` | `{t0, kept_turns, from_turns, provider, model}` |
| `step.compaction_finished` | `{t0, t1, duration_ms, summary_chars, summary, kept_messages, covered_turns, usage, ok: true}` |
| `step.compaction_failed` | `{t0, t1, duration_ms, code, message, fallback: "trim"}` |

- `from_turns` / `kept_turns` 是轮次口径（与 `max_history_turns` 一致）。
- 审计关闭时 `record_step_event` 本身是 no-op。
- 轨迹：`build_trajectory_response(request, spans, messages, events=None)` 新增可选 `events`；
  `server.py` 传 `store.get_events(request_id)`。由 `step.compaction_*` 生成一条
  `kind="compact"` 的 step：`id=f"{request_id}:compact:0"`，`t0`/`t1` 取事件，
  `status` 取 `ok|error|running`，`text` 为摘要正文，`code`/`message` 为失败原因。
  `KIND_PRIORITY["compact"] = 7`。
- 前端只加类型与标签：`StepKind` 加 `"compact"`、`AuditEventType` 加三个事件、
  `STEP_LABEL` 加 `"压缩"`；`LedgerRow` 的 `default: null` 已能编译，视觉渲染留给
  `12-06-audit-trajectory-ui`。

## 9. 游戏内提示

```python
@dataclass(frozen=True, slots=True)
class Notice:
    player_name: str
    conversation_id: str
    response_id: str
    text: str
```

- 加入 `AgentEvent` union；`TextDelivery.handle` 分发到 `_on_notice` → 灰色 tellraw
  （`§7`），不发布 DDUI 事件、不进入答案流。
- 开始压缩：`会话已自动开始压缩`；失败降级：`会话压缩失败，本轮已回退为普通裁剪`。
- 仅当 `compaction.notify_in_game` 且 `sink` 可用时发送；发送失败不回滚压缩。

## 10. 配置

```jsonc
"agent": {
  "max_history_turns": 20,          // 语义变为：压缩时保留原文的尾部轮数
  "compaction": {
    "enabled": true,
    "notify_in_game": true,
    "summary_max_tokens": 1200,
    "timeout_seconds": 30.0,
    "provider": null               // null = 本轮 provider 实例
  }
}
```

- `CompactionConfig` 严格 `extra="forbid"`；`summary_max_tokens >= 100`；
  `timeout_seconds > 0`；`provider` 非空时必须是已配置实例，`AgentApplication.__init__`
  用 `settings.providers.get()` 校验，失败在监听前退出。
- `cli.py info` 增加一行：开关、provider、`max_history_turns`、`summary_max_tokens`。
- `enabled=false` 时完全走旧路径（`bound_turns` + trim），但 `load` 仍应用已有 summary 行
  （否则已压缩会话会重新灌入全量历史）。

## 11. 失败、取消与回滚

| 情况 | 行为 |
|------|------|
| 未超预算 | 不调用模型，`history` 原样进入最终 trim |
| 摘要成功 | 写 summary 行、发 `compaction_finished`、按摘要历史运行 |
| 摘要在 `FallbackCompaction` 内失败 | 链上退化到 `SlidingWindowCompaction`；若仍无摘要 part，丢弃结果，走 `trim_history_with_model`，发 `compaction_failed` + 游戏内提示 |
| 超时 | `asyncio.timeout` → 同上失败路径 |
| 取消（`#stop` / 断线） | `CancelledError` 直接向上抛；不写 summary 行、不发失败提示（与现有取消语义一致） |
| 审计写入失败 | `record_step_event` 内部吞掉，不影响轮次 |
| 回滚 | 改 `enabled=false` 即恢复旧行为；summary 行是加法，旧代码读取时忽略未知 kind |

## 12. 测试计划

`tests/test_compaction.py`（全部 `FunctionModel`，零真实请求）：

1. 未超预算：零模型调用（计数器断言），`trim_history` 结果与旧路径一致。
2. 超预算：结果含 1 条 `CompactionPart`，`kept_messages` 等于尾部消息数，工具调用/结果配对完整。
3. 尾部轮次：`max_history_turns=2` 时只保留最后 2 轮原文；更早轮次进入摘要。
4. 摘要截断：`summary_max_tokens` 很小时正文被截断且 part 元数据保留。
5. 摘要失败：FunctionModel 抛出 `ModelAPIError` → 降级 trim、`status="failed"`、无 summary 行。
6. 超时：FunctionModel 挂起 → 降级。
7. 取消：任务被取消 → 无 summary 行、无终态污染。
8. 存储往返：3 条 turn + 1 条 summary → `load` 返回摘要 + 末 K 条；原 turn 行逐字节不变；
   `list()` 轮次计数不变。
9. 审计：`step.compaction_*` payload 与轨迹 `compact` step。

需同步修改的现有测试（语义变更，非回归）：
- `tests/test_agent_minimal.py::test_jsonl_keeps_full_history`：`max_history_turns=1` 不再硬截断
  未超预算的历史；改为断言 `compaction.enabled=false` 时的旧行为，并新增启用时的断言。
- `tests/test_agent_minimal.py::test_runtime_context_trimming_keeps_recent_turns`：显式
  `compaction.enabled=false`，它测的是旧裁剪路径。

## 13. 风险

- **依赖耦合**：harness 与 pydantic-ai 严格同版本；升级 pydantic-ai 必须同步升 harness。
  缓解：requirements 注释写清配对规则；CI 只装锁定版本。
- **摘要质量**：依赖 harness 默认 prompt；不自定义 `summary_prompt`，降低维护面。
- **保留轮次口径**：harness 按消息条数保尾，我们按轮次换算 `keep_messages`；工具轮次会多出
  消息，实际保留可能多于 `max_history_turns`（harness 的 `find_safe_cutoff` 保证工具配对）。
  这是有意的安全侧偏差，文档写明。
- **未实机验证**：真实 MCBE 客户端的时长/打断行为需 smoke；任务完成时如实标注。
