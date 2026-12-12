# 2026-12-13 暂停点：长程 Agent

分支 `feature/long-running-agent`，本地代码提交 `b26df31`，基于 `origin/dev` 的 `ff5e8aa`。Trellis 任务
[`12-13-long-running-agent`](.trellis/tasks/12-13-long-running-agent/implement.md) 保持
`in_progress`。用户要求现在暂停、保存已完成代码；不推送、不合并、不关机。
恢复后正常跑代码测试，**不要启动模拟器，也不要做模拟器冒烟**。

## 已实现

- R1：默认整轮 3600 秒、模型 300 次、工具 1000 次，分离请求与空闲超时，增加预算提醒、轮内压缩和写锁续期。显式旧值保留，`python cli.py info` 可查实际预算。
- R2：`todo`、SQLite 检查点、写前意图与回执、steer、世界标识和重连恢复。入口在 `services/agent/application.py`、`services/agent/progress/`。
- R3：工作区准备入口和隔离 esbuild，真实多文件编译、预检、双端准入；`run_workspace(check_only=True)` 不下发。
- R4/R5：Addon 周期、延迟、分批调度，区分临时任务与正式部署，支持独立导出；工具和审计区分注册、业务失败、部分生效和未知。传输开销是往返减去排队和执行的估算。

## 验证和待办

1. 首轮 Python 全量 **730 通过，24 失败**，日志在 `/tmp/long-running-pytest.log`（临时文件）。已修正无世界身份提醒、工作区 mock、锁清理和提示词等问题，相关定向测试已过。最后一次 `tests/test_long_run_replay.py tests/test_workspace_lock.py tests/test_agent_prompts.py` 共 26 项通过，覆盖两种中断、重启、核实调度和防止重复注册。**修复后未重跑全量**。
2. Trellis check 被暂停。审查发现 todo 结果可经成功历史泄露、权限变化时请求可抢占旧任务。已写入 `agent_core._history_messages`、`progress/store.py` 和 `tests/test_progress_history.py`，尚未收到最终验证结论。恢复后优先核对这两项，再跑 `.venv/bin/python -m pytest -q`、改动模块 Ruff 和 mypy（`--explicit-package-bases --follow-imports=silent`）。工作区最后一次 mypy 因资源压力中断。
3. Addon 的 `pnpm protocol:check`、`pnpm test`（210 项）、`pnpm build` 已通过。真实 esbuild 0.27.7 多文件产物通过 Host/Addon 准入；工作区 45 项、导出 64 项、Skill 26 项定向通过。未实机验证乒乓球或 64 KiB，保留 **16 KiB** 和同步执行 3000 ms 上限。
4. 补全第 24 号会话脱敏回放对比（耗时、调用次数、玩家提示、检查点及重复写入），补 README 升级说明和 Trellis spec。逐条核对 PRD、实施清单，只有有证据的才勾选。不要将离线结果当成实机通过，不归档。

新会话若查不到当前任务，运行 `python3 .trellis/scripts/task.py start 12-13-long-running-agent`，继续已有任务。
