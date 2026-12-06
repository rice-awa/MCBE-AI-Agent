# 设计：Agent 工具增强

## 总原则

- 工具只经 `ctx.deps` 访问世界；身份由 Host 绑定，模型参数里没有可自由选择的玩家名。
- 世界能力走 MCBEWS/2 `v2.request`；服务端原生命令走 `NativeCommandClient`。
- 结果统一为结构化 dict，不把 SDK 异常泄漏给模型。
- 命令策略在 Host 工具层执行，SDK 与 Addon 不做策略判断。
- 新增能力全部是增量模块；不改旧 `SnapshotGateway` 契约。

## 1. 契约（共享基座，由主代理先落地）

### 1.1 `services/agent/contracts.py` 新增

```python
class WorldQueryStatus(StrEnum):
    OK = "ok"
    UNAVAILABLE = "unavailable"
    NOT_EXECUTED = "not_executed"
    FAILED = "failed"
    UNKNOWN = "unknown"

@dataclass(frozen=True, slots=True)
class WorldQueryOutcome:
    status: WorldQueryStatus
    target: str
    data: dict[str, object] | None = None
    message: str = ""
    def as_tool_result(self) -> dict[str, object]: ...

class CommandExecutor(StrEnum):
    SERVER = "server"
    ADDON = "addon"

@dataclass(frozen=True, slots=True)
class CommandOutcome:
    status: WorldQueryStatus
    executor: CommandExecutor
    command: str
    output: str = ""
    success_count: int | None = None
    message: str = ""
    def as_tool_result(self) -> dict[str, object]: ...

class WorldGateway(Protocol):
    async def fetch_look_block(self, connection_id: UUID, player_name: str, *,
        max_distance: int, include_liquid_blocks: bool, include_passable_blocks: bool
    ) -> WorldQueryOutcome: ...
    async def fetch_inventory(self, connection_id: UUID, player_name: str) -> WorldQueryOutcome: ...
    async def find_entities(self, connection_id: UUID, player_name: str, *,
        entity_type: str, radius: int
    ) -> WorldQueryOutcome: ...
    async def run_command(self, connection_id: UUID, player_name: str, *,
        command: str, executor: CommandExecutor
    ) -> CommandOutcome: ...

class WorldBinding:  # 仿 SnapshotBinding，未绑定返回 UNAVAILABLE
    def bind(self, gateway: WorldGateway) -> None: ...
    # 四个转发方法

class WikiGateway(Protocol):
    async def search(self, query: str, *, limit: int) -> dict[str, object]: ...
    async def get_page(self, page_name: str, *, format: str, offset: int, max_chars: int) -> dict[str, object]: ...
```

Wiki 的返回直接是工具结果 dict（`status/message/data`），避免再造一层结果模型。

### 1.2 `services/agent/tools.py` 的 `AgentDeps`

```python
@dataclass(slots=True)
class AgentDeps:
    connection_id: UUID
    player_name: str
    snapshots: SnapshotGateway
    world: WorldGateway
    wiki: WikiGateway
```

`get_player_snapshot` 不变。

### 1.3 Host 适配器 `services/gateway/agent_gateway.py`

新增 `V2WorldGateway(bridge: V2Bridge, manager: ConnectionManager)`：

- `fetch_look_block` → `bridge.request(connection_id, "get_look_block", {...})`
- `fetch_inventory` → `"get_inventory_snapshot"`, params `{"target": player_name}`
- `find_entities` → `"find_entities"`, params `{"entity_type", "radius", "target": player_name}`
- `run_command`：
  - `SERVER`: `state = manager.get_connection(connection_id)`；`state.command_client.run(command)`；
    `statusCode == 0` → OK，否则 FAILED。
  - `ADDON`: `bridge.request(connection_id, "run_world_command", {"command", "player": player_name})`；
    解析 `result.ok` / `result.payload.{output,successCount}`。
- 错误映射：`RequestTimeoutError`/`RemoteCallError(TIMEOUT)` → UNKNOWN；
  `RequestClosedError`/`NegotiationError`/`UNSUPPORTED_METHOD`/无 connection → UNAVAILABLE；
  `ValueError`/`INVALID_PARAMS` → NOT_EXECUTED；其余 → FAILED。
- 服务端响应体字段：`response.body.get("statusCode")`，非 0 时用 `statusMessage` 作为 message。

### 1.4 装配

- `cli.py` 新增 `world_binding = WorldBinding()`，传给 `AgentApplication` 与 `HostGatewayServer`。
- `HostGatewayServer` 构造 `McbeServer` 后再建 `V2WorldGateway(self._v2, self._server.manager)` 并绑定。
- `AgentApplication.__init__` 增加 keyword-only `world: WorldGateway | None`、`wiki: WikiGateway | None`；
  `None` 时用不可用实现，测试无需联网。
- `AgentDeps` 构造注入 `world=self._world`、`wiki=self._wiki`。
- `AgentApplication.shutdown()` 若 wiki 有 `aclose()` 则关闭。

### 1.5 配置 `config/settings.py` + `config.example.json`

`AgentConfig` 新增：

```python
wiki_base_url: str = "https://mcwiki.rice-awa.top"
wiki_timeout_seconds: float = 10.0
wiki_max_chars: int = 8000
command_denylist: list[str] = Field(default_factory=lambda: list(DEFAULT_COMMAND_DENYLIST))
```

- `command_denylist` 统一小写；拒绝空白项。
- 默认列表沿用旧 SDK：`stop reload kick op deop execute script gamemode setblock fill clone
  function permission whitelist allowlist ban ban-ip pardon pardon-ip save save-all save-off
  save-on setmaxplayers alwaysday daylock difficulty gamerule tickingarea structure camera
  inputpermission transfer connect changesetting`。

## 2. 并行模块划分（子代理写入互不重叠的文件）

### 2.1 子任务 A：`run_command`

- 新增 `services/agent/command_policy.py`：`command_entrypoints()`、`find_denied_command()`。
- 新增 `services/agent/tools_command.py`：`run_command` 工具。
- 修改 `MCBE-AI-Agent-addon/scripts/bridge/sdk.ts`：导出 `handleRunWorldCommand`。
- 修改 `MCBE-AI-Agent-addon/scripts/bootstrap.ts`：删除 `run_world_command` 拒绝桩，
  注册 SDK handler。
- 测试：`tests/test_command_policy.py`、`tests/test_tool_run_command.py`、
  `MCBE-AI-Agent-addon/tests/bridge/runWorldCommand.test.ts`（若需要）。

### 2.2 子任务 B：Wiki

- 新增 `services/agent/wiki.py`：`HttpWikiGateway` + `UnavailableWikiGateway`。
- 新增 `services/agent/tools_wiki.py`：`wiki_search`、`wiki_get_page`。
- 测试：`tests/test_wiki_tools.py`（httpx MockTransport，不联网）。

Wiki API 形状（2026-12-06 实测）：

- `GET {base}/api/search?q=&limit=` → `{success, data:{results:[{title,url,snippet,namespace}]}}`
- `GET {base}/api/page/{quote(name)}?format=wikitext|markdown` →
  `{success, data:{page:{pageName,url,content,meta}}}`；失败 `{success:false, error:{code,message}}`
- `GET {base}/api/page/{quote(name)}/exists`（不暴露为模型工具）

`get_page` 返回 `title/url/total_chars/content/next_offset`；`offset` 超出范围时返回空内容
与 `next_offset=None`。

### 2.3 子任务 C：只读世界工具

- 新增 `services/agent/tools_world.py`：`get_look_block`、`get_inventory_snapshot`、`find_entities`。
- 从 `dev` 移植并适配：`MCBE-AI-Agent-addon/scripts/bridge/capabilities/getLookBlock.ts`、
  `findEntities.ts`；注册到 `bootstrap.ts`（方法名 `get_look_block`、`find_entities`）。
- 删除 `bootstrap.ts` 的 `get_inventory_snapshot` 拒绝桩（SDK 默认已注册）。
- 测试：`tests/test_tool_world_read.py`、`MCBE-AI-Agent-addon/tests/bridge/getLookBlock.test.ts`、
  `findEntities.test.ts`（从 dev 移植）。

## 3. 工具行为

### `run_command`

```python
async def run_command(ctx, command: str, executor: Literal["server", "addon"] = "server") -> dict
```

- 去掉前导 `/`；空命令返回 `not_executed`。
- `executor="addon"` 时 Host 自动带 `player=ctx.deps.player_name`。
- 先查 denylist；命中返回 `{"ok": False, "status": "denied", "executor": ..., "message": ...}`。
- 返回 `CommandOutcome.as_tool_result()`。

### `wiki_search`

```python
async def wiki_search(ctx, query: str, limit: int = 5) -> dict
```

- `limit` 限制 1..20；空 query 返回 `not_executed`。
- 结果裁剪每条 snippet 到 200 字符。

### `wiki_get_page`

```python
async def wiki_get_page(ctx, page_name: str, format: str = "wikitext",
                        offset: int = 0, max_chars: int = 4000) -> dict
```

- `format` 只接受 `wikitext` / `markdown`；其他回退 `wikitext`。
- `max_chars` 限制 500..`settings.agent.wiki_max_chars`。
- 返回 `next_offset` 便于继续读取。

### 只读世界工具

```python
async def get_look_block(ctx, max_distance: int = 8,
                         include_liquid_blocks: bool = False,
                         include_passable_blocks: bool = False) -> dict
async def get_inventory_snapshot(ctx) -> dict
async def find_entities(ctx, entity_type: str, radius: int = 32) -> dict
```

- 不接受 `target`；Host 固定传 `ctx.deps.player_name`。
- `max_distance` 1..32；`radius` 1..128。

## 4. 集成（主代理在三个子任务完成后）

1. `services/agent/agent_core.py` 注册全部工具。
2. `prompts/system.md` 增加工具使用边界：世界状态先查工具；server 执行无玩家上下文；
   命令失败如实说明；Wiki 内容注明是外部资料。
3. `services/agent/__init__.py` 导出新契约（按需）。
4. 全量 `pytest`、Addon `pnpm test` / `pnpm build`。
5. 更新 `docs/dev/agent-tools-migration.md`、`README.md`、`.trellis/spec/backend/runtime-architecture.md`

## 5. 风险与回滚

- 服务端执行权限大且无审批：denylist 是唯一防线；配置可收紧为 allowlist（后续）。
- `get_look_block` / `find_entities` 依赖 Addon 升级；旧 Addon 返回
  `UNSUPPORTED_METHOD`，工具返回 `unavailable`，不影响其他工具。
- 回滚：删除 `tools_*.py` 注册并恢复 `bootstrap.ts` 拒绝桩即可；不改线协议。
