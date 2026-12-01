# 跨层数据流与契约

## 先画出实际链路

涉及 Python 服务、SDK、Addon 或 Minecraft 世界的任务，先把完整数据流写出来：

```text
玩家事件 / Addon UI
  → SDK MCBEWS/2 事件与 sender
  → Gateway Hook / CommandHandlers / HostBusiness
  → AgentApplication（入队）
  → Agent + 只读工具
  → EventSink
  → TextDelivery / host.events（stream/1）
  → Addon 玩家 UI / 游戏世界
```

每个箭头都要回答：输入结构是什么、谁验证它、错误如何返回、是否带 `player_name`、
是否可能重复或超时，以及是否产生外部副作用。

## 本项目的三个关键契约

### 1. 玩家身份契约

同一 `/wsserver` 连接可以承载多个玩家。`sender` / `player_name` 从事件入口开始必须贯穿
命令、`AgentApplication`、工具上下文、`EventSink` 和最终 Addon 响应。任何只按
`connection_id` 或 SDK `ConnectionState.player_name` 分支的实现都可能串玩家。

### 2. 线协议与分片契约

线协议权威是 MCBEWS/2，由 `mcbe-ws-sdk` 拥有：`mcbews:negotiate_v2` / `mcbews:packet_v2`
与 `stream/1`。宿主不实现编解码或分片；Addon 直接引用同 tag SDK TS 源。
`MCBEWS_BRIDGE` 是可信桥接玩家，不是业务玩家。不要引入 MCBEWS/1、V1 fallback 或旧
`mcbeai:*` 运行时路由。

详细约束见 [`backend/runtime-architecture.md`](../backend/runtime-architecture.md) 和
[`../addon/bridge-protocol.md`](../addon/bridge-protocol.md)。

### 3. 配置与持久化契约

普通配置来自 `config.json`，敏感值通过 `.env` 中的 `${VAR}` 引用；Pydantic Settings 在入口
验证。对话历史是 `data/conversations_v2` 下的版本化 JSON（`ModelMessagesTypeAdapter`），
Addon UI 状态是玩家 DynamicProperty（DDUI persistence `2`）。不要让 UI 直接依赖 Python
内存结构，也不要让日志文件成为业务状态源。

## 跨层修改清单

开始实现前：

- [ ] 列出事件、请求、队列、服务、流和 UI/世界的每个边界。
- [ ] 明确 `player_name`、`conversation_id` 和 `response_id` 的来源与去向。
- [ ] 明确验证位置：Pydantic 配置、Gateway 参数校验、`SnapshotGateway` 状态映射或 Addon
      边界。
- [ ] 明确超时/取消/重复/外部状态未知的语义。

完成后：

- [ ] 两名玩家共享一条连接的隔离测试仍通过。
- [ ] 成功、空内容、无效 payload、未知能力、超时/取消都有测试或明确的失败行为。
- [ ] 长文本仍走 `TextDelivery` / SDK delivery，未产生第二份分片算法。
- [ ] 文档、配置模板、Python 测试和 Addon Vitest 对同一字段/协议值保持一致。
