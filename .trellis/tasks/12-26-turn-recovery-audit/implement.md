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

## 持续活动与工具超时

- [x] 同步配置、CLI、升级说明和运行规范，检查旧值与 provider 覆盖。
- [x] 用离线模型验证慢流、无首个输出、中途停滞、工具超时后同轮续做、取消与进度审计。
- [x] 检查用户体验相关的其他提前中断路径，更新结果记录并在主题分支提交。

### 超时回归记录

- 使用 `MCBE_LONG_REPLAY=1` 和旧值 `run_timeout=180`，每 18.1 秒产生一段，完整收到 10 段并正常结束（测试 181.81 秒）。本地回环 SSE 验证真实 OpenAI Chat 客户端能跨过较短的请求等待值持续出流，并区分首事件等待、网络超时和流停滞。
- 用独立审计库回放“小屋成功 → 建筑群出流后停滞 → 继续”。第三轮首次请求带有建筑群目标；快照查询等待 0.45 秒超时，下一次模型请求收到 `TOOL_TIMEOUT`，审计顺序为两次模型请求之间一次失败工具，整轮成功。失败轮未写入成功历史。
- 写入超时保留未知进度，不阻塞同批其余工具。将工具上限设为 1 时，第一次超时后模型可继续回答，但第二次调用不会下发。验证本地文件与计划更新不因新期限提前结束。
- 核对了取消、断线清理、用量限制、压缩回退与 MCP 降级。保留这些边界及脚本入口、桥接回执的独立时限。修正对未执行的循环格式错误一律停手的提示，确认修正前被拦截、修正后可通过同一套规则。
- 预算与会话相关 190 项、配置与指南等 217 项、工具超时 8 项离线测试分批通过。Ruff 通过；mypy 仍为上文 4 处既有依赖错误。未实机验证：真实模型如何处理超时、MCBE 中的操作效果及上游服务自己的时限。
