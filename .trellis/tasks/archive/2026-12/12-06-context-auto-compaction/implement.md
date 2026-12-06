# 执行计划：上下文自动压缩（摘要式 compaction）

需求见 `prd.md`，契约见 `design.md`。按批次执行，每批结束跑对应验证。

## 批次 0：依赖与配置骨架

- [ ] `requirements.txt`：新增 `pydantic-ai-harness==0.77.0`，改写 "Core only" 注释为
      "仅使用 compaction 子模块，版本与 pydantic-ai 严格配对"。
- [ ] 安装依赖并确认导入：
      `python -c "from pydantic_ai_harness.compaction import compact_now, SummarizingCompaction, SlidingWindowCompaction, FallbackCompaction"`。
- [ ] `config/settings.py`：`CompactionConfig`（`enabled/notify_in_game/summary_max_tokens/
      timeout_seconds/provider`，`extra="forbid"`）嵌入 `AgentConfig`；默认值与 `prd.md` R6 一致。
- [ ] `config.example.json`：`agent.compaction` 块。
- [ ] `cli.py info`：打印压缩开关 / provider / `max_history_turns` / `summary_max_tokens`。
- [ ] 校验命令：`python cli.py info`；`pytest tests/test_cli_config_validation.py -q`。

验证：配置缺省可用；未知字段被拒绝并指出 `agent.compaction` 路径。

## 批次 1：存储（summary 行 + load 重建）

- [ ] `services/agent/history.py`：`append_summary(...)`（原子重写，仅追加行）；
      `_latest_summary(lines)`。
- [ ] `load()`：按 `design.md` §7 应用最后一条 summary 行；剥前导孤立 `ToolReturnPart`。
- [ ] 不改 `_FORMAT_VERSION`；未知 kind 继续忽略；`list()` / `recent_turns()` 不动。
- [ ] `tests/test_compaction.py` 的存储往返用例（turn 行逐字节不变、轮次计数不变）。

验证：`pytest tests/test_compaction.py -q -k storage`；`pytest tests/test_agent_minimal.py -q -k jsonl`。

## 批次 2：压缩核心模块

- [ ] 新增 `services/agent/compaction.py`：
      `CompactionOutcome`、`plan_keep_messages()`、`build_strategy()`、
      `extract_summary()`、`truncate_summary()`、`async maybe_compact(...)`。
- [ ] 复用 `services/agent/context.py` 的 `split_turns` / `estimate_tokens` / `token_budget` /
      `_flatten` 守卫（必要时把 `_flatten` 提升为公开 `flatten_turns`，只改可见性）。
- [ ] 覆盖 `design.md` §12 的 1–7 用例（含超时、取消、失败降级）。

验证：`pytest tests/test_compaction.py -q`。

## 批次 3：接入 `AgentApplication`

- [ ] `_run`：启用时跳过 `bound_turns`，先 `maybe_compact`，再统一
      `trim_history_with_model`；禁用时保持旧路径。
- [ ] `_run` 内发审计事件 `step.compaction_started/finished/failed`（复用 `record_step_event`）。
- [ ] `services/agent/events.py`：`Notice` + `AgentEvent` union。
- [ ] `services/gateway/delivery.py`：`_on_notice` 灰色 tellraw，不发布 DDUI、不进答案流。
- [ ] 启动校验：`compaction.provider` 不存在时在监听前失败。
- [ ] 更新 `tests/test_agent_minimal.py` 两个旧语义用例（显式 `compaction.enabled=false`），
      新增"启用时不再按轮数硬截断"用例。

验证：`pytest -q`；重点 `pytest tests/test_agent_minimal.py -q`。

## 批次 4：审计后端与类型

- [ ] `tools/audit/trajectory.py`：`KIND_PRIORITY["compact"]=7`；
      `build_trajectory_response(..., events=None)` 生成 `compact` step。
- [ ] `tools/audit/server.py`：传入 `store.get_events(request_id)`。
- [ ] `tools/audit/web/src/types.ts`：`StepKind` 加 `"compact"`，`AuditEventType` 加三个事件。
- [ ] `tools/audit/web/src/format.ts`：`STEP_LABEL.compact = "压缩"`。
- [ ] 不改 `LedgerRow` 的渲染（进行中的 `12-06-audit-trajectory-ui` 负责）。

验证：`pytest tests/test_audit_api.py tests/test_audit_integration.py -q`；
`cd tools/audit/web && pnpm typecheck`（若依赖已安装）。

## 批次 5：文档与收尾

- [ ] `CLAUDE.md`、`README.md`、`docs/dev/development.md`：把"不做自动摘要"改为压缩语义、
      新配置项、失败降级与审计事件。
- [ ] `docs/audit-platform.md`：补 `step.compaction_*` 与 `compact` step。
- [ ] 全量验证：`pytest -q`；`python cli.py info`；前端 `pnpm typecheck`（可用时）。
- [ ] 未实机验证项在任务总结中标注「未实机验证」。

## 评审门

1. 批次 1 后：`load()` 对旧文件、无 summary 文件、损坏 summary 行的行为正确。
2. 批次 4 后：`compact` step 在 trajectory API 中出现，且 `tests/test_audit_api.py` 现有断言不破。
3. 提交前：`git diff` 中不出现 `tools/audit/web/src/components/ledger/*` 的改动（属进行中任务）。

## 风险文件与回滚点

| 文件 | 风险 | 回滚 |
|------|------|------|
| `services/agent/application.py` | 主流程顺序改动 | 恢复 `bound_turns` 分支 + 删除压缩调用 |
| `services/agent/history.py` | `load()` 语义变化 | 移除 summary 应用分支即可回到全量读取 |
| `requirements.txt` | 依赖锁步 | 删除 harness 行与 `services/agent/compaction.py` |
| `tools/audit/trajectory.py` / `types.ts` | 与进行中任务契约交叉 | 只保留加法；冲突时以 `12-06-audit-trajectory-ui` 为准 |

## 提交

- 分支：`feature/context-auto-compaction`（已写在 `task.json`）。
- 提交信息：`feat(agent): 上下文自动压缩（摘要 + 落盘 + 审计）`。
- 不自动 push / tag / 开 PR；合并前跑全量 `pytest` 与前端 typecheck。
