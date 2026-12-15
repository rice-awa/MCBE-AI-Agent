# Addon 目录与模块边界

## 当前布局

```text
MCBE-AI-Agent-addon/
├── scripts/
│   ├── main.ts                  # 入口：早期注册 + 世界加载后初始化
│   ├── bootstrap.ts             # 注册 host.ready、UI 入口与显式拒绝的能力
│   ├── bridge/
│   │   ├── sdk.ts               # 唯一 SDK 导出入口（同 tag 相对引用）
│   │   ├── hostClient.ts        # host.* 请求、host.events 单一订阅与错误归一化
│   │   ├── hostSync.ts          # host.events → DDUI 状态与持久化历史
│   │   └── capabilities/eval/   # 管理员动态 JS：注册、执行、订阅、定时器、guards
│   └── ui/
│       ├── entry.ts             # UI 注册与玩家生命周期
│       ├── state.ts             # AgentUiStateV2 与默认值
│       ├── storage.ts           # DynamicProperty 读写/归一化/迁移
│       ├── history.ts           # 历史分页、截断和展示
│       ├── stats.ts             # token / 会话统计
│       ├── commands.ts          # 游戏内 UI 命令
│       └── panels/              # 具体 UI panel、路由与表单适配
├── tests/
│   ├── __mocks__/               # Minecraft Server / UI / GameTest mock
│   ├── bridge/                  # bootstrap、宿主客户端、事件投影测试
│   └── ui/                      # UI state/panel 测试
├── behavior_packs/              # 行为包清单和资源
├── resource_packs/              # 资源包清单和资源
├── scripts/check-sdk.mjs        # pnpm protocol:check：校验同 tag SDK 源可用
└── dist/ / lib/                 # 构建产物，不直接编辑
```

## 新增代码放置规则

- 新的宿主业务调用放 `scripts/bridge/hostClient.ts`，复用其 `bind` / 错误归一化；
  不要在 panel 中直接持有 SDK client。
- `host.events` 的事件投影放 `scripts/bridge/hostSync.ts`；只维护一条连接级订阅，
  不要每个 panel 自己 `stream("host.events")`。
- 新的能力只通过 `registerCapability` 注册；写入世界或高权限能力必须先设计审批、超时与
  失败语义，不要因为"以后可能用到"而悄悄放开。
- `scripts/bridge/capabilities/eval/` 是默认关闭的管理员动态 JS 能力；准入规则
  `guards.rules.json` 与 Host 共用，不要在别处复制一份 guards 逻辑。
- 协议相关字符串、编解码、分片和协商一律来自 `mcbe-ws-sdk`；产品代码不复制。
- UI panel 通过 `ui/state.ts`、`ui/history.ts`、`ui/stats.ts` 和 `ui/storage.ts`
  访问状态；不要让 panel 直接解析 DynamicProperty JSON。
- `scripts/bootstrap.ts` 负责世界加载前后的生命周期分界。早期初始化只注册事件，不读取
  玩家、维度或实体；需要 world 状态的代码放到 world load / `system.run` 之后。

新增源文件要同步检查 `just.config.ts` 的 entry、bundle、copy 和 clean 路径；不要把
`lib/`、`dist/`、`node_modules/` 当作源代码修改。
