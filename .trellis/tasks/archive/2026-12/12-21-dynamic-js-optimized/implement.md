# 落地批次（子代理执行）

依据：/root/reports/dynamic-js-agent-optimization-20261221-optimized.md（每条的问题、改动面、验收都在里面，开始前先读它）。
基线：dev 86bde9e。从 dev 切主题分支 fix/dynamic-js-optimized，全程在该分支工作。

## 通用要求

- 先读 AGENTS.md、.trellis/workflow.md、本任务 prd.md，再按批次改。
- 每批先补能复现的反例测试（改前应失败），再做最小改动，复跑同一断言。
- 不加防御性设计：不新增配置项、不建新模块/新抽象、不加新监控；能复用现有字段就复用。
- 测试：限定范围的 pytest；涉及 Addon 的跑 `cd MCBE-AI-Agent-addon && pnpm test`。禁止真实模型请求和真实游戏写入。
- 每完成一批，把 prd.md 与这里的对应 [ ] 改成 [x]；未实机验证的保持 [ ] 并注明原因。
- 子代理不提交；分支复审后由主会话按职责在本地提交，不推送、不归档。

## 批次（离线验收）

- [x] 第一批｜网关（J04、J01）：停止的记录不算新调度（网关按本次核对实例判断，不凭列表或数量猜）；host.command.request 接收端补查动态 JS 总开关与 allow_commands，现有成功用例改成显式开启两项。
- [x] 第二批｜指南（J14、J05）：系统提示词、动态 JS 与工作区 Skill、使用文档；删重复示例，说清订阅满了拒绝新键、事件回调不注入 UI 模块、入口默认 3 秒/网关等桥接回执 15 秒、同步阻塞不能保证强停、#stop 与断线不会自动停已登记的个人调度、主动停用须指定 target="schedule"、世界重载后这类调度不恢复。英文指南同步临时资源与世界写入语义；明确原生句柄归属、业务 key 和仅监听器的 `instances` 提示。核对三个事件预检结果 ID 与诊断。
- [x] 第三批｜补充消息（A06、A12）：在释放玩家锁和等待游戏清理前，残留补充直接按原实例排为可停止的独立请求。慢清理时切换实例与停止均通过公开入口回归。面板用已落盘的最终答复，流式预览照旧。
- [x] 第四批｜轮次交接（A05）：交接前关闭已完成的计划、释放本轮工作区写锁；等待游戏清理仍在玩家锁外。
- [x] 第五批｜脚本反馈（J06、J08）：区分结果截断和诊断截断，三个入口保留预检警告。模拟先退订再解绑失败和定向查询终态，核对模型收到原实例的 cleanup 与 attempts=8，旧实例不重新登记或唤醒诊断。
- [x] 第六批｜并发（A01、A03）：在文件锁内核对摘要来源，冲突时按当前权限重读，首问计入提醒后整轮裁剪请求副本，不改存档格式。MCP 每轮各用一份降级包装器，复用底层客户端。

## 复审修复验证（基线 `3b89b2e`）

- [x] 轮次、停止、交接、中途补充、压缩及脚本反馈：限定 pytest 189 项通过。脚本回放另有 3 项通过。
- [x] 指南、动态 JS 网关与工具、预检、工作区执行、脚本模型视图：限定 pytest 221 项通过。另核对英文指南的入口时限、临时资源、断线行为和世界写入说明。
- [x] Addon `pnpm protocol:check` 通过；`pnpm test` 22 个文件、318 项通过。
- [x] `git diff --check` 通过。
- [ ] 未实机验证：本任务禁止真实游戏写入，游戏端行为仅做离线回归。

预检子进程退出时仍有 `BaseSubprocessTransport` 的 `Event loop is closed` 警告。虚拟环境未安装 `ruff`、`mypy`，两项静态检查未运行。

## 复审反例

| 用例 | 改前 | 修复后 |
| --- | --- | --- |
| `test_residual_steer_during_slow_cleanup` | 切换后默认实例先收到第二问；停止返回成功，清理结束后仍发出补充请求。 | 补充先由原实例独立处理，第二问使用新实例；停止后模型请求总数维持一次。 |
| `test_cleanup_after_unsubscribe_reaches_original_model` | 退订回执后拒收清理通知；定向查询遇终态也漏掉错误。 | 两种顺序都仅在原对话读到旧实例的 `stage=cleanup`、`attempts=8`，不触发主动诊断。 |
| `test_compaction_conflict_first_request_budget` | 历史估算 2200 tokens，预算 1799；另一次计入提醒后为 1650 / 1559。 | 两例均仅裁掉最早一轮，预算内对照不裁。磁盘保留全部轮次，无过期摘要，工具配对完整。 |
| `test_registration_requires_current_runtime[listener]`、`test_skill_body_covers_constraints`、`test_dynamic_js_tool_descriptions_match_skill_contract` | 无 `instances` 提示，Skill 误称原生句柄不归所属实例管理。 | 仅监听器回执、Skill 和工具说明指向 `instances`，原生延后与按 key 管理的循环分别说明。 |

## 首轮离线回归记录（`3b89b2e`）

首轮相邻 pytest 分组通过 261、225、220 项，覆盖 18 个测试文件，去重 576 项。Addon `pnpm lint`、`pnpm build`（含 TypeScript 检查）通过。

测试使用 `.venv/bin/python -m pytest -q`，涉及预检子进程的组合回归加 `-o asyncio_default_test_loop_scope=module`。

| 批次 | 关键用例 | 观察结果 |
| --- | --- | --- |
| 网关 | `test_registration_requires_current_runtime`、`test_host_command_request_respects_switches` | 停止记录和历史条数不替换旧实例；任一开关关闭时世界调用为零。 |
| 指南 | `test_skill_event_examples` | 物品使用、破坏方块和脚本事件示例通过本地预检，修复 `TS2339`。 |
| 补充消息 | `test_residual_steer_is_requeued_after_completion`、`test_steered_panel_done_matches_history` | 成功或失败后仅续跑一次，沿用所选实例；一次完成帧与历史相同。 |
| 轮次交接 | `test_handoff_before_game_cleanup` | 首轮游戏清理暂停时，下一轮不持旧锁，只接手未完成计划或未决操作。 |
| 脚本反馈 | `eval-execute.test.ts` 长中文预览、`test_short_script_feedback_reaches_model`、`test_workspace_result_and_diagnostic_truncation_are_independent`、`test_feedback_real_request` | 4 KiB 内保留截断提示；三种入口保留警告；模型可见清理阶段及尝试次数。 |
| 并发 | `test_compaction_discards_stale_summary_and_reloads_tail`、`test_concurrent_mcp_runs_keep_independent_entry_state` | 第 5–8 条各保留一次；工具调用与返回配对；MCP 两次进入、两次退出。 |

## 分支复审（2026-12-23，基线 `86bde9e`）

- [x] 补充顺序、容量、切实例与停止后立即提问：`test_residual_steer_precedes_later_submit`、`test_queued_provider_order_after_steer_consumed`、`test_stop_then_immediate_same_provider_submit` 通过。
- [x] 退订回执晚于列表、解绑通知丢失及补查次数：`test_cleanup_after_unsubscribe_reaches_original_model` 的 `list_first`、`lost_notification` 用例和 `test_unsubscribe_backfill_is_bounded_without_faults` 通过。
- [x] pytest 相邻回归 601 项通过；复审修复后针对受影响路径再跑 404 项通过，两组有重叠。Addon `pnpm protocol:check` 通过，`pnpm test` 318 项通过。Ruff 与 `git diff --check` 通过。
- [ ] mypy 未全绿：22 个改动文件中，生产代码通过，6 个测试文件仍有 332 条既有类型错误（基线共 343 条）。
- [ ] 未实机验证：仅使用离线模型与模拟回执，游戏端调度、命令及面板显示待验证。
