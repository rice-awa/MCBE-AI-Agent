# 设计：上下文压缩改为纯 LLM 策略

## 1. 决策记录

| ID | 决策 | 理由 |
|----|------|------|
| D1 | 阈值与保留量都做成**显式字段**，不做「百分比 or 绝对值」的隐式推断 | 两种口径在主流实现里并存（Claude Code 用百分比、Codex 用绝对 token），配置必须能表达两者 |
| D2 | 阈值取 `min(配置值, budget)` | 配置值可以「提前压缩」，但绝不允许越过真实窗口；否则尾部会溢出模型上下文 |
| D3 | 尾部保留量改为 `keep_tokens`（harness 原生口径），不用 `keep_messages` | 轮数在长工具轮次下与 token 完全脱钩；harness 的 `find_token_cutoff` 已保证工具配对完整 |
| D4 | `keep_ratio` 强约束 `< 1` | `keep_ratio=1` 等价于「压缩到阈值」，下一轮立刻重新触发，每轮多一次摘要调用 |
| D5 | 删除 `SlidingWindowCompaction` 兜底 | 它就是「裁剪轮次」的另一种写法；保留它会静默丢历史，与本任务目标冲突 |
| D6 | 压缩失败保留一次性内存裁剪 | 摘要 provider 长时间不可用时，若完全不裁剪则该会话每轮都 `LLM_ERROR`、无法自愈；内存裁剪不落盘，下一轮仍从全量重试 |
| D7 | 策略返回未变更历史时记为 `skipped` 而非 `failed` | 「没有可折叠内容」不是错误，不该触发失败提示与失败审计 |

## 2. 数据流

```
_load_history(JSONL) ──> history
                          │
                          ├─ compaction.enabled == false ──> history 原样
                          │
                          └─ plan = compaction_plan(history, config, budget)
                                │
                                ├─ plan is None（未超阈值 / 无预算）──> history 原样
                                │
                                └─ outcome = maybe_compact(history, plan=plan, ...)
                                      ├─ summarized ──> 落 summary 行 ──> outcome.history
                                      ├─ skipped    ──> history 原样（不提示、不审计失败）
                                      └─ failed     ──> trim_history(硬预算)  ──> 本轮历史
                                                        （内存内，不落盘）
                          │
                          ▼
                   run_agent(history=…)
```

压缩阈值口径**不含** `reserve_text`（提醒文本在压缩之后才组装）；紧急裁剪的硬预算**含**
`reserve_text`，因为那时提醒已经就绪。

## 3. 配置模型（`config/settings.py`）

```python
class CompactionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    notify_in_game: bool = True
    summary_max_tokens: int = Field(default=1200, ge=100)
    timeout_seconds: float = Field(default=30.0, gt=0)
    provider: str | None = None

    # 触发阈值：二选一，都为 null 时用 token_budget(...) 的真实预算。
    trigger_tokens: int | None = Field(default=None, ge=1)
    trigger_ratio: float | None = Field(default=None, gt=0, le=1)

    # 压缩后保留的逐字尾部占阈值的比例，必须 < 1 才留出回差。
    keep_ratio: float = Field(default=0.5, gt=0, lt=1)

    @model_validator(mode="after")
    def _exclusive_trigger(self) -> "CompactionConfig":
        if self.trigger_tokens is not None and self.trigger_ratio is not None:
            raise ValueError(
                "trigger_tokens 与 trigger_ratio 互斥，只能配置一个"
            )
        return self
```

`AgentConfig` 删除 `max_history_turns: int = Field(default=20, ge=1)`。

**迁移代价**：`extra="forbid"` 下，旧 `config.json` 里的 `max_history_turns` 会让
`Settings()` 构造失败并点名该字段。这是刻意的——本仓库不提供配置兼容层。

## 4. `services/agent/compaction.py`

### 4.1 新类型

```python
@dataclass(frozen=True, slots=True)
class CompactionPlan:
    """一次压缩的预算分解。threshold 已与真实预算取 min。"""
    threshold: int
    keep_tokens: int
```

### 4.2 阈值与保留量

```python
def resolve_threshold(
    *, config: CompactionConfig, context_window: int,
    output_reserve: int, instructions: str,
) -> int | None:
    budget = token_budget(
        context_window=context_window,
        output_reserve=output_reserve,
        instructions=instructions,
    )
    if budget <= 0:
        return None
    if config.trigger_tokens is not None:
        requested = config.trigger_tokens
    elif config.trigger_ratio is not None:
        requested = max(1, math.floor(context_window * config.trigger_ratio))
    else:
        return budget
    return min(requested, budget)


def resolve_keep_tokens(*, threshold: int, config: CompactionConfig) -> int:
    target = math.floor(threshold * config.keep_ratio)
    return max(1, target - config.summary_max_tokens)
```

### 4.3 触发源（唯一）

```python
def compaction_plan(
    history: Sequence[ModelMessage],
    *,
    config: CompactionConfig,
    context_window: int,
    output_reserve: int,
    instructions: str,
) -> CompactionPlan | None:
    if not config.enabled or not history:
        return None
    threshold = resolve_threshold(...)
    if threshold is None:
        return None
    tokens = estimate_tokens(history)
    if tokens <= threshold:
        return None
    keep_tokens = resolve_keep_tokens(threshold=threshold, config=config)
    if keep_tokens >= tokens:
        return None          # 尾部目标已覆盖全部历史，压缩只会原样返回
    return CompactionPlan(threshold=threshold, keep_tokens=keep_tokens)
```

### 4.4 策略构造

```python
def build_strategy(
    *, threshold: int, keep_tokens: int,
    summary_model: Model | None,
    summary_settings: ModelSettings | None,
) -> SummarizingCompaction[Any]:
    return SummarizingCompaction(
        max_tokens=threshold,
        keep_tokens=keep_tokens,
        model=summary_model,
        model_settings=summary_settings,
        incremental=True,
        preserve_first_user_message=False,
        keep_user_messages=False,
        receipts=False,
        bridge_prefix=False,
        tool_return_max_chars=500,
    )
```

`max_tokens` 在这里只是策略自述的触发口径（`require_trigger` 校验与
`before_model_request` 用），`compact_now` 不读它——触发完全由 `compaction_plan` 决定。

### 4.5 `maybe_compact`

签名改为接受已算好的 plan，不再重复计算：

```python
async def maybe_compact(
    history: Sequence[ModelMessage],
    *,
    plan: CompactionPlan,
    model: Model,
    model_settings: ModelSettings | None,
    config: CompactionConfig,
    conversation_id: str,
    summary_model: Model | None = None,
    summary_settings: ModelSettings | None = None,
    previous_covered_turns: int = 0,
) -> CompactionOutcome:
```

`_find_summary_index(result) is None` → `status="skipped"`（D7），`history` 原样返回，
不带 `code` / `message`。异常与超时路径不变。

`plan_keep_messages` 删除；`CompactionOutcome` 字段不变。

## 5. `services/agent/context.py`

删除：`bound_turns`、`trim_history_with_model`、`_supports_count_tokens`、`_count_tokens`。

保留：`estimate_text_tokens`、`estimate_tokens`、`token_budget`、`split_turns`、
`trim_history`（仅供紧急兜底）。模块 docstring 改为「确定性整轮裁剪，仅用于压缩失败时的
紧急兜底」。

## 6. `services/agent/application.py`

### 6.1 运行链路

```python
compaction = self._settings.agent.compaction
if compaction.enabled:
    history = await self._maybe_compact_history(...)
# 关闭时不裁剪：历史原样送入模型
```

删除 `else: bound_turns(...)` 分支、`bound_turns` / `trim_history_with_model` 导入、
以及第 480 行起的最终 `trimmed = await trim_history_with_model(...)`。`run_agent` 直接
使用 `history`。

### 6.2 `_maybe_compact_history`

- 用 `compaction_plan(history, config=compaction, ...)` 一次算出 plan；
  `plan is None` → 直接返回 history。
- `step.compaction_started` 增加 `threshold` / `keep_tokens`。
- `maybe_compact(..., plan=plan, ...)`。
- `summarized` → `append_summary(...)` 不变；`step.compaction_finished` 增加 `threshold`。
- `skipped` → 返回 history，不发提示、不记失败审计。
- `failed` → `record_step_event("step.compaction_failed", {..., "fallback": "emergency_trim"})`
  + 游戏内提示「会话压缩失败，本轮已回退为紧急裁剪」+ 返回
  `trim_history(history, context_window=config.context_window,
  output_reserve=agent_cfg.context_output_reserve_tokens,
  instructions=self._instructions, reserve_text=reminder_text)`。

注意：提醒文本此时尚未组装（`_maybe_compact_history` 在提醒组装之前调用）。为让紧急裁剪
包含 `reserve_text`，把失败时的裁剪推迟到提醒组装之后执行：`_maybe_compact_history`
返回 `(history, needs_emergency_trim)`，或在 `failed` 时返回 `history` 并设置
`self._pending_emergency_trim`。**选定方案**：让 `_maybe_compact_history` 返回
`tuple[list[ModelMessage], bool]`，运行链路在提醒组装完之后执行：

```python
history, emergency = await self._maybe_compact_history(...)
# …提醒组装…
if emergency:
    history = trim_history(
        history,
        context_window=config.context_window,
        output_reserve=agent_cfg.context_output_reserve_tokens,
        instructions=self._instructions,
        reserve_text=reminder_text or "",
    )
```

这样失败路径仍能把 `reserve_text` 计入预算，且不引入实例状态。

## 7. 删除清单（活引用）

| 位置 | 处理 |
|------|------|
| `config/settings.py:729` | 删除 `max_history_turns` |
| `cli.py:565` | 改为打印阈值口径 + `keep_ratio` |
| `config.example.json:54` | 删除该行；`compaction` 块补三个新字段 |
| `services/agent/application.py:38,437,480,786,838,901` | 见 §6 |
| `services/agent/compaction.py:91-122,262-300,335` | 见 §4 |
| `services/agent/context.py:193-206,219-286` | 见 §5 |
| `tests/test_compaction.py` | 重写 plan 相关用例 |
| `tests/test_agent_minimal.py` | 删除 trim/bound 用例，更新压缩集成用例 |
| `CLAUDE.md` / `README.md` / `docs/dev/development.md` / `CHANGELOG.md` | 文案同步 |
| `.trellis/spec/backend/runtime-architecture.md` / `session-and-identity.md` | 文案同步 |

`.trellis/tasks/archive/**` 里的历史任务文档**不改**（归档记录）。

## 8. 风险与回滚

| 风险 | 缓解 |
|------|------|
| 摘要 provider 持续故障 → 每轮走紧急裁剪 | 仅内存、不落盘；下一轮仍全量重试；日志与审计可见 `emergency_trim` |
| `keep_ratio` 配置过大导致频繁压缩 | `lt=1` 强约束 + `cli.py info` 展示生效值 |
| 旧 `config.json` 带 `max_history_turns` 启动失败 | 错误信息点名字段；CHANGELOG 与 README 给出迁移说明 |
| 回滚 | 单点回滚：还原 `config/settings.py` 字段 + `build_strategy` + 运行链路即可，无落盘格式变化 |
