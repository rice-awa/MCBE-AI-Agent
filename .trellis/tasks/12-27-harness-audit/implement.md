# 联合验收顺序

- [x] P0：对照[原文](../../../.trellis/archive/reviews/harness-audit-20261227-original.md)固定样本；开始 [C 版本核查](../12-27-script-execution-reliability/implement.md) 和 [A 回执清理](../12-27-audit-model-context/implement.md)，登记无法确认的实机证据。
- [x] P1：按 A 的模型输入证据核对一次脚本拒绝和一次已精简成功回执。执行 [B 并发验收](../12-27-workspace-file-concurrency/implement.md)，核对冲突定位及跨请求数据隔离。
- [x] P2：将 C 的四个案例与相应负例纳入回归；审计确认 Host 拒绝无下发、远端拒绝有回执、成功注册不等于成功触发。
- [ ] 双人实机：READY_V2 后两名管理员分别创建贪吃蛇与反应游戏，交错写入、运行、触发、停止其一；复查另一份源码和调度，另测普通玩家不可写。访客客户端无法启动，按本次要求改验单人；双人未实机验证，见[实测记录](../12-27-harness-audit/evidence.md#单人实机结果)。
- [x] 从审计请求追溯源文件、编译入口与执行回执；核对整包导出和独立导出范围。记录测试命令、版本、异常及残留条件，按子任务判定，不跨项代勾。见[联合验收记录](evidence.md)。
- [ ] 核对各子任务对应 PR、CI、使用文档和 CHANGELOG，确认所有验收项后再更新状态；PR #80 四项 CI 通过，双人未实机验证。
