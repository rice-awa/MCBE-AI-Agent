# 运行时架构与异步边界

## 主链路

```text
Minecraft /wsserver（原生聊天或 DDUI）
  → mcbe-ws-sdk McbeServer（MCBEWS/2：negotiate_v2 / packet_v2 / stream/1）
  → services/gateway/hook.py（五个连接钩子）
  → HostCommandHandlers（游戏内命令）或 HostBusiness（host.* 业务方法）
  → AgentApplication.submit(...)（只入队，立即返回 SubmitResult）
  → 每玩家串行队列 → run_agent(...)（Pydantic AI run_stream_events）
  → EventSink（TextDelta / ToolStatus / RunCompleted / RunFailed）
  → services/gateway/delivery.py（合并增量、按句/长度刷新）
  → McbeOutboundDelivery / tellraw + host.events 流
```

`services/gateway/server.py` 是组装点：创建 SDK settings、`V2Bridge`、命令注册表、
`HostSessionStore`、`EventBusRegistry`、`V2SnapshotGateway`、Hook、Sink 和 `HostBusiness`，
然后启动 `McbeServer` 生命周期。新增组件应接入已有组装点，不要在业务模块中另起一套
WebSocket 服务。

## 钩子与业务方法

- `HostConnectionHook` 实现 `on_connected` / `on_disconnected` / `on_player_message` /
  `on_command_response` / `on_error`。钩子内不得等待 LLM 或桥 RTT；耗时工作交给
  `AgentApplication.submit`（入队）或 `asyncio.create_task` 启动的受控后台任务。
- `HostBusiness` 注册三个 MCBEWS/2 业务入口：
  `host.chat.submit`、`host.session.request`（能力请求）与 `host.events`（stream/1）。
  处理器只做身份校验、参数校验与入队，绝不 await 模型。
- `on_disconnected` 取消该连接的 Agent 任务、关闭事件总线并移除会话；停止时还要取消
  后台任务并等待清理完成。

## AgentApplication 契约

`services/agent/application.py` 的 `AgentApplication` 是 Gateway 与 Agent 的唯一边界：

- `submit(connection_id, player_name, text, sink, provider_name=None)` 返回
  `SubmitResult`（`ok` / `busy` / `rejected(reason)`）。它只入队；同一玩家串行，不同玩家
  可并发。上下文始终开启，没有 `context_enabled` 参数。
- `ensure_session(connection_id, player_name)` 在第一次交互时创建新会话，返回
  `conversation_id`；新连接不继承旧会话，`active_conversation_id` 初始为 `None`。
- 每次会话切换分配 generation token。切换/清除对话、取消或断线后，旧任务的结果会被丢弃，
  不能写回新对话。
- 运行结果通过 `EventSink` 推送 `TextDelta` / `ToolStatus` / `RunCompleted` / `RunFailed`。
- `session(...)` 只处理 `list` / `new` / `clear` / `resume` / `history`，返回
  `SessionResult`；`resume` 接受完整 conversation id 或数字 ID。`save` / `restore` /
  `delete` / `status` / `saved` / `switch` 已删除。
- 成功轮次先追加 JSONL，再发 `text.done`；失败/超时/取消不追加。
- `cancel_connection` / `cancel_player` / `active_conversation` / `shutdown` 管理生命周期，
  并按连接+玩家清理 active 会话。
- `start()` 在监听前解析 `skills/`（失败即部署错误）并逐个有界探测 `agent.mcp.servers`；
  探测失败的 server 只记 warning 并跳过。之后用存活的 MCP toolsets 与 `Skills` capability
  重建 Agent；`__init__` 构造的 Agent 不含 MCP/Skill，离线测试与未 start 路径不联网。

## Agent 运行契约

`services/agent/agent_core.py`：

- `build_agent(settings, *, instructions, tools)` 构造 `Agent[AgentDeps, str]`：instructions、
  工具集合（来自 `ToolManager.functions()`）、重试次数；instructions 由
  `services/agent/prompts.py` 在启动时从 `agent.system_prompt_file` 指定的单个文件加载一次，
  `AgentApplication` 再把管理器的"本次未启用"说明（如果有）拼到同一字符串后面，Agent 构造与
  上下文裁剪共用这一份文本。工具定义在 `services/agent/tools/` 包内，由 `TOOL_REGISTRY`
  登记，新增工具沿用相同契约（宿主绑定身份、结构化结果、区分失败与结果未知）。
- `run_agent(...)` 使用 `agent.run_stream_events(...)`，每次运行创建独立的 `UsageLimits`。
  只有最终 `AgentRunResultEvent` 算成功；取消、超时、usage limit 和异常分别映射到明确的
  `RunOutcome` 终止状态，不得伪造成成功。`agent.show_thinking` 开启时思考增量映射为
  `ThinkingDelta`，只交给 Gateway 的游戏内 tellraw，不发布 DDUI 事件。
- 上下文在运行前由 `services/agent/context.py` 的 `trim_history` 按整轮裁剪：保留
  tool-call/result 配对，至少保留最新一轮；预算 =
  `context_window - context_output_reserve_tokens - instructions`。启用
  `agent.compaction`（默认开启）时，历史超过阈值先由 `services/agent/compaction.py`
  把最旧整轮摘要成一条 `CompactionPart` 消息，并按 `keep_tokens` 保留逐字尾部；阈值取
  `trigger_tokens` / `trigger_ratio` / 预算三者之一并与预算取 `min`。摘要失败 / 超时时
  只在内存内用 `trim_history` 做一次紧急裁剪，不落盘，不改变本轮终态；关闭压缩时历史
  原样送入模型。

## SDK 适配边界

`mcbe-ws-sdk` 拥有 WebSocket 生命周期、MCBEWS/2 编解码、协商、流分片和 delivery。宿主
只在 `services/gateway/` 实现业务适配。

- 长文本发送统一经过 `services/gateway/delivery.py` 或 SDK `McbeOutboundDelivery`。
- 不在调用点重新计算 `commandLine` 字节预算，不复制 tellraw / scriptevent 分片逻辑。
- `command_line_byte_budget=461` 是 empirical 兼容预算，不是官方上限。
- 不直接修改安装的 SDK 源码；SDK 契约不足时在独立 SDK 仓库形成变更并发布，再升级主仓库依赖。

## 世界工具链路

`get_player_snapshot` 由 Addon 以 `registerCapability` 注册，Host 通过
`V2SnapshotGateway` 调用 `server.v2.request(...)`。`get_look_block`、
`get_inventory_snapshot`、`find_entities` 与 `run_world_command` 由
`V2WorldGateway` 调用；其中服务端命令走 `ConnectionState.command_client`，Addon
命令走 `server.v2.request("run_world_command", ...)`。结果必须区分
`ok` / `unavailable` / `not_executed` / `failed` / `unknown` 等状态，并原样交给模型，
不要预格式化成聊天文本。

命令策略在宿主工具层执行：`services/agent/command_policy.py` 读取
`agent.command_denylist`，命中时不发送请求。SDK 与 Addon 不做命令过滤。

## 工作区文件工具链路

工作区关闭（默认）时 `AgentApplication` 不构造任何工作区对象。启用时：

- `services/agent/workspace.py` 构造 Harness `FileSystem` capability 与
  `WorkspaceAccessCapability`，并解析世界级单根目录；`AgentApplication.start()` 创建目录。
- 每次 `run_agent` 通过 `workspace=LocalWorkspaceBackend(root)` 挂载同一个根目录；文件路径
  规范化、越界拒绝、只读模式与体积上限全部由 Harness 负责，宿主不自造第二套路径校验。
- `WorkspaceAccessCapability.get_wrapper_toolset` 包装本次运行已组装的工具集：
  `get_tools` 对非管理员隐藏文件工具与三个锁工具；`call_tool` 对 `write_file` /
  `edit_file` / `create_directory` 要求 `AgentDeps.workspace_lock` 由当前玩家持有，否则抛
  `ToolFailed`。读类工具不加锁。
- `AgentDeps.is_admin` 由 `services/gateway/auth.py:is_admin` 在每轮组装时计算；
  `workspace_lock` 由 `AgentApplication` 持有并在 `cancel_player` / `cancel_connection` /
  `shutdown` 释放（只释放该玩家自己的锁）。

## 工作区导出链路

`export_workspace` 只从 `AgentDeps.export_service` 取 `WorkspaceExporter`；开关关闭时服务为
`None`，工具也已被强制禁用（fail closed）。启用时：

- `services/agent/export/service.py` 依次执行开关、管理员、mode、entry 与写锁门禁；非管理员
  在触碰文件系统前返回 `NOT_ADMIN`，锁被其他玩家持有时立即 `BUSY`。
- 编译由 `compiler.py` 调用 esbuild（不经 shell），产物落到
  `<workspace>/build/<compile_hash>/main.js`；同一源码集合再次导出直接复用缓存。找不到
  esbuild 时 `runtime` 返回 `ESBUILD_MISSING` 且不产出目录，`dev` 照常导出源码并写
  `compile.status="unavailable"`。
- `runtime_pack.py` / `dev_project.py` 在 `<output_dir>/<server_id>/.tmp-*` 内组装 payload，
  校验 manifest 与体积后一次 `rename` 成最终目录；失败删除临时目录，调用方看不到半成品。
- 产物 `payload/<pack_name>/scripts/main.js` 与编译缓存字节相同；manifest 的 header 与 module
  uuid 每次新生成 v4，`min_engine_version` 与依赖版本来自模板 `compat.json`。
- 审计由 `audit.py` 写入 `agent.dynamic_js.audit_file`（`kind: "export"`），失败只记 warning，
  不改变导出结果。

## 动态 JS 链路

`execute_js` / `subscribe_js` / `unsubscribe_js` / `list_js_subscriptions` 从
`AgentDeps.dynamic_js` 取 `DynamicCodeGateway`。生产实现
`services/gateway/dynamic_code.py::V2DynamicCodeGateway` 先做开关、管理员、体积与 guards
门禁，再由 `server.v2.request` 调用 `eval_execute` / `eval_subscribe` /
`eval_unsubscribe` / `eval_registry`。拒绝路径不产生请求；超时返回 `UNKNOWN`，连接/协商
失败返回 `UNAVAILABLE`。Addon 的 `ctx.cmd` 走反向方法 `host.command.request`，在
`HostBusiness` 内复用认证、管理员判定、denylist 与 `WorldGateway`。

参考实现：[`services/gateway/server.py`](../../../services/gateway/server.py)、
[`services/gateway/business.py`](../../../services/gateway/business.py)、
[`services/agent/application.py`](../../../services/agent/application.py)、
[`services/agent/agent_core.py`](../../../services/agent/agent_core.py)。
