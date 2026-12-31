# T11 · 收敛 Gateway 与进度层的执行状态职责

[父任务](../../../12-19-script-workspace-repair/prd.md) · [审查依据：§4 架构调整、原文第六节](../../../../../.trellis/archive/reviews/dynamic-js-workspace-review-20261219.md) · 前置：[工作区写锁、构建与导出](../12-19-workspace-export/prd.md)、[脚本执行、停用与回执](../12-19-script-lifecycle/prd.md)、[个人订阅、查询与工具提示](../12-19-script-subscriptions/prd.md)

## 目标与证据

同一执行的准入、传输、发布跟踪、清理和进度记录分散在多个模块；拆分时易破坏旧回执和当前请求的关联。

## 验收条件（Acceptance Criteria）

- [x] 成功、预检拒绝、远端拒绝、部分副作用、UNKNOWN、取消分别对照工具结果、审计、清理和进度；有无进度均可执行。
- [x] 旧工具名、配置、调用条件、默认生命周期、中文调度 ID 与 MCBEWS/2 保持兼容；不新增常驻任务或状态副本。
- [x] 说明实际消除了哪些重复状态，跨轮故障、迟到取消、隐私与重连回放用例仍通过。

本项以可重复的离线证据验收；涉及客户端行为的最终确认由 [T12](../../../12-19-script-world-acceptance/prd.md) 负责。
