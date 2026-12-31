# Addon 与 MCBEWS/2 协议

## 权威协议

运行时只使用 **MCBEWS/2**（`mcbews:negotiate_v2` / `mcbews:packet_v2` / `stream/1`）。
编解码、协商、请求关联、流分片和重组全部由 `mcbe-ws-sdk` 拥有；产品 Addon 直接引用同一
发布 tag 的 `mcbe-ws-sdk/addon/scripts/**` 源：

```ts
// scripts/bridge/sdk.ts
export {
  activateBridge, getV2Endpoint, registerBridgeRouter,
  registerCapability, registerV2Stream, unregisterCapability,
} from "../../../mcbe-ws-sdk/addon/scripts/bridge/router";
export { startAddon } from "../../../mcbe-ws-sdk/addon/scripts/bootstrap";
```

- 不要在 Addon 里重新声明 `mcbews:*` 字符串、编解码或分片逻辑。
- 不要引入 MCBEWS/1 路由、旧 `MCBEAI|*` 前缀或 `mcbeai:*` 运行时兼容分支。
- `AGENT_UI_STATE_PROPERTY_KEY = "mcbeai:ui_state"` 只是旧世界的 DynamicProperty 存储键，
  不属于线协议；DDUI persistence 版本是独立的 `2`，不要与协议版本混称。
- `pnpm protocol:check`（`scripts/check-sdk.mjs`）只校验同 tag SDK 源存在且导出可用，
  不同步协议资产。

## 准入与就绪

1. 连接必须完成协商进入 `READY_V2` 后才执行任何业务方法。
2. Host 在 `on_connected` 后 best-effort 发送 `host.ready` notify。
3. Addon 的 `host.ready` handler 调用 `bind(context.client)` 保存当前 endpoint client，
   然后 `openEvents(handleHostEvent, onClose)` 打开唯一的 `host.events` 订阅。
4. 未收到 `host.ready` 或 stream 关闭后，`hostClient` 进入未就绪状态，UI 显示
   `disconnected`；重连时 Host 会再次发 `host.ready`，Addon 重新绑定并重开流。

不要在旧请求上重放或补发业务调用；重连后只恢复订阅。

## 宿主业务方法

| 方法 | 方向 | 说明 |
|---|---|---|
| `host.ready` | Host → Addon（notify） | 提供 endpoint client；Addon 绑定并开流 |
| `host.chat.submit` | Addon → Host（request） | 提交一轮聊天，立即返回 |
| `host.session.request` | Addon → Host（request） | 会话管理 |
| `host.events` | Addon → Host（stream） | 连接级事件流 |
| `get_player_snapshot` | Host → Addon（request） | SDK 默认只读快照能力 |

### host.chat.submit

请求：

```json
{
  "player_name": "Steve",
  "conversation_id": "c-1a2b3c4d",
  "message": "你好"
}
```

`conversation_id` 只是建议值，可省略；Host 始终使用本连接的 active 会话（为空则先
`ensure_session`），客户端不能通过它劫持别人的会话。不要发送 `"default"` 占位。

响应：

```json
{
  "ok": true,
  "accepted": true,
  "reason": "ACCEPTED",
  "response_id": "uuid"
}
```

- 已受理但未入队（如 `BUSY`、队列满）时返回 `ok: true` + `accepted: false` + 稳定
  `reason`；这是业务拒绝，不是传输失败。
- 传输/参数/认证失败时返回 `ok: false`，`reason` 为稳定 code（如 `UNAUTHORIZED`、
  `INVALID_PARAMS`、`UNKNOWN_PROVIDER`），可选 `error: {code, message}`。
- Host 只入队，真正的文本通过 `host.events` 到达。

### host.session.request

请求字段：`player_name`（必填）、`action`、可选 `conversation_id`。
`action` 只支持 `list` / `new` / `clear` / `resume` / `history`；`switch`、`save`、
`restore`、`delete`、`status`、`saved`、`session_id` 已删除。

- `list` → `data: {active_conversation_id, conversations: [{id, conversation_id,
  numeric_id, short_id, title, message_count, is_active, updated_at}]}`。
- `new` / `clear` → 创建并切换到新的空会话，`data` 至少含 `conversation_id`、
  `numeric_id`、`title`；旧会话保留。
- `resume` → 接受完整 `conversation_id` 或数字 ID，切换到该会话。
- `history` → `data: {conversation_id, numeric_id, title, messages: [{role:
  "user"|"assistant", content, created_at}]}`；按时间升序、纯文本、最多最近 20 轮；
  空会话返回 `ok: true` + `messages: []`。

```json
{
  "ok": true,
  "action": "history",
  "data": { "conversation_id": "c-1a2b3c4d", "numeric_id": 2, "title": "你好", "messages": [] }
}
```

失败：`ok: false`，`error: {code, message}`，code 稳定（如 `NOT_FOUND`）。

## host.events 事件

所有事件都是 JSON 对象，`type` 区分种类。共同身份字段：`player_name`、
`conversation_id`、`response_id`（`notice` / `session.changed` 可省略部分字段）。

| type | 关键字段 | 说明 |
|---|---|---|
| `text.delta` | `text` | 流式增量；Addon 累加并刷新预览 |
| `text.done` | `text`（完整文本）、`usage: {i,o}` | 终止事件；Host **先追加 JSONL 再发送**，Addon 收到后回拉 `history` |
| `text.failed` | `code`、`message` | 终止事件；按 `message` 写一条本地 system 行；Host history 保留玩家原文 |
| `tool.status` | `tool_name`、`state`（`started`/`completed`/`failed`） | 工具执行进度 |
| `session.changed` | `player_name`、`conversation_id`、`numeric_id`、`title`、`data` | 会话切换；游戏内命令与 DDUI 请求都会发布 |
| `notice` | `message`、`level` | 服务端提示，直接发给玩家 |
| `heartbeat` | — | 空闲保活；Addon 忽略。MCBEWS/2 的流在 30s 内没有新 item 会以 `TIMEOUT` 关闭，Host 必须每 10s 至少发一项 |

接收端约束：

- `text.done` / `text.failed` 是终止事件；同一 `(player, conversation, response)` 只处理
  一次，迟到的 delta 不得复活已完成响应。
- `usage` 只从 `text.done` 读取，并只记一次。
- 流关闭时把所有活跃 UI 标记为 `disconnected`，但不丢弃已经写入的历史。空闲超时已由
  `heartbeat` 排除，因此关闭即代表 endpoint 或连接真正失效。
- `host.events` 是连接级流，玩家关闭面板后仍消费并写入该玩家的 DynamicProperty 历史。

## 能力面

产品能力面包括：

- SDK 默认的 `get_player_snapshot`；
- `host.ready`（内部就绪握手）；
- 管理员动态 JS 能力（默认关闭）：`eval_ping` / `eval_execute` / `eval_subscribe` /
  `eval_unsubscribe` / `eval_registry` / `eval_cancel`。全部返回能力信封 `{ok, ...}`；
  协议层 `error` 只用于传输、校验或派发失败；
- 世界能力：`run_world_command`、`get_look_block`、`find_entities`、`get_world_identity`；
  `get_inventory_snapshot` 来自 SDK 默认注册，产品代码不覆盖。
- `get_world_identity` 读取存档动态属性 `mcbe_agent:world_id`：已有合法 UUIDv4 只读复用
  （`source: "existing"`）；缺失时初始化并在同一同步调用内回读严格相等才返回成功
  （`source: "created"`）。世界未就绪、读写异常、非法值或回读不一致返回
  `WORLD_ID_UNAVAILABLE` 并带 `stage`（`not_ready` / `read_failed` / `invalid_value` /
  `write_failed` / `readback_mismatch`），不覆盖原值、不返回新 ID。

`host.command.request` 是 Addon → Host 的反向方法：`ctx.cmd` 把玩家名与命令发给 Host，
由 `services/gateway/business.py` 校验连接归属、认证、管理员与 `command_denylist` 后调用
`WorldGateway`。Addon 不自行过滤命令。

新增能力必须同时更新 Host 调用点、Agent 工具契约、拒绝列表和测试。写入世界或高权限能力
必须先设计审批、超时、失败与回退语义，再解除拒绝桩；动态 JS 是默认关闭的管理员例外。

## 错误语义

- 请求超时 → `TIMEOUT`；请求关闭/取消 → `CONNECTION_CLOSED`；未就绪 →
  `BRIDGE_NOT_READY`；其他 → `REQUEST_FAILED`。
- `get_player_snapshot` 的 Host 侧映射把 `UNKNOWN`（超时、结果未知）与
  `UNAVAILABLE`（未就绪/不支持）、`FAILED`（明确失败）分开；Addon 不应把失败当作空快照。
- 错误消息面向玩家时要简短可行动，不泄露内部堆栈或凭据。

## 超时分层与列表编码

- `eval_execute` 的 `SYNTAX_ERROR` 是业务回执，保留 `result.error.code` 和 `message`。
  `finalizeResult` 在补齐耗时后按 JSON 字节预算裁剪，先丢可选详情，不丢错误码。
  测试既要覆盖 `return >= 3`，也要用 SDK `encode` 验证超长错误和结果。
- 比较符可能同时出现在下行脚本和上行 `value_preview`、错误原文中。由 SDK 在分片前
  对两端统一转义；不要替换业务文本。下行状态码全为 0 时，仍需核对 `tell` 是否成功。
  若收到 `HANDLER_FAILED` 且消息为 `tell CommandError: …`，记录已收到错误回执，
  不据此判断脚本未执行，也不自动重放。
- 动态 JS 的等待由 Host 网关截止（`services/gateway/dynamic_code.py` 的
  `DEADLINE_SECONDS`）负责：到期先发一次定向 `eval_cancel`，再返回 `UNKNOWN/TIMEOUT`。
  `V2Bridge.timeout_seconds` 必须比它多出一次取消往返（`CANCEL_MARGIN_SECONDS`），
  SDK 超时只做兜底，不能先于网关触发。
  同一次请求的 SDK 超时若与首个取消重叠，先等待该取消回执。只有明确未命中时才用
  SDK 线 ID 和原执行 ID 补发取消；命中后不再取消，永不重放执行。
- 同一 `V2Bridge` 上的快照/世界查询/命令调用另带 5s 自有截止
  （`services/gateway/agent_gateway.py` 的 `_bounded_request`），不要因为它们共享
  桥接超时而让失败等待变长。
- Addon 返回的能力信封会被 MCBEWS/2 `encode()` 校验：`undefined` 自有属性直接判
  `INVALID_MESSAGE`，而 `JSON.stringify` 丢弃 undefined 的行为在此之前不生效。列表类响应
  必须显式投影字段，可选值缺失时省略，保留有效 `0`/`false`/契约允许的 `null`；不要把
  存储记录原样展开再用 `code: undefined` 隐藏字段。
- 订阅 handler 通过 per-subscription `system` 视图获得 `runInterval` / `runTimeout` /
  `runJob` 跟踪；取消后的调度调用返回 0 且不再注册，避免迟到回调重新派生循环。
- 个人订阅的 `beforeEvents.entityItemPickup`、`afterEvents.entityItemPickup` 和
  `afterEvents.entityItemDrop` 都用 `event.entity` 核对玩家类型与本人姓名。不能借用
  `source` 或仅凭同名实体派发。来源缺失或读取抛错时只记过滤，before 取消仍须同步。
  世界部署不套用此过滤。回归：每种 after 信号依次传本人、他人、非玩家和缺失来源，
  `hits/filtered/successes/failures` 必须为 `4/3/1/0`，副作用仅一次。

## 真实 MCBE smoke

自动化测试不等于实机通过。发布前至少验证：`READY_V2` 后业务才执行、共享连接下两名玩家、
CJK+emoji 文本流、`get_player_snapshot` 往返、断线重连重新绑定且不重放、旧 Addon/无 Addon
被拒绝。未验证项必须如实标注"未实机验证"。

参考测试：[`tests/bridge/bootstrap.test.ts`](../../../MCBE-AI-Agent-addon/tests/bridge/bootstrap.test.ts)、
[`tests/bridge/host-client.test.ts`](../../../MCBE-AI-Agent-addon/tests/bridge/host-client.test.ts)、
[`tests/bridge/host-sync.test.ts`](../../../MCBE-AI-Agent-addon/tests/bridge/host-sync.test.ts)。
