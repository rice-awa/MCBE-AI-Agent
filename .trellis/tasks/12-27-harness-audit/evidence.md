# 联合验收：同一条工具调用的三份证据

## 固定的历史样本

按 [design.md](design.md) 的十个请求前缀只读查询本机 SQLite，按 trace 读取 span，按请求读取事件和历史，用 `build_trajectory`、`model_context` 核对。共 64 次模型请求，79 次工具调用可定位到后续输入。`execute_js`、`put_js_deployment`、`run_workspace` 分别成功 20/23、3/4、1/1；24/28 是调用统计，包含查询及修正。没有用它估算首试成功率。

- `355758fb`：第 2 次输入里的部署列表已省去 hits 解释，原始回执仍有。第 4 次比第 3 次新增 7 个消息片段，包含远端拒绝和另一条独立的忙锁回执。等待建议确实出现在当时输入中。该轮聊天结束不代表贪吃蛇已落盘。
- `15407328`：第 3 次输入中的列表也已精简；`28d3dfe7` 第 2、7 次仍含原解释。各次按历史证据呈现。
- 四次脚本拒绝首次进入后续输入的请求序号：`02afc502` 第 5 次、`355758fb` 第 4 次、`28d3dfe7` 第 5 次、`581238de` 第 6 次。

## 同连接并发回归

`.venv/bin/python -m pytest tests/test_harness_audit.py`：两个管理员在同一世界交错保存 `src/snake.ts` 和 `src/reflex.ts`，用相同的工具调用 ID `write`、`run`。第 2 次模型请求分别下发独立入口，各自编译的代码只含本方模块；第 3 次收到各自的结果。两份源码均已发布。脚本和回执由离线模型与桥接夹具提供，未接入游戏世界。

| 个人调度 | 首次回执（未重放） | 如何核对 |
| --- | --- | --- |
| snake | 远端 `GUARD_REJECTED`，执行 0 ms | 审计工具状态失败，模型看到 `not_started` |
| reflex | `registered` | 原始回执 `effect_verified=false`，模型未收到固定查询指令 |

审计按请求和工具调用 ID 串起写入路径、入口、源码提交状态、编译标识与时长。模型结果不包含编译标识和内部计时。两人的游戏效果、双人停止和导入包均未实机验证。

## 复审后的回归

- 读取越界时 Harness 报错，不能借此覆盖未读的文件。已变更的草稿在重新合并前预检返回 `FILE_CHANGED`，读取和文件大小来自同一已发布版本。发布后清理失败记告警，与下一组改动隔离，不把已生效的发布报成失败。
- `round_trip_ms` 从发起桥请求计到收到结果或到期，`typecheck_ms` 单列，定向取消另计。旧 `execute_js` 往返值包含 Host 检查，不据此推算纯网络延迟。
- `.venv/bin/python -m pytest -q tests/test_workspace_{lock,snapshot,tools}.py tests/test_harness_audit.py tests/test_dynamic_js_gateway.py`：146 项通过。原先并发跑测时超时的 5 个 `test_long_run_acceptance.py` 用例在原 5 秒限制下单独复测通过。
- 显式 `entry: null` 在工具参数校验时拒绝，避免退回整包。省略仍按主入口；显式字符串按所选入口处理。
- GPT‑6.3 high 分别对照原文复审代码与需求。迟到的根 span、同轮重复调用 ID、嵌套截断、密钥脱敏和辅助请求跳转见 [A 的回归与浏览器记录](../12-27-audit-model-context/implement.md)。只读 `ctx` 属性、工作区编译后的限制与实际构建物判定见 [C 的判定表](../12-27-script-execution-reliability/design.md)。
- 改动的 35 个 Python 生产文件通过 `mypy --explicit-package-bases`；修改和新增的 Python 文件通过 Ruff。复测同一组十轮历史样本，模型结果关联和调用统计不变。
- 需求复核确认首轮 8 项已修复。代码复核另发现备份清理异常可能误报发布失败；`6c3e9d8` 将备份置于草稿目录，删除失败只记告警。故障注入验证正式文件、后续修改基线和回滚路径，`tests/test_workspace_lock.py` 7 项通过。
