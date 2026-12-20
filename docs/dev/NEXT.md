# 下一步计划

本文件只记录 `dev` 线上尚未处理的事项；已完成的内容进 `CHANGELOG.md`，不要在这里
复述实现细节。新条目按添加时间倒序排列，注明来源与验证状态。

## 待做

（无。）

## 待修

（无。）

## 待验证

- **`<system-reminder>` 注入通道**：离线测试使用 `FunctionModel`；`<system-reminder>` 在四个
  真实 provider 协议上的渲染与接受度、真实 MCBE 客户端下的端到端注入与多轮压缩组合
  **未实机验证**。任务记录见 `.trellis/tasks/12-06-system-remind-channel/`。
- **上一轮错误反馈**：真实客户端下 `#stop` 取消后下一轮的错误提醒、以及断线重连后提醒
  丢失（运行时重置）的表现**未实机验证**；离线测试使用 `FunctionModel`。任务记录见
  `.trellis/tasks/12-06-agent-error-feedback/`。
- **上下文压缩实机验证**：摘要式 compaction 已实现，方案与验收见
  `.trellis/tasks/12-06-context-auto-compaction/`；真实 MCBE 客户端下的压缩时长、
  `#stop` 打断与断线取消行为**未实机验证**，离线测试使用 `FunctionModel`。
- **双玩家实机冒烟**：两名玩家在同一连接上各自的认证、`AI` / `@ai` 聊天、会话列表与
  切换互不影响。单人已确认可用，双玩家未实机验证。
- **审计轨迹在真实长轮次下的表现**：大量 tool / think 步骤、超长 payload 截断、SSE
  增量合并与运行中步骤右端的时间推进。浏览器验证用的是本地历史数据，未在真实长跑
  场景下压测。

## 后续考虑

- 「与重构前基线比对」已完成，见 [`migration-from-pre-refactor.md`](migration-from-pre-refactor.md)
  （命令 / 会话 / 工具 / 认证 / 审计 / 配置六维差异与升级须知）。
- Python CI 目前只跑 3.11，本地开发环境是 3.14；是否加 3.12 / 3.14 matrix 待定。
- `docs/dev/agent-tools-migration.md`、`docs/dev/review/*` 仍引用已删除的 Harness
  模块，属于历史记录，清理与否待定。
- 发布时再从 `dev` 合入 `master` 并 bump 版本；`dev` 合并本身不 bump。
