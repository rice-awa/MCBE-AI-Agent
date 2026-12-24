# T12 · 双玩家、离线重载与独立双包交付验收

[父任务](../12-19-script-workspace-repair/prd.md) · [审查依据：§5 与 12-17、12-18 遗留实机项](../../../docs/dev/review/dynamic-js-workspace-review-20261219.md) · 前置：[工作区写锁、构建与导出](../archive/2026-12/12-19-workspace-export/prd.md)、[脚本执行、停用与回执](../archive/2026-12/12-19-script-lifecycle/prd.md)、[个人订阅、查询与工具提示](../archive/2026-12/12-19-script-subscriptions/prd.md)、[Gateway 与进度层职责重构](../archive/2026-12/12-19-script-boundaries/prd.md)

## 目标与证据

551 项是审查基线的离线通过数；旧任务缺独立授权世界、双玩家和客户端可见证据。

## 验收条件（Acceptance Criteria）

- [ ] 世界 A 两次重进及 Host 重启后核实身份与工作区；独立世界 B 不串文件、锁、进度、故障。两人分别认证，事件只作用于目标，beforeEvents 取消与解绑无残留。（未实机验证，缺授权存档和双玩家）
- [ ] 顶层计数、每 40 tick 周期及事件同时观察：启用重进只初始化一次；停用再关 Host 重进、删除再重进均不复活；验证容量边界及迟到旧发布。（未实机验证，缺授权存档和双玩家）
- [ ] 首拍故障后同进程重连直接 resume 原会话，仅发布者收到一次；同 ID 换版、切会话、撤权及另一玩家均不串发。记录模型消费、私聊提交与实际可见三类证据。（未实机验证，缺授权存档和双玩家）
- [ ] 异常清理后可再执行；将 runtime 双包导入干净世界验证 UI 与玩法，再将 dev 在独立目录构建并加载。保留客户端截图或脱敏记录及失败现场。（未实机验证，缺授权存档和双玩家）

**未实机验证**：需授权的独立存档与双玩家。衔接 [12-17](../archive/2026-12/12-17-script-reliability-fixes/implement.md) 和 [12-18](../archive/2026-12/12-18-script-reliability-followup/implement.md) 的未验收场景，不把归档视为通过。
