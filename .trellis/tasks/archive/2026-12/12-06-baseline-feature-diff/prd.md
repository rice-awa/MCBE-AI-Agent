# 与重构前基线比对功能差异

## Goal

逐项对照 MCBEWS/2 / Agent 内核重构**前**的功能清单，确认哪些**保留**、哪些**删除**、哪些
**行为变化**（覆盖命令、会话、工具、认证、审计、配置六个维度），产出一份差异记录，避免升级
用户按旧行为预期使用而出错。

## Requirements

- 建立一个「重构前基线功能清单」：从 git 历史（重构起点 commit 之前）与旧文档还原。
- 逐项标注：`保留`（行为一致）/ `保留但行为变化`（写清差异）/ `删除`（写清替代或缺失）。
- 维度至少覆盖：
  - **命令**：`AGENT *` 系列、`save/restore/delete/status/saved`、连续模式、上下文开关等被删命令，
    以及新增/保留的 `#登录` / `AI` / `AI 对话` / `切换模型` / `#stop` / `帮助`。
  - **会话**：新建/清空/恢复/列表 + 数字 ID、每次连接新空会话、JSONL 格式 v1、摘要行。
  - **工具**：只读世界工具、`run_command` 双通道、wiki 工具；已删的写世界/Shell/SubAgent/审批等。
  - **认证**：按玩家 JWT、重连自动恢复、dev_mode。
  - **审计**：本地 SQLite 平台、SSE、轨迹、压缩事件。
  - **配置**：扁平 provider → 命名实例 + 显式 protocol；`command_tree`；`compaction` 等新增项；
    旧字段的拒绝与迁移提示。
- 产物放 `docs/dev/`（例如 `docs/dev/migration-from-pre-refactor.md`），并在 `docs/dev/NEXT.md`
  与 `CHANGELOG.md` 中登记。
- 明确「升级须知」：旧 `tokens.json` 格式需重新 `#登录`；旧配置字段被拒绝；旧 Addon 不兼容等。

## Non-Goals

- 不修改代码行为（纯文档/比对）。
- 不实现兼容层或迁移工具。

## Acceptance Criteria

- [ ] 产出一份差异记录文档，覆盖六大维度，逐项标注 保留/变化/删除。
- [ ] 每个「删除」项写明替代方案或「无替代」。
- [ ] 每个「行为变化」项写明新旧差异。
- [ ] 附「升级须知」清单。
- [ ] `docs/dev/NEXT.md` 移出该项；`CHANGELOG.md` 登记。
- [ ] 比对依据可追溯（引用 commit / 旧文档路径），不臆造。

## Notes

- 需求来源：`docs/dev/NEXT.md` 待做第 3 项。
- 纯研究/文档任务，轻量：PRD-only 即可，可不写 design/implement（若需要则补 research/）。
