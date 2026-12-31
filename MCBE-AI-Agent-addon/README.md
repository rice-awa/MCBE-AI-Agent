# MCBE AI Agent Addon

MCBE AI Agent 的 Minecraft Bedrock 侧组件：提供脚本桥接（Script Bridge）与游戏内聊天 UI，通过 WebSocket 与 Python 服务端（`/wsserver`）通信。

完整的系统说明、安装与使用文档见仓库根目录 [README](../README.md) 与
[.trellis/docs/development.md](../.trellis/docs/development.md)。

## 功能

- **脚本桥接**：在 MCBEWS/2（`mcbews:negotiate_v2` / `mcbews:packet_v2`）上与 Python 服务端双向通信
- **游戏内 UI**：聊天面板、会话列表/恢复（显示宿主分配的数字编号 `#n`）、统计与流式文本展示；打开面板时从 Host 同步 active 会话与最近轮次

## MCBEWS/2 契约

本 Addon 不内置线协议实现。它直接引用同一 tag 的 SDK addon TypeScript 源
（`mcbe-ws-sdk/addon/scripts/**`）获得 `startAddon`、`registerCapability`、
`getV2Endpoint` 与 `registerV2Stream`；编解码、分片、重组和协议协商都由 SDK 拥有。
`scripts/check-sdk.mjs`（`pnpm protocol:check`）只校验该源码可用，不同步协议资产。

连接必须完成协商进入 `READY_V2` 后业务才执行；旧 MCBEWS/1 路由会被拒绝且无业务副作用。
产品能力面包括宿主业务方法（聊天提交、会话管理、文本事件流）、SDK 默认的
`get_player_snapshot` / `get_inventory_snapshot`，以及产品注册的 `run_world_command`、
`get_look_block`、`find_entities`。命令策略由宿主决定；Addon 只执行宿主发来的命令。
方块写入能力仍未注册。DDUI 状态是玩家 DynamicProperty 的 per-conversation 格式，
版本为 `2`。

`host.events` 流按连接消费，面板关闭后仍写入历史；重连时重新绑定并重开流，不重放旧请求。

## 构建与部署

首次构建先按[构建指南](../docs/build-addon.md)检出与 `requirements.txt` 匹配的 SDK 并安装其类型依赖。以下命令在 `MCBE-AI-Agent-addon/` 下运行。

```bash
pnpm install --frozen-lockfile

# 构建（生产模式会去除 dev: 标签）
pnpm build:production

# 打包为 .mcaddon
pnpm mcaddon:production

# 本地部署到 Minecraft 开发目录（本机路径配置在 .env.local）
pnpm local-deploy
```

`local-deploy` 支持 `--watch` 模式监听变更自动编译部署。

自定义部署目录时，在本目录新建 Git 已忽略的 `.env.local`，保留 `.env` 中的项目默认值。构建工具会自动追加开发包子目录。

```dotenv
MINECRAFT_PRODUCT="Custom"
CUSTOM_DEPLOYMENT_PATH="/absolute/path/to/games/com.mojang"
```

先验证 SDK wheel 与同版本的 TS 源，再发布 Host 和产品 Addon。产品版本由根目录的
`_version.py` 决定，在根目录运行 `bash scripts/sync-version.sh` 同步包版本和清单。

发布前真实 MCBE smoke 需覆盖：`READY_V2` 后业务才执行、共享连接下的两名玩家、
CJK+emoji 分片、`get_player_snapshot` 往返、断线重连不重放，以及旧 Addon/无 Addon 被拒绝。
自动化测试不等于实机通过。协议细节以 `mcbe-ws-sdk` 的 MCBEWS/2 文档和本仓库
`.trellis/docs/development.md` 为准。

## 版本

Addon 版本与 Python 服务端统一，以仓库根 `_version.py` 为唯一真源，由 `scripts/sync-version.sh` 同步。
