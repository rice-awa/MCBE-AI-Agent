# 实施与验证

批准后从最新 origin/dev 创建 feature/long-running-agent。先核对动态 JS 任务与审计修复的当前代码，复用已落地的状态语义、部署标识和租约逻辑。按下列顺序推进，验证后再勾选对应验收项。

## 1. 恢复真实工作区路径（R3、R5）

- [x] 准备隔离的 esbuild 安装与缓存、启动诊断和入口目录。验证自定义路径、断网、禁用工作区及已有项目。
  证据：`tests/test_workspace_execution.py::test_compiler_offline_and_explicit_path`（空 PATH 给出 npm 原因、显式路径缺失被拒、源文件不动、`run_workspace` 返回 `ESBUILD_MISSING` 且世界执行零调用）；`tests/test_workspace_config.py` 覆盖禁用不建目录；`tests/test_export_compiler.py` 的真实 esbuild 用例未跳过。
- [x] 用真实编译器覆盖多文件、命名导入和别名；产物走 Host 与 Addon guards。检查失败不下发，成功和未知结果不误报。分别记录传输、排队和执行时间，验证 64 KiB 前不放宽上限。
  证据：`tests/test_workspace_execution.py::test_real_snapshot_through_both_guards`、`::test_rejected_snapshot_never_sent`、`tests/test_export_compiler.py`；`tests/test_long_run_replay.py::test_execution_evidence` 断言 `queue_ms` / `execution_ms` / `transport_estimate_ms`。64 KiB 未放宽，仍为 16 KiB。

## 2. 保存和恢复进度（R2、R5）

- [x] 注册单一 todo 工具，接入独立持久存储和提醒通道。验证并发修订、权限变化、两玩家、跨对话、跨世界和审计关闭场景。
  证据：`tests/test_progress.py`（跨世界 `world="two"`、跨对话 `conversation="other"`、另一玩家 `player="Bob"`、`is_admin=False` 被 blocked、`gather` 并发修订与迟到 `record`）；`ProgressStore` 不依赖审计开关。
- [x] 在写操作前后注入故障，重启后通过自然语言续做。验证延迟回执、丢失回执、取消和 steer；未知写入先核实，历史仍只记录成功轮次。检查游戏及 CLI 命令清单无新增。
  证据：`tests/test_long_run_replay.py::test_reconnect_after_court`（回执丢失 / 已确认两种，断线 + 同进程重建后续做，`len(calls) == 2` 无重复施工）；`tests/test_progress.py::test_received_without_todo_and_checkpoint_failure`；`tests/test_steering.py`；命令树与 CLI 子命令无新增。

## 3. 放宽长程预算（R1）

- [x] 对齐配置模型、示例、初始化、实际调用与升级说明。用离线模型和可控时钟验证持续进展超过 180 秒、显式短超时、请求和工具上限、重复失败提示与停止。
  证据：`tests/test_cli_config_validation.py` 断言 `info` 打印 `整轮=3600s / 空闲=300s / 请求=300 / 工具=1000`；`tests/test_agent_minimal.py::test_inherited_timeout_and_small_window` 断言显式旧值与 provider 覆盖；`tests/test_agent_budget.py` 的上限耗尽两条与 `test_continuous_progress_survives_idle_timeout`；`test_repeated_failure_and_budget_warning_are_request_only`；`tests/test_stop_command.py`。180 秒墙钟未实跑，见回放文档「尚无证据」。
- [x] 接入轮内压缩、预算提醒和租约续期。压缩失败或超限后仍能保存进度、释放写锁，旧请求不能释放新租约。
  证据：`tests/test_agent_budget.py::test_before_model_request_compacts_over_threshold_only`、`::test_before_model_request_does_not_compact_when_disabled`、`::test_maintain_lease_renews_in_background_and_stops_after_exit`；`tests/test_compaction.py::test_summary_failure_is_failed_without_fallback`、`::test_mid_turn_compaction_protects_unresolved_and_latest_pair`；`tests/test_workspace_lock.py::test_expired_same_name_lease_cannot_release_new_generation`。

## 4. 复用 SAPI 调度（R4）

- [x] 扩展 TimerOwner、运行目标、导出适配及两个 Skill。用模拟 tick 验证周期、一次延迟、分批作业、错误清理、同键替换、取消和重载；检查长期任务与临时回调分离。
  证据：`MCBE-AI-Agent-addon` 的 vitest 210 项通过（周期、一次延迟、分批、错误清理、同键替换、取消与重载），本批次未改 Addon 代码。

## 5. 集成验收

- [x] 在仓库根目录执行 `pytest`，对改动模块执行已配置的 Ruff 和 mypy 检查。Addon 目录分别执行 `pnpm protocol:check`、`pnpm test`、`pnpm build`。默认测试不访问真实模型或外网。
  证据：`pytest -q` → 772 passed；`ruff check services tests` → 干净；`mypy --explicit-package-bases --follow-imports=silent` 仅剩 `origin/dev` 既有 7 条。Addon：`protocol:check` + `test`（210）+ `build` 通过。默认测试不访问真实模型或外网。
- [x] 回放第 24 号会话的脱敏场景，比较耗时、模型请求与工具次数、玩家可见消息、检查点和重复写入次数。
  证据：[research/session-24-replay.md](research/session-24-replay.md)。
- [ ] 独立测试世界实机执行 PRD 末项，记录客户端、Addon、SAPI 版本和世界结果。尚未实测，不能用模拟 tick 代替。

回退：恢复原预算和编译器路径，停止本批次登记的调度任务；保留工程和版本化检查点，不回放未确认的世界写入。
