# 修复动态 JS 工具的误操作和无效调用

依据 [12 月 25 日复审](../../../docs/dev/review/dynamic-js-tools-20261224.md)，保留 8 个公开工具和现有 Python 调用方式，避免同名个人调度与世界部署被误停。按现有权限展示工具，错误在付出编译成本前返回，进度只确认有证据的操作。不增加角色、协议、缓存、账本或自动重放。

## Acceptance Criteria

- [x] R1：模型停用和删除必须显式选择 `schedule` 或 `world`。遗漏不请求桥，指定后只操作该目标。Python 直调仍默认 `world`。
- [x] R2：默认名单、工作区和 MCP 关闭时，模型实际收到的工具数为动态 JS 开启管理员 17、普通玩家 8，关闭两者各 8。撤权下一轮生效；Skill 目录与正文一致，无指南时隐藏 `read_skill`。保留网关鉴权和审计。
- [x] R3：世界部署 ID `烟花` 被拒且提示 `fireworks-1`，个人调度仍可用中文；经 ProgressGuard 的持久工作区缺 ID 或禁用持久化时分别返回 `DEPLOYMENT_ID_REQUIRED`、`PERSISTENCE_DISABLED`。以上错误均零编译、零下发。
- [x] R4：进度展示订阅 key、停用和删除的作用域与 ID。调度 `a  b` 仅由原 ID 的匹配回执确认，`a b` 或脱敏后重名不能核销；其他证据要求不变。
