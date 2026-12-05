# MCBE Chat Agent 渐进式重构（2026-12-01 路线修订）

## 目标

保留本仓库和玩家入口，先把 Host 与产品 Addon 一次性切到 **MCBEWS/2**，不保留 MCBEWS/1 兼容；在可用状态固定一个干净基线，然后把 Agent 内核重写成最小可用版本：

- 连续对话与上下文管理；
- 一个只读的“查询本人快照”工具，打通 Addon 链路；
- 底层直接使用 Pydantic AI 原生 Model / Provider，支持多种上游协议；
- 删除审批、写世界工具、复杂工具提示词渲染、自建 Trace/审计平台及相关配置。

旧对话 history 文件不要求继续读取；新内核使用独立的新存储格式和路径。

## 已确认决策

1. **不向后兼容**：不保留 MCBEWS/1 fallback，不兼容旧 Addon 业务路由，不迁移旧 provider 配置。Host 与 Addon 必须同版本配套部署。
2. **不做独立“解耦阶段”**：MCBEWS/2 切换完成后直接进入 Agent 重写，不再先做 LegacyAdapter / AgentApplication 过渡层。
3. **干净基线**：现有改动与本文档提交后，从 `dev` 开 `refactor/agent-core` 分支作为 Agent 重写起点。
4. **最小 Agent**：只保留连续对话、上下文管理、一个本人快照工具；不开放写世界工具，因此首版不需要审批。
5. **多供应商**：按 Pydantic AI 原生能力显式构造 Model / Provider，首版覆盖 OpenAI Chat Completions、OpenAI Responses、Anthropic Messages、Gemini 原生 generateContent 四种协议。
6. **旧数据不读**：旧 history、模板、变量、审批记录都不迁移；升级说明写清楚。

## 阶段与验收

后一阶段只有在前一阶段通过后才启动。

| 阶段 | 要交付的变化 | 验收结果 |
| --- | --- | --- |
| 1 · MCBEWS/2 切换 | Host 改用 `McbeServer` / `server.v2`；产品 Addon 改用 MCBEWS/2 TS 接口；只迁移聊天、DDUI 会话、文本流、本人快照链路。审批与写工具不迁移。 | 真实基岩版中，两名玩家共享连接也能登录、聊天、使用 DDUI 会话；`READY_V2` 后业务才执行；中文/emoji 与长文本下行完整；断线重连不重放；旧 V1 Addon 或无 Addon 被拒绝且无业务副作用。 |
| 基线 | 提交全部改动，开 `refactor/agent-core`。 | 从该分支能启动 Host 与 Addon，完成上面的聊天与快照闭环；测试基线通过。 |
| 2 · 最小 Agent | 用 Pydantic AI Agent 替换旧 Worker：短指令、连续对话、上下文裁剪、本人快照工具、四协议供应商。 | 两名玩家各自连续对话不串历史；上下文超限时按预算裁剪且不破坏工具回合；“我在哪”触发快照工具并按结果回答；普通知识问答不调用工具；取消、超时、失败反馈清楚；四种协议可显式配置并至少完成离线契约测试。 |
| 3 · 按需加工具 | 有真实玩家用例后再一次加一个只读能力。 | 每个新工具都有正常、空结果、失败和越权场景；写入能力必须另行设计审批，不随首版带入。 |

## 阶段 1 的范围取舍

- **迁移**：连接生命周期、连接级 `#登录`、原生玩家消息、DDUI 聊天提交与事件流、对话 list/new/switch/save/restore/delete、文本流、本人快照。
- **不迁移**：审批请求与决定、写世界工具（`block_ops`）、MCP、Wiki、模板与变量、trace 诊断入口。旧入口如需保留命令，返回明确的“不再支持”，不做静默降级。
- **原因**：这些能力在阶段 2 会被删除，先移植到 V2 等于为删除写代码。

## 不做的事

- 不重开仓库，不恢复 MCBEWS/1 双栈，不保留旧 wire 断言。
- 不把 Pydantic AI Harness、Shell、SubAgents、Code Mode、自动记忆加入首版。
- 不保留自建 Trace/审计平台、审批 UI、模板/变量系统。
- 不在首版开放写世界工具或重新引入审批。
