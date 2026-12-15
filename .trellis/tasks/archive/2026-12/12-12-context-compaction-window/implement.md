# 实施步骤：上下文压缩改为纯 LLM 策略

统一验证前缀：`PY=.venv/bin/python`（本机 `python3` 无依赖）。
每步结束跑该步列出的测试；最后一步跑全量。

## 0. 基线（只读）

```bash
$PY -m pytest -q
git status --short
```

确认当前 `dev` 上除既有未提交改动外无新增漂移。产出：无修改。

## 1. 配置模型

`config/settings.py`：

- `CompactionConfig` 增加 `trigger_tokens`、`trigger_ratio`、`keep_ratio` 与
  `_exclusive_trigger` 的 `model_validator(mode="after")`。
- `AgentConfig` 删除 `max_history_turns`。

```bash
$PY -m pytest tests/test_agent_minimal.py -q -k "settings or config"
$PY -c "
from config.settings import CompactionConfig
print(CompactionConfig().keep_ratio)
try:
    CompactionConfig(trigger_tokens=1000, trigger_ratio=0.5)
except Exception as e:
    print('ok', e)
"
```

## 2. `services/agent/compaction.py`

- 新增 `CompactionPlan`。
- 新增 `resolve_threshold` / `resolve_keep_tokens`。
- 重写 `compaction_plan(history, *, config, context_window, output_reserve, instructions)`
  返回 `CompactionPlan | None`。
- `build_strategy(*, threshold, keep_tokens, summary_model, summary_settings)` 只返回
  `SummarizingCompaction`；删除 `FallbackCompaction` / `SlidingWindowCompaction` 导入与
  `_FALLBACK_ON`。
- `maybe_compact` 改为接受 `plan: CompactionPlan`，删除 `max_history_turns` /
  `context_window` / `output_reserve` / `instructions` 参数。
- `_find_summary_index(result) is None` → `status="skipped"`。
- 删除 `plan_keep_messages`；更新 `__all__` 与模块 docstring。

```bash
$PY -c "import services.agent.compaction as m; print(m.__all__)"
```

## 3. `services/agent/context.py`

删除 `bound_turns`、`trim_history_with_model`、`_supports_count_tokens`、`_count_tokens`
及不再使用的导入（`ModelSettings`、`Model`、`ModelRequestParameters`）。模块 docstring
改为「仅用于压缩失败时的紧急兜底」。

```bash
$PY -c "from services.agent.context import trim_history, token_budget; print('ok')"
$PY -m ruff check services/agent/context.py services/agent/compaction.py
```

## 4. `services/agent/application.py`

- 导入改为 `from services.agent.compaction import compaction_plan, count_user_turns, maybe_compact`
  与 `from services.agent.context import trim_history`。
- `_maybe_compact_history` 返回 `tuple[list[ModelMessage], bool]`（history, emergency）。
- 运行链路删除 `else: bound_turns(...)` 与最终 `trim_history_with_model(...)`；在提醒组装
  之后按 `emergency` 执行紧急裁剪。
- 审计字段：`step.compaction_started` 加 `threshold` / `keep_tokens`；
  `step.compaction_finished` 加 `threshold`；`step.compaction_failed` 的
  `fallback` 改 `"emergency_trim"`；`skipped` 不记失败审计。
- 游戏内提示文案改「会话压缩失败，本轮已回退为紧急裁剪」。

```bash
$PY -c "import services.agent.application; print('ok')"
```

## 5. CLI 与示例配置 **[可并行，与 6]**

- `cli.py` 的 `info`：把 `保留尾部轮数={max_history_turns}` 换成阈值口径
  （`trigger_tokens` / `trigger_ratio` / `默认预算`）+ `keep_ratio`。
- `config.example.json`：删除 `"max_history_turns": 20`，`compaction` 块补
  `"trigger_tokens": null, "trigger_ratio": null, "keep_ratio": 0.5`。

```bash
$PY cli.py info
```

## 6. 测试 **[可并行，与 5]**

`tests/test_compaction.py`：

- `_params` 去掉 `max_history_turns`，加 `config=CompactionConfig(..., keep_ratio=0.5)`。
- 删除 `plan_keep_messages` 两个用例，替换为：
  - `resolve_threshold` 三种口径（默认预算 / `trigger_tokens` / `trigger_ratio`）与
    `min(配置值, budget)` 截断。
  - `resolve_keep_tokens` 回差与下限 1。
  - `compaction_plan` 在 `keep_tokens >= 总 token` 时返回 `None`。
- 更新 `maybe_compact` 用例的调用方式（传 `plan`）。
- 新增：策略原样返回时 `status == "skipped"`。

`tests/test_agent_minimal.py`：

- 删除 `bound_turns` / `trim_history_with_model` 的导入与 4 个用例。
- 更新压缩集成用例（`max_history_turns=1` 相关）为 `trigger_ratio` / `keep_ratio` 口径。
- 新增：压缩失败 → 本轮运行 + 紧急裁剪 + 审计 `fallback="emergency_trim"` + 无
  `summary` 行。
- 新增：`enabled=false` 时历史原样送入模型。
- 新增：压缩成功后连续两轮不再触发（回差）。

```bash
$PY -m pytest tests/test_compaction.py tests/test_agent_minimal.py -q
```

## 7. 文档

- `CLAUDE.md`：第 127-128 行的压缩描述、第 280 行的 `max_history_turns` 条目、第 290 行
  的 `enabled=false` 描述。
- `README.md`：第 58 行、第 351-352 行的配置表。
- `docs/dev/development.md`：第 193-210 行配置样例与说明、第 245 行提醒预算口径。
- `CHANGELOG.md`：新增条目（删除 `max_history_turns` 属破坏性配置变更）。
- `.trellis/spec/backend/runtime-architecture.md:73`、
  `.trellis/spec/backend/session-and-identity.md:76`。

## 8. 全量验证

```bash
$PY -m pytest -q
$PY cli.py info
grep -rn "max_history_turns\|bound_turns\|trim_history_with_model" \
  --include='*.py' --include='*.md' --include='*.json' . \
  | grep -v '^./.venv' | grep -v '^./.trellis/tasks/archive'
```

期望：pytest 全绿；`info` 显示新口径；grep 只剩本任务文档自身的引用。

## 回滚点

- 步骤 1-2 之后：还原 `config/settings.py` 与 `services/agent/compaction.py` 即可。
- 步骤 3-4 之后：再还原 `services/agent/context.py` 与 `services/agent/application.py`。
- 无落盘格式变化（`summary` 行结构未动），回滚不需要数据迁移。
