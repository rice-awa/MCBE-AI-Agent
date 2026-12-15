# 上下文压缩：纯 LLM 策略 + 窗口/百分比阈值

## Goal

把上下文收敛从「LLM 摘要 + 确定性整轮裁剪」两层，改成**只有 LLM 压缩**一层：

- 删除确定性整轮裁剪作为常规路径（`bound_turns` / `trim_history_with_model` 退出运行链路）。
- 压缩阈值可配置：**绝对 token**（`trigger_tokens`）或**占模型窗口的百分比**
  （`trigger_ratio`），二者互斥。
- 压缩后保留的逐字尾部由 `keep_ratio` 定量（占阈值的比例），替换原 `max_history_turns`
  轮数口径。
- 仅当压缩失败 / 超时 / 无摘要时，保留**一次内存内紧急裁剪**兜底；不落盘、不改 JSONL，
  下一轮仍从全量历史重新尝试压缩。

## Background（已核实事实）

| 事实 | 证据 |
|------|------|
| 当前触发源唯一：`compaction_plan()` 在 `estimate_tokens(history) > budget` 时返回保留条数 | `services/agent/compaction.py:262` |
| `budget = context_window - output_reserve - estimate(instructions)`，不含提醒文本 | `services/agent/context.py:107`（`token_budget`） |
| 压缩后尾部按**轮数**选取（`max_history_turns`），再按预算回削 | `services/agent/compaction.py:91`（`plan_keep_messages`） |
| 压缩策略是 `FallbackCompaction(SummarizingCompaction, SlidingWindowCompaction)`，摘要失败会退化为滑动窗口丢弃 | `services/agent/compaction.py:125`（`build_strategy`） |
| `compact_now()` 不施加自己的触发；`SummarizingCompaction.compact()` 内部也**不**检查 `max_tokens`/`max_fraction`，直接算切点 | `.venv/.../pydantic_ai_harness/compaction/_summarizing_compaction.py:863`、`_manual.py` |
| `SummarizingCompaction` 支持 `keep_tokens`（内容 token 下限），非空时走 `find_token_cutoff`，`keep_messages` 被忽略 | `.venv/.../_summarizing_compaction.py:869-872`、`:730` |
| `find_token_cutoff(target > 全文 token)` 返回 0，`compact()` 随即原样返回、不产出摘要 | `.venv/.../compaction/_shared.py:1026-1035`、`_summarizing_compaction.py:874` |
| 压缩在运行链路上先于提醒组装，因此压缩阈值口径不含 `reserve_text` | `services/agent/application.py:420`、`:441-488` |
| 最终 `trim_history_with_model` 始终执行，是「第二层」 | `services/agent/application.py:480` |
| 压缩失败时降级为原历史 + 最终裁剪，并提示「本轮已回退为普通裁剪」 | `services/agent/application.py:874-902` |
| `max_history_turns` 在配置、CLI、示例配置中各有引用 | `config/settings.py:729`、`cli.py:565`、`config.example.json:54` |

## Requirements

### R1 配置面（`agent.compaction`）

新增三个字段，删除一个顶层字段：

- `trigger_tokens: int | None`，默认 `null`，`ge=1`。
- `trigger_ratio: float | None`，默认 `null`，`gt=0`、`le=1`。
- `keep_ratio: float`，默认 `0.5`，`gt=0`、`lt=1`。
- 删除 `agent.max_history_turns`。

`trigger_tokens` 与 `trigger_ratio` 同时非空 → 配置校验失败并说明互斥。两者都为
`null` 时沿用当前口径（`token_budget(...)`）。

### R2 阈值解析

- `threshold = min(配置值, budget)`，其中配置值 = `trigger_tokens`，或
  `floor(context_window × trigger_ratio)`（至少 1），或 `budget`。
- `budget ≤ 0` 时不触发压缩（极小窗口 / 输出预留过大），历史原样进入本轮。
- 与 `budget` 取 `min` 是硬约束：阈值只允许**提前**压缩，不允许把尾部装到真实窗口之外。

### R3 压缩后保留量

- `keep_tokens = floor(threshold × keep_ratio) - summary_max_tokens`，下限 1。
- 压缩后总量 ≈ `summary_max_tokens + keep_tokens ≈ threshold × keep_ratio`，严格小于
  阈值，保证下一轮不会立刻再次触发（回差至少 `threshold × (1 - keep_ratio)`）。

### R4 压缩策略

- `build_strategy` 只构造 `SummarizingCompaction`，使用 `keep_tokens` 口径；
  删除 `SlidingWindowCompaction` 兜底与 `FallbackCompaction` 包装。
- 保持现有开关：`incremental=True`、`preserve_first_user_message=False`、
  `keep_user_messages=False`、`receipts=False`、`bridge_prefix=False`、
  `tool_return_max_chars=500`。
- 摘要仍按 `summary_max_tokens` 截断（`truncate_summary`）。

### R5 失败与空摘要语义

- 摘要模型异常 / 超时 → `status="failed"`，`code` 分别为 `LLM_ERROR` / `TIMEOUT`。
- 策略原样返回、没有 `CompactionPart` → `status="skipped"`（不是失败）：没有可折叠的
  内容，不提示、不审计为失败。
- `failed` 时 `AgentApplication` 用 `trim_history` 做一次**内存内**紧急裁剪到硬预算
  （含 `reserve_text`），审计 `fallback="trim"`，游戏内提示「会话压缩失败，本轮已回退为
  紧急裁剪」；不写 `summary` 行，不改 JSONL。
- 取消（`CancelledError`）原样向上传播，不裁剪、不写盘。

### R6 删除项

- `services/agent/context.py`：删除 `bound_turns`、`trim_history_with_model`、
  `_supports_count_tokens`、`_count_tokens`。保留 `trim_history` 供紧急兜底。
- `services/agent/compaction.py`：删除 `plan_keep_messages` 与 `max_history_turns` 参数。
- `services/agent/application.py`：删除 `else: bound_turns(...)` 分支与最终
  `trim_history_with_model` 调用。
- `config/settings.py`：删除 `AgentConfig.max_history_turns`。

### R7 可观测性

- `cli.py info` 打印阈值口径（`trigger_tokens` / `trigger_ratio` / 默认预算）、
  `keep_ratio` 与 `summary_max_tokens`，不再打印 `max_history_turns`。
- 审计 `step.compaction_started` 增加 `threshold` / `keep_tokens` 字段；
  `step.compaction_finished` 增加 `kept_messages`（已有）与 `threshold`；
  `step.compaction_failed` 的 `fallback` 值由 `"trim"` 改为 `"emergency_trim"`。

## Non-Goals

- 不引入 `TieredCompaction` / `RelevanceCompaction` / prune 类工具输出清理。
- 不做压缩后自动重试；失败即走紧急裁剪。
- 不保留旧配置兼容层：`config.json` 里残留 `max_history_turns` 会在启动校验阶段
  直接报错（`extra="forbid"`）。

## Acceptance Criteria

- [ ] AC1 `trigger_tokens` 与 `trigger_ratio` 同时配置时 `Settings` 构造失败，错误信息点名两个字段。
- [ ] AC2 `trigger_ratio=0.5`、`context_window=100000` 时阈值取 50000；若 `budget < 50000` 则取 `budget`。
- [ ] AC3 未超阈值时零 LLM 调用（用 `FunctionModel` 计数断言）。
- [ ] AC4 超阈值时送入模型的历史 = 摘要 + 尾部原文，尾部内容 token 不低于 `keep_tokens`，且总量小于阈值。
- [ ] AC5 压缩成功后连续两轮不会再次触发（回差生效）。
- [ ] AC6 摘要模型抛错时本轮仍运行，历史被裁到硬预算内，审计 `fallback="emergency_trim"`，JSONL 无新增 `summary` 行。
- [ ] AC7 `enabled=false` 时历史原样送入模型，不做任何裁剪。
- [ ] AC8 仓库内不再有 `max_history_turns` / `bound_turns` / `trim_history_with_model` 的活引用（文档与归档任务除外）。
- [ ] AC9 `pytest` 全绿。
