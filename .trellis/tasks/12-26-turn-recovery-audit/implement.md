# 实施与验证

## 中断上下文

- [x] 用 tests/test_error_feedback.py 的 FunctionModel 捕获请求，先复现成功、超时、追问的顺序；覆盖连续失败、补充、取消、切会话和同连接双玩家。
- [x] 在终态记录和请求组装处完成脱敏、预算及一次性注入；核对无进度、权限变化和未知副作用场景。
- [x] 同步 docs/dev/development.md、相关规范及 CHANGELOG.md。运行 pytest tests/test_error_feedback.py tests/test_agent_minimal.py tests/test_long_run_replay.py tests/test_progress_history.py 及改动文件 Ruff、mypy 检查。检查 JSONL、请求中提醒出现次数与实际工具调用次数。

## 审计排障

- [x] 以“成功 → 超时 → 有工具拒绝的成功回答”覆盖异常统计、导航次序、缺失或截断输入，补充 tools/audit/web/dev 相邻测试。
- [x] 完成会话头、轮次头和详情联动，验证折叠、筛选、重复跳转、实时跟随与窄屏布局。
- [x] 在 tools/audit/web 运行 node --experimental-strip-types --test dev/*.test.mjs、pnpm typecheck 和 pnpm build；运行 pytest tests/test_audit_api.py tests/test_audit_trajectory.py。更新 docs/audit-platform.md、CHANGELOG.md 和单文件产物。
- [x] 用本地审计查看器打开构建结果，检查桌面和窄屏实际页面，走通异常 → 详情 → 下一轮请求 → 恢复跟随。核对旧记录没有被补写。

## 联合验收

- [x] 对照已有记录和离线新请求核对两种提醒，更新变更说明，检查 git diff --check。

## 联合验证记录

- 在已有三轮会话中，轮次失败 1 次，工具失败 2 次，后一项分别定位到第二轮的脚本失败和第三轮的工具拒绝。旧的第三轮首次请求只有“继续”和超时原因。
- 用 FunctionModel 和独立审计库重现同一顺序。新请求同时显示“继续”、超时原因、建筑群与调到白天的要求以及现场核验提示，JSONL 没有中断轮次。
- 在 Chromium 1440×900、390×844 上验证折叠、异常切换、下一轮请求及跟随恢复；桌面另测框选、搜索、键盘与深链。暂停跟随后，SSE 将 3 轮增至 6 轮，选中行仍在原位，滚回底部恢复跟随。
- Python 相关离线回归、前端 15 项测试、Ruff、前端类型检查与构建通过。mypy 仍报告 4 处既有依赖错误：`tools/audit/store.py:279`、`tools/audit/span_mapping.py:88`、`config/observability.py:125`、`services/agent/tools/export.py:85`。
- 未实机验证：真实模型的续做选择和游戏内建筑效果。
