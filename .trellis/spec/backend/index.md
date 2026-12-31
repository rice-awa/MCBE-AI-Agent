# Backend / Python 服务开发规范

## 适用范围

本目录覆盖仓库根目录的 Python 服务端：配置、会话标识、Agent、Gateway 与认证。
Addon 的 TypeScript 代码见 [`../addon/index.md`](../addon/index.md)，Python 与 Addon
之间的共同约束见 [`../guides/cross-layer-thinking-guide.md`](../guides/cross-layer-thinking-guide.md)。

架构为 MCBEWS/2 传输层与 Pydantic AI Agent 内核。旧 MCBEWS/1、Runtime Harness、审批、
写世界工具、模板/变量、Trace、旧 MCP 运行时已删除，不提供兼容分支；内置只读 `sapi_docs`
MCP 与 `skills/dynamic-js` Agent Skill 已接入，Wiki 检索工具已回归，工具定义集中在
`services/agent/tools/` 包并由工具管理器统一注册。

## 开发前检查

开始涉及服务端的任务前，先阅读：

1. [`AGENTS.md`](../../../AGENTS.md)，确认协作规则与安全边界。
2. [开发指南](../../docs/development.md)，确认目录与 provider 配置方式。
3. 本索引中与改动路径对应的指南。

涉及玩家消息、会话、上下文、模型切换或下行消息时，先标出当前事件的 `sender` /
`player_name`；涉及长文本下行时，先确定复用的 `TextDelivery` 或 SDK delivery。

## 指南索引

| 指南 | 内容 |
|---|---|
| [上下文与轮次](context.md) | 压缩、系统提醒、超时、中断恢复与补充消息 |
| [工具与权限](agent-tools.md) | 注册、动态 JS、工作区、进度、MCP 与技能 |
| [目录与模块边界](./directory-structure.md) | Python 模块职责、测试和文档位置 |
| [运行时架构](./runtime-architecture.md) | MCBEWS/2、[游戏内命令](./runtime-architecture.md#游戏内命令)、业务方法、AgentApplication 与 Agent 的异步边界 |
| [会话与身份](./session-and-identity.md) | 玩家隔离、对话键、锁和身份传递 |
| [配置与敏感信息](./configuration-and-secrets.md) | `config.json`、`.env`、provider 实例和新增配置字段 |
| [错误处理](./error-handling.md) | 边界转换、取消、超时与"结果未知" |
| [日志与可观察性](./logging-and-observability.md) | structlog、身份字段和脱敏 |
| [质量与测试](./quality-guidelines.md) | Python 风格、类型、pytest 和交付检查 |

## 完成前检查

- 运行与改动范围相邻的 pytest；默认测试不应依赖真实 LLM、Minecraft 世界或外部网络。
- 检查所有玩家相关路径仍显式传递 `player_name`，并检查同一连接下两名玩家不会共享会话状态。
- 检查新增的长文本下行仍经过 `TextDelivery` / SDK delivery，而不是复制分片逻辑。
- 检查日志没有写入密钥、完整凭据或未经允许的正文。
- 若修改配置字段，同时更新 `config.example.json`、Settings 模型和相邻配置测试。
- 涉及 SDK 契约时，运行 `tools/check_sdk_wheel.py` 并确认安装的是 PyPI wheel，而不是
  nested editable checkout。
