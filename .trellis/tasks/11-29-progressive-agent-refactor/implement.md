# 实施顺序：第一批只做发布版 SDK 实机往返

## 开工条件

任务保持 `planning`。确认本计划后再开始 1A。实机检查需要可连接本地 Host 的 Minecraft Bedrock 测试环境、启用 Beta APIs 的测试世界，以及配套 wheel 与参考 Addon；先记录游戏版本并核对 SDK 的最低引擎声明 `1.26.30`。没有实机时可以核实工件，但不能用自动化互通代替实机结果。

## 1A · 实机验证（不改产品代码）

- [ ] 取得 [SDK v0.3.1 发布工件](https://github.com/rice-awa/mcbe-ws-sdk/actions/runs/46236183252)的参考 Addon；工件不可取时从同一 tag 构建。在隔离环境执行 `python -m pip install --only-binary=mcbe-ws-sdk 'mcbe-ws-sdk==0.3.1'`，用 `python -m pip show mcbe-ws-sdk` 记录版本和安装位置，不用 editable SDK 冒充发布 wheel。
- [ ] 在测试世界只启用参考包，不同时运行产品 Addon。按[该 tag 的 run-player 文档](https://github.com/rice-awa/mcbe-ws-sdk/blob/v0.3.1/docs/getting-started.zh.md#run-player)启动示例，执行 `/wsserver`，确认连接达到 `READY_V2`。
- [ ] 用 `!player` 验证显式传递当前 `sender`，在终端取得该玩家只读快照；走 SDK delivery 单独检查长中文和 emoji 的实际下行。
- [ ] 断开后重连，再验证一次只读请求；确认旧请求不重放。分别验证缺少配套 Addon 和使用旧 V1 Addon 时业务不执行。
- [ ] 在任务下记录脱敏证据：游戏/包版本、工件来源、就绪状态、请求目标和结果、文本、重连及拒绝场景。任一必需场景失败就在 1A 定位，不进入 1B。

## 通过后再开后续批次

1. **1B · `refactor/mcbews2-transport`：** 从最新 `dev` 做原生聊天纵切，再迁 DDUI 和审批。把 SDK Wheel Contract 更新为正式 V2 wheel 隔离安装与 Python/TS 互通；执行受影响的 Gateway、会话、SDK 依赖 pytest，以及 Addon 的 `pnpm protocol:check`、`pnpm test`、`pnpm build`。现有 V1 测试按业务含义迁，不保留失效的 V1 wire 断言；真实复制世界验收和回退另记。
2. **阶段 2 · `refactor/agent-transport-seam`：** 逐步把队列、会话、审批与取消移到同一应用所有者，接回旧 Worker；用 pytest 验证 SDK-free 对话、并发、超时、断线和拒绝，不让 import 测试冒充闭环。
3. **阶段 3 · `refactor/minimal-agent-core`：** 先无工具，再只读快照；用 `FunctionModel`、旧存档样本和 fake exporter 验收。确认 Logfire 项目及脱敏后验证实际 trace，再退役旧观测与不再用的 Agent 代码。
4. **阶段 4 · 按用例迁工具：** 每批单独列功能、拒绝/失败路径、实机证据和回退条件。写入所需审批不属于首版只读 Agent 的先决条件。
