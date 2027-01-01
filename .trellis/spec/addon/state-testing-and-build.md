# 状态、测试与构建

## UI 状态所有权

UI 状态必须以玩家为边界。`ui/storage.ts` 是 DynamicProperty 的唯一读写与归一化边界；
`hostSync.ts` 通过 `world.getAllPlayers().find(p => p.name === playerName)` 找到目标玩家，
再把事件应用到该玩家的活跃 `AgentUiStateV2` 或从 DynamicProperty 加载的持久状态。不要用
单例状态承载所有玩家的历史、设置或响应预览。

`AGENT_UI_STATE_PROPERTY_KEY = "mcbeai:ui_state"` 是旧世界保留的本地存储键，不是线协议。
DDUI persistence version `2` 是独立版本轴，不等于 MCBEWS/1、capability request schema 或
text framing；不要把 persistence `2` 写成已接入官方 DDUI API。

## DDUI persistence 2 格式

`scripts/ui/storage.ts` 采用 per-conversation 桶：

```json
{
  "version": 2,
  "activeConversationId": "default",
  "conversations": [
    {
      "id": "c-1a2b3c4d",
      "numericId": 1,
      "shortLabel": "",
      "title": "",
      "history": [],
      "lastActiveAt": 0
    }
  ],
  "conversationOrder": ["c-1a2b3c4d"],
  "settings": { "showToolEvents": false },
  "stats": { "...": 0 },
  "bridgeStatus": "disconnected"
}
```

- v1 扁平 `history` 在加载时迁移到 `default` 桶；新代码只使用 `AgentUiStateV2`。
- `PERSISTED_HISTORY_LIMIT` 与 `MAX_CONVERSATIONS` 在写入时截断，避免 DynamicProperty
  无界增长。
- DynamicProperty 读写失败是游戏运行时可能出现的外部边界，应返回
  `{ ok: false, error }` 或保持当前 UI，不让一次保存失败杀掉 response handler。

## 世界部署快照

`eval/deploymentStorage.ts` 管理物理快照，`deployments.ts` 管理业务记录、存储锁和实例。仅在世界副本试验分片版，发布前须实机验证双份快照的空间和耗时、双玩家重载触发及备份恢复。

- `mcbeai:eval_deployments_v1` 是唯一提交入口。旧 `schema=1/2` 最多 24 KiB，只读不迁移。`format="deployment-parts-v1"` 的索引含 `group`（A/B）、`count`（1–11）、`bytes` 和 `checksum`。下标从 0 开始，分片键为入口加 `_<group>_<i>`；每片按码点切分，最多 24 KiB。拼接正文仍是 `schema=2`，逻辑预算 256 KiB。索引不是 MCBEWS/2 的协议版本。
- 入口和分片都不存在才能按空世界处理，首次写分片前先确认空基线。缺片、错序、等长损坏、未知格式或遗留孤片均返回 `STORAGE_INVALID`，禁止猜测另一组或覆盖为空。旧格式首次成功写入才切换索引，旧版回退须恢复迁移前备份。
- 在锁内校验当前版本和世界代次。工作区执行入口期间放锁，提交前重新准入。先写非活动组并读回完整正文，最后写索引并读回，确认后才释放旧实例。清理失败不撤销提交；下次复用非活动组时重试。写失败仅在旧入口和正文均确认时返回 `previous_verified=true`，否则返回 `STORAGE_STATE_UNKNOWN`，阻止继续写入直到重载校验。
- `eval-deployments.test.ts` 与 `eval-workspace-deployments.test.ts` 覆盖旧存档、跨片 Unicode、同 ID 替换、并发抢占、写片和切换中断、回滚与清理失败。含停用预留 262,144 字节允许，262,145 字节拒绝并报告缺口 1；详见[容量回执](../backend/runtime-architecture.md#工作区持久版本与容量)。

## 流式与终止事件

- `hostSync.ts` 以 `(playerName, conversationId, responseId)` 为键缓冲 `text.delta`。
- `text.done` / `text.failed` 是终止事件：每键只处理一次，晚到 delta 直接丢弃。
- 有文本时把完整文本作为 assistant 历史写入；无文本时只更新 usage/状态。
- 面板关闭时仍消费 `host.events`，通过加载-更新-保存持久状态写历史；活跃 UI 与持久状态
  两条路径**互斥**，确保 usage 只计一次。
- `tool.status` 只影响预览，不写入历史。

## 宿主会话同步

- `syncActiveConversation(player, uiState)`：`list` → 找 active → `history`；用返回的
  messages **整体替换**该 bucket 的 history（不追加，避免重复）。
- 打开 DDUI 前必须 `await` 同步；失败时保留本地缓存并显示桥接状态提示。
- Host 可达但没有 active 会话（新连接首次交互前）：显示空的「新对话」视图，不把上次
  连接的旧会话当作当前会话；旧会话仍可从列表 `resume`。
- `session.changed` 更新 active 并异步重新拉取 history；`text.done` / `text.failed`
  后也重新拉取。失败轮次的玩家输入由 Host 提供，Addon 仅保留一条本地终态通知。
- 数字 ID 只用于展示（`#<numeric_id>`）；会话身份始终使用完整 `conversation_id`。

## 测试

- 使用 Vitest；`tests/__mocks__/minecraft-server.ts` 提供 `world`、玩家和 DynamicProperty
  的轻量 mock。新增外部 API 调用时先扩 mock，而不是在测试里 `any` 绕过。
- bridge 测试覆盖：`host.ready` 绑定与重复触发、重连取消旧流、请求/响应归一化、
  `text.delta → text.done` 只完成一次、`text.failed` 不重复写历史、无 panel 时仍持久化。
- 动态 JS 能力测试覆盖：`execute` / `subscriptions` / `guards` / `lifecycle` / `timers`；
  准入夹具 `tests/fixtures/dynamic_js_guards.json` 与 Host Python 测试共用，规则文件
  `scripts/bridge/capabilities/eval/guards.rules.json` 是双端唯一来源。
- Host 侧对应测试：`tests/test_dynamic_js_{guards,gateway,tools,config}.py`。
- UI 测试覆盖：v1→v2 迁移、历史截断、token 统计去重、设置面板行为。
- 测试不连接真实 Minecraft 世界；真实行为属于实机 smoke。

## 构建

前端要求 Node.js 20+ 与 pnpm 9：

```bash
pnpm install
pnpm protocol:check     # 校验同 tag SDK TS 源
pnpm test               # vitest run
pnpm build              # protocol:check + just-scripts build
pnpm build:production
pnpm mcaddon:production
```

`local-deploy` 支持 `--watch`。发布时 Host、Python SDK wheel、产品 Addon 与它引用的 TS SDK
源必须来自同一发布版本；先验证 SDK 产物，再合并/发布 Host 和产品 Addon。自动化测试不等于
实机通过。
