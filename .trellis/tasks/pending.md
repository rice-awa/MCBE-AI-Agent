# 跨任务待验证项

- **`<system-reminder>` 注入通道**：离线测试使用 `FunctionModel`；`<system-reminder>` 在四个
  真实 provider 协议上的渲染与接受度、真实 MCBE 客户端下的端到端注入与多轮压缩组合
  **未实机验证**。任务记录见 [12-06-system-remind-channel](archive/2026-12/12-06-system-remind-channel/prd.md)。
- **上一轮错误反馈**：真实客户端下 `#stop` 取消后下一轮的错误提醒、以及断线重连后提醒
  丢失（运行时重置）的表现**未实机验证**；离线测试使用 `FunctionModel`。任务记录见
  [12-06-agent-error-feedback](archive/2026-12/12-06-agent-error-feedback/prd.md)。
- **上下文压缩实机验证**：摘要式 compaction 已实现，方案与验收见
  [12-06-context-auto-compaction](archive/2026-12/12-06-context-auto-compaction/prd.md)；真实 MCBE 客户端下的压缩时长、
  `#stop` 打断与断线取消行为**未实机验证**，离线测试使用 `FunctionModel`。
- **双玩家实机冒烟**：两名玩家在同一连接上各自的认证、`AI` / `@ai` 聊天、会话列表与
  切换互不影响。单人已确认可用，双玩家未实机验证。
- **审计轨迹在真实长轮次下的表现**：大量 tool / think 步骤、超长 payload 截断、SSE
  增量合并与运行中步骤右端的时间推进。浏览器验证用的是本地历史数据，未在真实长跑
  场景下压测。

## 待决策

Python CI 目前只跑 3.11，是否加入 3.12 / 3.14 待定。
