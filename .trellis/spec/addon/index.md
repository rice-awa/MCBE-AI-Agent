# Addon / TypeScript 开发规范

## 适用范围

本目录覆盖 [`MCBE-AI-Agent-addon/`](../../../MCBE-AI-Agent-addon/)：Minecraft Bedrock
Script API 的启动、MCBEWS/2 宿主业务调用、游戏内 DDUI、DynamicProperty 持久化和 Vitest
测试。Python Gateway 与它共享的身份、协议和下行约束见
[`../guides/cross-layer-thinking-guide.md`](../guides/cross-layer-thinking-guide.md)。

## 开发前检查

- 阅读 [`MCBE-AI-Agent-addon/README.md`](../../../MCBE-AI-Agent-addon/README.md)，确认
  Node.js 20+、pnpm 9 和构建/打包命令。
- 确认 `mcbe-ws-sdk` 与产品 Addon 来自同一发布 tag；产品代码只从
  `scripts/bridge/sdk.ts` 引用 SDK 导出。
- 阅读 [架构与会话](../../docs/architecture.md) 的架构速览，确认
  `host.chat.submit` / `host.session.request` / `host.events` / `get_player_snapshot`
  的边界。
- 判断改动属于启动、宿主客户端、事件投影、UI 状态还是构建，并只加载对应指南。

## 指南索引

| 指南 | 内容 |
|---|---|
| [基岩版方块 ID](block-ids.md) | 门、活板门和命令状态语法 |
| [目录与模块边界](./directory-structure.md) | 脚本、UI、测试和构建目录 |
| [Bridge 与协议](./bridge-protocol.md) | MCBEWS/2、业务方法、事件流与错误语义 |
| [状态、测试与构建](./state-testing-and-build.md) | 玩家 UI 状态、DynamicProperty、Vitest 和构建检查 |

## 完成前检查

```bash
cd MCBE-AI-Agent-addon
pnpm protocol:check
pnpm test
```

涉及类型、打包或 lint 时再运行 `pnpm build`、`pnpm lint`；协议或玩家路由改动要同时运行
Python 相邻测试。
