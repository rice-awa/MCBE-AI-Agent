# 开发文档

本目录只放面向开发者的文档。面向使用者的部署与使用指南保留在 `docs/`。

| 文档 | 内容 |
|------|------|
| [development.md](development.md) | 本地开发、目录结构、调试与测试流程 |
| [非房主 WebSocket 连接修复方案](non-host-ws-uplink.md) | 实机对照、命令回执上行提案与普通聊天回归验收 |
| [游戏内命令重构](command-design.md) | 第一阶段：内置英文命令、五个简写、按权限展示帮助和旧配置迁移 |
| [节点权限与配置拆分](permissions.md) | 后续提案：全局权限、世界覆盖与在线改权；命令入口以命令重构方案为准 |
| [migration-from-pre-refactor.md](migration-from-pre-refactor.md) | 重构前（MCBEWS/1 + 运行时 harness）到 MCBEWS/2 + 最小 Agent 的历史对照；现行[升级指南](../configuration.md#迁移游戏内命令) |
| [agent-tools-migration.md](agent-tools-migration.md) | `dev` 分支旧工具盘点与迁移记录 |
| [dynamic-js-probe.md](dynamic-js-probe.md) | 管理员动态 JS 执行器的 P0/P1 实机探针步骤与结果回填表 |
| [review/](review/) | 架构与提示词评审记录（历史存档） |
