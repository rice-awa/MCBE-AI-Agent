# T11 · 收敛 Gateway 与进度层的执行状态职责：设计边界

## 基线入口（b5df508）

- [services/gateway/dynamic_code.py:207,900](../../../../../services/gateway/dynamic_code.py#L207)
- [services/agent/script_feedback.py:282](../../../../../services/agent/script_feedback.py#L282)
- [services/agent/progress/guard.py:145](../../../../../services/agent/progress/guard.py#L145)
- [services/agent/tools/run_workspace.py:208](../../../../../services/agent/tools/run_workspace.py#L208)

## 处理原则与约束

1. 先按使用点列出现有公开入口和状态所有者。保持 Gateway 对外接口；将 RPC、超时与取消作为一组，发布关联及补查沿用现有账本，审计不改变终态。只抽离边界清晰的逻辑，不设文件行数目标。
2. 进度只记录真实意图与回执，沿用单次预检产物及执行关联；不额外编译、不阻断模型重试、不自动重放。避免在 Agent 导入 SDK DTO。

## 回退边界

按职责逐块回退组织改动，不撤销前序已验证的行为修复。

遵循[父任务的跨层约定](../../../12-19-script-workspace-repair/design.md)。若实际入口已变化，按函数职责重新定位，保留基线证据。
