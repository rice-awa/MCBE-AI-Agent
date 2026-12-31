# 发布流程

涉及游戏行为时，先完成[实机验收](testing.md#实机验收)。只在发版 PR 更新版本号。

1. 在发版 PR 更新 `_version.py`，运行 `bash scripts/sync-version.sh` 并提交同步改动。
   将 `Unreleased` 整理到 `## [X.Y.Z]` 下，写 `### 版本亮点`（3–5 条用户可感知变化），
   有升级要求时加 `### 升级必读`。
2. 合入 `master` 且 CI 通过后，维护者在确认过的提交上打 `vX.Y.Z` 标签，只推送该标签。
   GitHub Actions 会测试、验包并发布；手动运行 Release 仅演练，失败可重跑，不要移动已发布的标签。
3. SDK 单独发布，先验 SDK wheel 和契约；本仓库不会替你打 tag，也不上传 PyPI。涉及游戏行为的发布先做实机验收。
