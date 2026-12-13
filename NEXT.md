# 2026-12-13 收尾：长程 Agent

分支 `feature/long-running-agent`，Trellis 任务
[`12-13-long-running-agent`](.trellis/tasks/12-13-long-running-agent/implement.md) 保持
`in_progress`（未归档、未合并、未推送）。恢复入口与证据都在任务目录里。

## 本轮完成

- 全量离线测试 `772 passed`（`pytest -q`），Ruff 干净，mypy 仅剩 `origin/dev` 既有 7 条。
- Addon `pnpm protocol:check` + `pnpm test`（210）+ `pnpm build` 通过。
- 补齐 R1 行为证据：请求/工具上限耗尽（归因与文案可区分、失败轮不写历史）、轮内压缩
  （超阈值才压、关闭不压）、写锁后台续租（退出后无残留、旧 token 不能续租新租约）、
  持续进展不撞空闲超时 —— 见 `tests/test_agent_budget.py`。
- 修掉两处审查疑点并加了变异验证过的回归用例：`todo` 入参与返回在成功历史中被抹除
  （`agent_core._scrub_todo_part`），权限标记变化时旧任务不可读、不可覆盖、不能借道写
  检查点（`progress/store.py`）。
- 文档：README 中英升级说明、`docs/configuration.md` 默认值校正、CHANGELOG、CLAUDE.md、
  backend spec 三篇，以及第 24 号会话脱敏回放对比
  [research/session-24-replay.md](.trellis/tasks/12-13-long-running-agent/research/session-24-replay.md)。
- 验收：`prd.md` 与 `implement.md` 已按证据逐条勾选；未勾选的只有 64 KiB 边界与三项实机
  验收。

## 仍未验证（不要当成已通过）

1. **实机**：独立测试世界跑完整一局乒乓球（建场、中断、续做、球拍输入、计分、重开），
   以及 64 KiB 代码体积边界。前者只能实机，后者需要双端传输、分片与实机证据才可放宽，
   当前仍保留 **16 KiB** 与同步执行 3000 ms 上限。
2. **墙钟时长**：没有任何测试真实跨过 180 秒 / 3600 秒；「不再在 180 秒处截断」由默认
   3600 秒加逐事件顺延共同证明，不是实测。
3. **真实 provider**：300 / 1000 次上限、真实增量节奏下的空闲计时、真实长轮压缩规模，
   都只用 `FunctionModel` 离线验证。

## 下一步

实机冒烟按既定要求派子代理执行，主代理只看文字结论。验收通过后再考虑合并到 `dev`。
