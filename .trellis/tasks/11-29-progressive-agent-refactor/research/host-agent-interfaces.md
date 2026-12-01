# Host / Agent / Addon 接口契约（MCBEWS/2 + 最小 Agent）

本文件是并行实现的共享契约。实现时以 SDK 0.3.1 公开 API 为准，不改 SDK 源码。

## 宿主业务方法（MCBEWS/2）

### Addon → Host（Host 在 `server.v2.registry` 注册）

| 方法 | params | 成功 result | 失败 result |
| --- | --- | --- | --- |
| `host.chat.submit` | `{player_name: str, conversation_id: str, message: str}` | `{ok: true, accepted: bool, reason: str, response_id: str|null}` | `{ok: false, error: {code, message}}` |
| `host.session.request` | `{player_name: str, action: str, conversation_id?: str, session_id?: str}` | `{ok: true, action: str, data: object}` | `{ok: false, action: str, error: {code, message}}` |

`action` ∈ `list/new/switch/save/restore/delete/clear/status/saved`。
`host.chat.submit` 立即返回：`accepted=true` 表示已受理（可能排队），
`accepted=false` 且 `reason=QUEUE_FULL/BUSY` 表示繁忙，`reason` 其他值表示拒绝。
LLM 运行在后台任务中，断线取消。

### Host → Addon（Addon 用 `registerCapability` 注册）

| 方法 | params | 说明 |
| --- | --- | --- |
| `get_player_snapshot` | `{target?: str}` | SDK 内置；`target` 为精确玩家名。 |
| `host.ready` | `{}` | Host 在 `READY_V2` 后 `notify`；Addon 在此绑定 endpoint 并打开 `host.events` 流。 |

产品 Addon 必须用拒绝型处理器 `replace: true` 覆盖 SDK 默认注册的
`run_world_command`（以及不需要的 `get_inventory_snapshot`），避免写世界能力暴露。

### Host 生产的流（Addon 用 `client.stream("host.events", {})` 订阅）

Host 在 `server.v2.streams.register("host.events", handler)` 注册。Addon 每条连接打开
一次流，面板关闭后仍消费并写历史。Item 形状：

```json
{"type":"text.delta","player_name":"...","conversation_id":"...","response_id":"...","text":"..."}
{"type":"text.done","player_name":"...","conversation_id":"...","response_id":"...","text":"...","usage":{"i":0,"o":0}}
{"type":"text.failed","player_name":"...","conversation_id":"...","response_id":"...","code":"...","message":"..."}
{"type":"tool.status","player_name":"...","conversation_id":"...","response_id":"...","tool_name":"get_player_snapshot","state":"started|completed|failed","detail":null}
{"type":"session.changed","player_name":"...","conversation_id":"...","data":{}}
{"type":"notice","level":"info|warning|error","message":"...","player_name":"..."}
```

`text.done` 只发一次，usage 只结算一次；`text.delta` 是增量，Addon 负责合并。

## Python 内部契约

```python
# services/agent/events.py（已存在）
AgentEvent = TextDelta | ToolStatus | RunCompleted | RunFailed
EventSink = Callable[[AgentEvent], Awaitable[None]]
SubmitResult(accepted, reason, response_id)
SessionResult(ok, action, data, error_code, error_message)

# services/agent/contracts.py（已存在）
SnapshotStatus = OK | UNAVAILABLE | NOT_EXECUTED | FAILED | UNKNOWN
PlayerSnapshotOutcome(status, target, data, message)
SnapshotGateway.fetch_player_snapshot(connection_id, player_name) -> PlayerSnapshotOutcome
```

### AgentApplication（Agent 轨道实现）

```python
class AgentApplication:
    def __init__(self, settings: Settings, snapshots: SnapshotGateway) -> None: ...
    async def start(self) -> None: ...
    async def shutdown(self) -> None: ...

    def submit(
        self, *,
        connection_id: UUID,
        player_name: str,
        conversation_id: str | None,
        text: str,
        sink: EventSink,
        provider_name: str | None = None,
        context_enabled: bool = True,
    ) -> SubmitResult: ...

    async def cancel_connection(self, connection_id: UUID) -> None: ...
    async def cancel_player(self, connection_id: UUID, player_name: str) -> None: ...

    async def session(
        self, *,
        connection_id: UUID,
        player_name: str,
        action: str,
        conversation_id: str | None = None,
        session_id: str | None = None,
    ) -> SessionResult: ...

    def active_conversation(self, connection_id: UUID, player_name: str) -> str: ...
```

历史按 `(connection_id, player_name, conversation_id)` 运行时隔离；磁盘新路径
`settings.storage.conversations_dir`（默认 `data/conversations_v2`），旧 history 不读。
同一玩家串行，同一连接不同玩家可并行；断线取消进行中的运行，旧结果不得写回。

### 宿主依赖 Agent 的方式

`HostGatewayServer(broker 删除)` 构造 `AgentApplication` 并注入一个
`SnapshotGateway`（通过 `server.v2.request(connection_id, "get_player_snapshot", ...)`）。

Gateway 只调用 `AgentApplication.submit / session / cancel_connection`；Agent 不导入
SDK DTO、DDUI 类型或分片逻辑。

## 身份

业务玩家身份来自原生事件 `event.sender` 或受信 Addon 传入的 `player_name`；
`MCBEWS_BRIDGE`、epoch、metadata 只是传输信息，不是玩家认证。
连接级 `#登录` 仍保留；`dev_mode` 自动认证。
