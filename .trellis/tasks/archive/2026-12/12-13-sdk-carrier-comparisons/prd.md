# 修复 MCBEWS/2 下行比较符触发的动态 JS 超时并发布 SDK

## 依据与边界

c-f07a1abd 紧凑脚本部署成功；c-d41f8898 七次超时的 112 片离线对齐现场字节数，带 `>= ` 或 `<= ` 的 29 片全部收到 246/247 B 响应，其余 83 片为 204 B。现场未记录状态码，按内容相关的命令解析风险处理。
在 SDK 序列化后、分片计费前保护下行尖括号；由既有 JSON 解码恢复原文。保留上行、选择器、461 B 默认预算与超时未知语义。无需修改 JS、重试写操作或修改已安装包。

## Acceptance Criteria

- [x] SDK Python 和 TS 下行回归、跨语言重组与超限检查通过。
- [x] 诊断按 wire_request_id 关联分片序号与原生命令数值状态码，不收集源码和错误正文。
- [x] 独立子代理审查并处理发布阻塞项。
- [x] 发布 SDK 0.4.2，核对 tag、PyPI 和配套发布产物。
- [x] Agent 的 wheel、构建引用及契约检查同步到同一版本并验证。
- [ ] 游戏实机对照：未连接授权测试世界，待用单片比较表达式及多片只读请求确认业务回执。

### 第 34 号会话追加：上行回执

原下行修复保留了上行原文。第 34 号会话的 `tell` 在发送 `3 >= 3` 结果文本时被拒，首个请求等待 15.17 秒；只返回布尔值的请求 108 ms 成功。

- [x] SDK 上行转义比较符，单片、多片和字节上限通过跨语言测试，语法错误原文可还原。
- [x] 模拟 `tell` 拒收中间分片，按原请求 ID 回传有界错误，不重新执行脚本。
- [x] 产品 Addon 的超长错误回执保留错误码、消息并通过真实协议编码，构建本地测试包。
- [x] 离线加载产品包内的 `main.js`，模拟游戏事件，与 Python Host 联调。比较文本、非法 JS、模拟命令拒收分别得到成功、`SYNTAX_ERROR`、`HANDLER_FAILED`，审计均为 `handled`。
- [ ] 新包实机对照：未连接授权测试世界，待验证比较文本和非法 JS 均收到对应回执。

## 交付记录

- SDK f464ba0：转义和逐片诊断，v0.4.1 的 TS 接收器可重组新版发送的 24 片，旧包无需替换。两次独立审查均无阻塞项。
- 同一连接用 wire_request_id 将 prepared 的 transport_id、fragment_index、fragment_count 与 received 的 status_code 关联。原生命令成功不代表脚本执行成功。后续若实机确认拒绝状态码，再评估按传输 ID 提前终止等待，不自动重放。
- Host：隔离环境叠加依赖时全套 pytest 在加载 logfire.testing 处中断；改用项目依赖与单独安装的候选 wheel，契约及动态 JS 网关 32 项通过。按用户要求不重复全套。
- [发布流程](https://github.com/rice-awa/mcbe-ws-sdk/actions/runs/49074517750)通过，PyPI 和 [GitHub Release](https://github.com/rice-awa/mcbe-ws-sdk/releases/tag/v0.4.2) 已发布。
- [发布流程](https://github.com/rice-awa/mcbe-ws-sdk/actions/runs/49076286053)通过，PyPI 与 [GitHub Release v0.4.3](https://github.com/rice-awa/mcbe-ws-sdk/releases/tag/v0.4.3) 已发布；集成包内含 `mc-ws-sdk.mcaddon` / `mc-ws-sdk-base.mcaddon`（pack 1.1.3）与 0.4.3 wheel。Host 侧 `tools/check_sdk_wheel.py` 对已发布 wheel 通过，全套 pytest 826 项、Addon 231 项与 `pnpm build`（含 protocol:check）均通过。
- 合入 `dev` 并推送。真机对照仍未执行：当前测试设备为 Android 8 / MCBE 1.21.132.1，低于 1.26.30 引擎基线，无法加载新包。
