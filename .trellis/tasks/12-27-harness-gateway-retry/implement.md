# 实施

- [x] 模型网关重试与审计（G1–G3）：`tests/test_gateway_retry.py` 覆盖 Responses 连续故障、Chat 恢复、退避取消、原时限和断流不重放。
- [x] 上下文去重与通知收敛（C1–C3、N1–N2、H1）：离线验证完成。
- [x] 审计修复与实录验证（A1–A3）：实录与浏览器验证完成。

## 验证证据

- G1–G3：真实 SDK + 离线 HTTP 传输，首次输出时限内 502、503、504 共三次发送、两次重试事件。429 等待不提前重发，400、401、403 直接失败；取消与已出流后断开均只发一次。见 `tests/test_gateway_retry.py`。
- C1–C3：`tests/test_error_feedback.py` 验证提醒一次性、脱敏和预算；`tests/test_interrupted_history.py` 验证有效回执、补充、逐字引用旧标记的玩家原文和摘要绝对边界。
- N1–N2、H1：`tests/test_long_run_acceptance.py` 覆盖五种执行状态，`tests/test_gateway_v2.py` 核对聊天通知与终态码，`tests/test_tool_timeout.py` 核对结构化结果。DDUI 按 Host 的 message 显示，不向玩家消息拼接错误码。Addon `pnpm test` 416 项通过，`pnpm build` 含协议检查通过。
- A1–A3：在内存中回放指定请求的本地审计记录。玩家行与原始本轮输入一致，唯一提醒关联 `63d980308727fed5`，正文与该请求的 system part 一致。最后一次模型调用超时，前 13 条已确认响应仍按正确时序显示。浏览器打开构建后的账本，点击「提醒」和「查看模型请求 1」可进入模型上下文。历史文案按实录保留。
- 静态检查：变更的 20 个 Python 生产文件通过 `mypy --explicit-package-bases`；Ruff 通过。测试目录另有既有类型问题。

## 实机待验

重启 Host，加载本次构建的 Addon，检查聊天与 DDUI 中的超时、停止、脚本失败和回调登记文案。对照审计确认普通工具失败无额外告警、停止只通知一次。未实机验证，任务保持进行中。
