# 设计决策与提案

## 已采用

[游戏内命令](decisions/command-design.md)：第一阶段采用内置英文命令和五个简写。当前行为见[命令清单](../../docs/commands.md)。

## 实施中

[权限预设与按世界授权](proposals/permissions.md)：沿用 `auth.admins`，默认管理员全权、普通玩家只读。按需用 `#perms` 分配角色，文件只保存差异。见[实施任务](../tasks/01-01-permission-presets/prd.md)。

## 待讨论

- [多人审计与世界玩法发布修复](../review/2027-01-01-multiplayer-audit.md)：修复请求表快照，区分单次输入与累计用量，补齐容量诊断并分阶段扩容。
- [社区发布](proposals/community-release.md)：安装包、玩家指南与演示计划。当前发版按[发布流程](../docs/release.md)执行。
