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

## 游戏内命令

### 范围与入口

只有 `READY_V2` 后的原生玩家消息走文字路由。SDK 按整词匹配首词，
`HostConnectionHook.on_player_message(state, player_event, parsed)` 以 `state.id` 和
`player_event.sender` 分派。DDUI 的 `host.session.request` 直接传结构化动作，仍支持
`clear` 和 `history`，不拼装聊天命令。

### 声明与签名

在 [build_commands](../../../services/gateway/commands/__init__.py) 中为每个动作声明一次路径、
说明、访问条件、回调、参数与可选简写。例如：

```python
Command("#model use", "切换模型实例", Access.MODEL, handlers.use_model, Arguments.MODEL, "#use")
```

`Commands` 从同一组定义生成 SDK 首词索引与可见帮助。重复路径、叶子又做父路径、
简写冲突、缺访问条件或回调时在启动阶段报错。共享组名合法。

### 授权与结果

仅 `#login` 公开；登录态由 `ensure_authenticated` 恢复，`PermissionService` 按发送者与当前存档判定节点。`#perms` 仅允许 `auth.admins` 成员使用。
帮助和执行均调用 `Access.allows`，不把帮助可见性当作授权。命令回复经 SDK delivery
分片给本人。原生 `new` / `resume` 与 DDUI `new` / `clear` / `resume` 成功时各发一次
`session.changed`；查询和失败不发。停止调用 `request_stop`，不清会话。

### 输入与错误

| 输入 | 唯一结果 |
| --- | --- |
| `#login abc@ai123` | 完整密码只交认证。原生聊天和 DDUI 聊天误贴登录凭据均不提交模型 |
| `@ai #new 怎么用`、`#stop @ai` | 只聊天；移除首个提及，再剥离开头的独立 `AI` |
| `#news`、`AI你好` | 普通消息，仍尝试恢复 JWT |
| `#resume 0`、`#session clear`、`#new 多余` | 只提示用法，不变更会话 |
| `#broadcast global reset`、`#broadcast world reset` 或姓名引号不配对 | 拒绝；不得改写当前世界策略，普通玩家看不到管理用法 |

### 成功、默认与失败示例

`#use list` 选择原名为 `list` 的实例；`#models` 仅列出实例与当前项。实例名大小写不符
时保留原选择。已受理的请求保留原实例与广播策略。若非默认实例失权，停止后续模型请求并私发错误，新输入清除失效选择。

### 验证

`test_gateway_commands.py` 验证完整写法与简写命中同一声明、参数和冲突；
`test_gateway_v2.py` 经 SDK 匹配与钩子核对双玩家、登录、会话事件和帮助分片；
`test_stop_command.py`、`test_broadcast.py` 分别核对取消终态和按世界实时广播与私聊边界。

### 避免二次分派

不要把 `#resume 2` 改写成聊天再投回钩子，也不要在处理函数里解析别名。
两种拼写直接调用同一回调，文字入口只接受本人正整数编号，结构化请求仍可传完整会话 ID。

## AgentApplication 契约

`services/agent/application.py` 的 `AgentApplication` 是 Gateway 与 Agent 的唯一边界：

- `submit(connection_id, player_name, text, sink, provider_name=None)` 返回
  `SubmitResult`（`ok` / `busy` / `rejected(reason)`）。它只入队；同一玩家串行，不同玩家
  可并发。上下文始终开启，没有 `context_enabled` 参数。
- `ensure_session(connection_id, player_name)` 在第一次交互时创建新会话，返回
  `conversation_id`；新连接不继承旧会话，`active_conversation_id` 初始为 `None`。
- 每次会话切换分配 generation token。切换/清除对话、取消或断线后，旧任务只在原会话保存中断轨迹，
  不能写回新对话。
- 运行结果通过 `EventSink` 推送 `TextDelta` / `ToolStatus` / `RunCompleted` / `RunFailed`。
- `session(...)` 只处理 `list` / `new` / `clear` / `resume` / `history`，返回
  `SessionResult`；`resume` 接受完整 conversation id 或数字 ID。`save` / `restore` /
  `delete` / `status` / `saved` / `switch` 已删除。
- 成功轮次先追加 JSONL，再用 `RunCompleted.text` 发 `text.done`。不能把中途改口前的
  `text.delta` 拼进最终答复。失败/超时/取消以独立终态追加有效轨迹，不发成功事件。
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

### 长程预算与轮内控制

`services/agent/budgets.py` 的 `RunBudget` 是唯一在轮内同时能看到用量、剩余上下文和工具
结果的 capability；`run_agent` 每轮挂载独立的预算对象。四层预算互相独立：

| 层 | 配置 | 默认 | 落点 |
|---|---|---|---|
| 模型首个事件和网络等待 | `provider.timeout` → `agent.request_timeout` | 300 秒 | 流式请求的 `ModelSettings.first_event_timeout` 和 `timeout` |
| 模型流空闲 | `agent.idle_timeout` | 300 秒 | `RunBudget.wrap_run_event_stream` 仅在出流后等待后续事件时计时 |
| 单工具执行 | 调用级 `timeout_seconds` → `agent.tool_timeout` | 120 秒 | `ToolTimeout` 为每次异步工具调用单独计时 |
| 用量 | `agent.request_limit` / `agent.tool_calls_limit` | 300 / 1000 | 每轮新建 `UsageLimits` |

- 不给 `run_stream_events` 设置总时限，也不把非流式探测或摘要的 `ModelSettings.request_timeout`
  带入聊天。后者会限制整条流，连消费耗时都计入。首个事件后，文本、思考与工具参数增量
  刷新空闲时限；工具执行、下一次模型请求与宿主交付不计入本次模型流空闲。
- `timeout_seconds` 是可选的模型调用参数，省略或传 `null` 时使用配置值。只扩展可计时工具的定义副本，
  在原参数校验及工具执行前分离该字段，保留审计中的原始调用。已有同名参数的工具保留原义。
- `ToolTimeout` 的工具集包在 `ProgressGuard` 内层，等待派发锁和保存回执不占执行预算。
  本地工作区写文件、建目录和 `todo(update)` 不施加该期限。取消等待不能取消写线程，
  若提前释放锁，下一次修改可能与未完成的写入交错。
- `RunBudget.before_model_request` 更新失败计数，紧随其后的 `SystemReminders` 通过
  `budget.reminder` 将预算警告与回合提醒合并为一个 request-scoped 的 `<system-reminder>` 块。
  任一用量上限用到 80%，或同一工具连续 5 次相同失败时触发警告。提醒只对本次模型请求
  可见，持久化前剔除，不写 JSONL。为什么：预算
  耗尽的收尾不能依赖"再请求一次模型"，但模型必须提前知道该收尾。违反：写进历史会在后续
  轮次重复注入；把收尾说明放到终态之后则玩家永远看不到。
- 轮内压缩也在 `before_model_request` 中做，且要求本轮已经有至少一次请求
  （`ctx.usage.requests`），阈值与轮前压缩共用 `resolve_threshold` / `compact_request`。
  为什么：一轮可能跨几十次请求，只在轮前压缩会让长轮撑爆窗口。违反：在工具调用与结果之间
  裁剪会留下没有配对结果的 `ToolCallPart`。
- 终态区分模型等待超时（`REQUEST_TIMEOUT`）、模型流停滞（`IDLE_TIMEOUT`）、其他未分类
  超时（`TIMEOUT`）与用量耗尽（`USAGE_LIMIT`）。用量还要按 `request_limit` / `tool_calls_limit`
  给出不同说明。单工具超时是失败回执，不是整轮终态。

## SDK 适配边界

`mcbe-ws-sdk` 拥有 WebSocket 生命周期、MCBEWS/2 编解码、协商、流分片和 delivery。宿主
只在 `services/gateway/` 实现业务适配。

- 长文本发送统一经过 `services/gateway/delivery.py` 或 SDK `McbeOutboundDelivery`。
- 不在调用点重新计算 `commandLine` 字节预算，不复制 tellraw / scriptevent 分片逻辑。
- `command_line_byte_budget=400` 是 empirical 兼容预算，不是官方上限。
- 不直接修改安装的 SDK 源码；SDK 契约不足时在独立 SDK 仓库形成变更并发布，再升级主仓库依赖。

## 世界工具链路

`get_player_snapshot` 由 Addon 以 `registerCapability` 注册，Host 通过
`V2SnapshotGateway` 调用 `server.v2.request(...)`。`get_look_block`、
`get_inventory_snapshot`、`find_entities` 与 `run_world_command` 由
`V2WorldGateway` 调用；其中服务端命令走 `ConnectionState.command_client`，Addon
命令走 `server.v2.request("run_world_command", ...)`。结果必须区分
`ok` / `unavailable` / `not_executed` / `failed` / `unknown` 等状态。`RunBudget` 仅在模型请求副本中精简：
世界查询以 `status` 为准；命令的普通成功/失败用 `ok`，其他状态保留原值，始终保留
已有的 `executor`、`command`、零计数与不同的输出。不从调用参数补造旧回执。

命令策略在宿主工具层执行：`services/agent/command_policy.py` 读取
`agent.command_denylist`，命中时不发送请求。SDK 与 Addon 不做命令过滤。

## 工作区文件工具链路

工作区关闭（默认）时 `AgentApplication` 不构造任何工作区对象。启用时：

- `WorkspaceManager` 复用 `AgentApplication._world_ids` 的身份，按世界延迟构造并缓存
  Agent、文件能力和导出器。缺少 `mcai.workspace` 或无有效世界身份时使用无工作区工具的 Agent。
- 每轮的草稿、读取版本都属于本次请求，不能挂在共享 Agent 或世界级工具对象上。旧文件必须先读，
  提交时按规范化路径校验全部基线。同一路径并发创建也须检查；冲突只返回 `ok=false`、
  `reason=FILE_CHANGED` 和相对 `path`。测试要交错两份草稿的读取与提交，不能只测顺序写入。
- 预检读取本轮草稿与已发布依赖。实际运行、导出和正常轮末成组提交，快照不得包含其他请求的草稿。
  编译、打包和调用模型都在临界区外。调用失败不回滚已发布源码，取消不能提前释放仍在写盘的文件。
- `AgentDeps.allows` 对轮初与当前能力的交集做组合判定。
  最后一个连接断开时移除世界缓存，保留磁盘工程和未发布的草稿。

## 工作区导出链路

`export_workspace` 只从 `AgentDeps.export_service` 取 `WorkspaceExporter`；开关关闭时服务为
`None`，工具也已被强制禁用（fail closed）。启用时：

- `services/agent/export/service.py` 检查开关、`mcai.workspace`、`mcai.workspace.export`、mode 和 entry。权限不足返回 `FORBIDDEN`，在最终目录发布前再次复核。
- 编译由 `compiler.py` 调用 esbuild（不经 shell），仅本次使用编译结果与入口依赖图。找不到
  esbuild 时 `runtime` 返回 `ESBUILD_MISSING` 且不产出目录，`dev` 照常导出源码并写
  `compile.status="unavailable"`。
- `runtime_pack.py` / `dev_project.py` 在 `<output_dir>/<server_id>/<world_id>/.tmp-*` 内组装 payload，
  校验 manifest 与体积后一次 `rename` 成最终目录；失败删除临时目录，调用方看不到半成品。
- `runtime` 将本次产物写入 `payload/behavior_packs/<pack_name>/scripts/main.js`；manifest
  的 header 与 module UUID 每次新生成 v4。引擎基线来自 `compat.json`，模块版本依次取
  工作区安装值、声明值和模板默认值。
- 审计由 `audit.py` 写入 `agent.dynamic_js.audit_file`（`kind: "export"`），失败只记 warning，
  不改变导出结果。

### 入口选择与独立构建

系统提示、Skill 目录与正文、工具说明和临时订阅回执按复用需求区分脚本：单次特效可用
`execute_js`；可反复触发的道具即使只有一个文件，也优先写入工作区。
独立试玩或导出以 `entry` 指定相对路径，只处理其依赖；接入整包再修改主入口。
新玩法优先显式 `run_workspace(lifecycle="persistent", deployment_id=…)`。保留省略生命周期时带 ID 为个人调度、无 ID 为临时执行的接口语义。更新整包沿用整包原作用域和 ID。导出提交本轮源码，不改配置入口，也不部署到游戏。
用 `test_agent_prompts.py` 核对本轮模型输入，用 `test_export_inputs.py` 核对两个模块在
一次整包更新后各初始化一次。离线模型按预设顺序调用工具不能证明真实模型会自主选对。

同一源码版本的 `run_workspace`、`export_workspace(mode="runtime")` 和 `dev` 重建须选中
相同的业务模块。比较键是「引用文件 + 模块说明符」，不是全局文件名。运行仍产出受限
IIFE，导出为 ESM；导出不依赖运行开关或 SAPI 语义检查结果。

| 输入 | 选择与验证 |
|---|---|
| `helper.js` 与 `helper.ts` 共存 | `./helper.js` 选 JS，`./helper` 优先 TS，显式 `./helper.ts` 仍选 TS。不能让 TS 的默认扩展名替换遮住实际 JS |
| 只有 `helper.ts` | 保留 `.js` → `.ts` 替换。再删除 TS 则报告相对路径和引用，不得改用旧产物 |
| 仅用于类型检查的依赖 | 从入口补齐声明引用、类型和数据；类型专用 UI 属于开发依赖，不是行为包运行模块 |
| 无本地类型解析器 | 源码救援必须提示未裁剪范围和未验证限制；不得把全树复制作为正常成功路径 |

同一路径既导入值又导入类型时，只用运行边比对 esbuild 的 metafile，不能让类型边覆盖
运行边。仅检查输入清单也不够：`package.json` 的 `sideEffects: false` 可能使已列入输入的
初始化模块不执行。三个目标均启用 esbuild 的 `ignoreAnnotations`，测试须实际观察初始化副作用。

回归见 `tests/test_export_inputs.py`。在真实编译器上执行三份产物比较标记，移动原世界目录后
再独立构建。无关的错误声明不得参与；不可仅比文件集合、编译哈希或成功状态。

## 动态 JS 链路

`execute_js` / `subscribe_js` / `unsubscribe_js` / `list_js_subscriptions` 从
`AgentDeps.dynamic_js` 取 `DynamicCodeGateway`。生产实现
`services/gateway/dynamic_code.py::V2DynamicCodeGateway` 先做开关、脚本动作权限、体积与 guards
门禁，再由 `server.v2.request` 调用 `eval_execute` / `eval_subscribe` /
`eval_unsubscribe` / `eval_registry`。拒绝路径不产生请求；超时返回 `UNKNOWN`，连接/协商
失败返回 `UNAVAILABLE`。Addon 的 `ctx.cmd` 走反向方法 `host.command.request`，在
`HostBusiness` 内复用认证、`mcai.script` 和 `mcai.command` 联合判定、denylist 与 `WorldGateway`。接收端也必须检查
`dynamic_js.enabled` 与 `allow_commands`；任一关闭都返回 `DISABLED`，不得调用世界。

### 工作区持久版本与容量

**适用范围**  同一世界的持久工作区工程。新对话通过世界列表找部署，无需读取历史日志。

**接口**  `eval_deployment_put(kind="workspace", entry?, compile_hash?, …)` 保存当前编译入口和产物标识。`eval_deployment_list` 报告这些字段与当前版本。模型用 `list_js_runtime(target="all" | "world" | "schedule")` 查看相应作用域的独立回执。

**数据契约**  `entry` 为工作区相对路径，`compile_hash` 沿用 `artifact_version`。`deployment_storage_bytes` 按活动快照正文的 UTF-8 字节计量，无存档时为 0；`storage_limit_bytes` 由 Addon 报告，`storage_remaining_bytes` 为两者之差，未扣停用预留。发布和启用时，`storage_required_bytes` 是替换同 ID 后整表含预留的大小，`storage_shortfall_bytes` 是超出上限的字节数（最小为 0）。停用与删除按实际写入量计算。单项 `storage_bytes` 是记录 JSON 大小；顶层是全部动态属性占用，不能代替部署占用。仅见 `storage_bytes=23508` 时余量未知。

**校验和错误**  无效发布元数据返回 `INVALID_PARAMS`。`STORAGE_BUDGET_EXCEEDED` 回执在 Gateway 和模型 `data` 中保留已报告的五项非负整数字节数。预检拒绝为 `not_started`、`persistent=false`，源码可已提交；提交拒绝为 `completed`、`side_effects=possible`。`STORAGE_STATE_UNKNOWN` 不得映射为未保存；切换成功后激活失败仍是 `persistent=true`。世界停用因超限失败时原任务仍在运行。列表部分失败保留另一作用域的实际回执。无法核对版本时 `source_changed=null`。

**使用场景**  `workspace_status()` 只查本地环境。指定 `entry` 时用当前草稿预检并对照获准查询的世界记录。单个匹配返回顶层比较结果，多条匹配按 ID 分别判断，旧记录缺元数据时不按名称猜测。

**验证**  `test_workspace_tools.py` 覆盖草稿版本和禁用世界查询。`test_dynamic_js_gateway.py` 对照原回执、列表与历史，`test_workspace_execution.py` 核对发布阶段和模型视图，`test_script_model_view.py` 核对部分失败与历史脱敏。分片读写与故障注入见 [Addon 存储规范](../addon/state-testing-and-build.md#世界部署快照)。

**易错点**  不要把版本号相同当成内容相同。只比较相同入口的编译产物，注释变化可能不改变产物。保留 `persistent` 和 `effect_verified` 的区分。

### 模型工具与执行权限

`ToolManager` 决定配置上限。每次请求按当前 `player_name` 的有效能力过滤动态 JS 工具，按同一轮的可读正文生成 Skill 目录；无正文则隐藏 `read_skill`。不要修改共享 Agent 的工具列表，也不要用可见性代替 Gateway 鉴权和拒绝审计。用 `test_agent_prompts.py` 的 `FunctionModel` 核对初始请求、按需工具和撤权后的实际名单，详见[脚本决策与工具展示](agent-tools.md#脚本决策与工具展示)。

模型调用 `disable_js_deployment(deployment_id, target)` 和 `delete_js_deployment(deployment_id, target)` 必须传 `schedule`（本人）或 `world`（世界事件或持久工程）。只有 Python 直调保留 `target="world"` 默认值。`test_dynamic_js_tools.py` 须同时验证模型漏参零下发和显式作用域只下发一次，不能只检查描述或 schema。

| 输入 | 必须发生在编译和下发之前的判断 |
| --- | --- |
| 世界事件或持久工程 ID | `[A-Za-z0-9_-]{1,128}`；`fireworks-1` 合法，`烟花` 返回 `INVALID_DEPLOYMENT_ID`。本人调度仍允许 `烟花` |
| `run_workspace(lifecycle="persistent")` 缺 ID | `DEPLOYMENT_ID_REQUIRED` |
| 持久工程 ID 合法但禁用 `put_js_deployment` | `PERSISTENCE_DISABLED` |

验证见 `test_dynamic_js_gateway.py`、`test_workspace_execution.py` 和 `test_progress.py`。经过 `ProgressGuard` 时也必须先校验，再预检一次；正常执行使用同一份产物。网关对非法世界 ID 写一条 `reject` 审计；工作区参数校验提前返回时仍记录 `not_sent` 并调用 `notify_execution("failed")`，沿用每轮去重。

订阅和退订记录 `key`，停用和删除记录作用域与 ID。核对个人调度回执时只去除 ID 首尾空白，不能用展示摘要把 `a  b` 认成 `a b`。只有无损记录的个人调度才写内部标志 `exact_schedule="1"`。脱敏改变过 ID 的记录和缺少标志的旧摘要都不能证明原 ID，查询列表后仍为 `unknown`。

### 传输、终态与发布关联

`DynamicCodeTransport.request` 负责一次 RPC、截止时间、原始回执和取消观察。Gateway
通过 `dynamic_receipts.interpret` 解释 SDK 异常和 Addon 信封，核实发布关联后再写审计。
`ScriptRegistry` 负责将回执归到具体发布并处理定向补查、换版和停用。
同名旧停用回执只按原世界、目标和 `stopped_execution_id` 核销，不能按部署名清掉新版。
退订后，`records_for` 仍只返回活动记录。原对话恢复或新一轮开始时，可按原执行 ID 补查
`eval_registry`：每批最多 4 条退订记录，每个实例最多查 2 次，显式列表不消耗次数。
只接收与终态实例匹配的 `stage=cleanup`，保留 `attempts`。普通旧故障、其他玩家或对话均不可见；
收到清理错误不恢复实例、不唤醒主动诊断。回归须模拟先退订、丢失通知、补查时仍在重试、再读到错误。
未决操作先查证，不能用新的成功回执替它确认。验证见 `test_dynamic_js_gateway.py`、
`test_script_feedback.py` 和 `test_script_replay.py`。

### 工作区准入与脚本回执

- Host `dynamic_js/loops.py` 和 Addon `eval/loops.ts` 对最终代码独立判断。每层计数循环体的
  进入次数乘以外层倍率再求和（16 × 13 计 224），上限 256。规则、分词器改动必须扩展
  `tests/fixtures/dynamic_js_guards.json` 并用两端运行；不能靠超时停止同步循环。
  内联 JS 顶层直接注册的 `ctx.every("key", 2, () => { ... })`、`ctx.after(2, () => { ... })`
  单次回调独立计量；任意高阶函数、嵌套调度仍不能推定次数。`tiles[i] = x` 和 `[i] = xs`
  分别写入元素和计数器，只有后者属于计数器改写。
- 仅完整、类型匹配且无损的对象或数组预览可转 `value`，不递归清洗业务字段。登记不是完成；
  超时保留 `data.execution_id`，工作区预检和运行截断分开。见 `tests/test_model_receipts.py`。

- `WorkspaceCode.checked(code, rules)` 仅在编译器对同一字符串、同一份未变预检报告和等值
  不可变规则完成准入时成立。只检查字符串子类或 `typecheck_status` 会把伪造的结果当作证明。
  规则变化必须重跑 Guards；缺失预检证明重走普通检查。开关、当前玩家权限、目标、大小及
  Addon 独立准入始终生效。本地拒绝不得派发或登记临时清理。见 `tests/test_workspace_admission.py`。
- `RunBudget.before_model_request` 在判断失败后只替换模型请求副本。无告警的
  `run_workspace(check_only=true)` 只需 `status=checked`、`code_bytes` 和未执行说明；
  保留有效警告和诊断截断。禁止从原工具结果删除进度、审计或历史消费者需要的字段。
  `NOT_FOUND` 的远端回执不等同于未发出，`partial` 与 `unknown` 均需核对实际效果；
  `persistent=true` 只证明已保存。列表截断时保留本人总数及过滤计数。
  用 `tests/test_script_model_view.py` 同时核对 FunctionModel 请求、步骤审计、进度和 JSONL 配对。

### 游戏刻调度

Addon 的 `MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/scheduler.ts` 是不依赖桥与宿主
全局的通用调度器；`timers.ts` 只负责 owner、generation 与登记生命周期。对模型暴露
`ctx.every(key, ticks, step)` / `ctx.after(ticks, step)` / `ctx.batch(key, items, step)` /
`ctx.stop(key)` / `ctx.status(key)`。

- 调度以游戏刻为单位，分别映射 `system.runInterval` / `system.runTimeout` / `system.runJob`；
  浏览器或 Node 计时器不得进入世界代码。为什么：tick 是宿主执行、独立导出包和实机里都成立
  的唯一时钟。违反：导出包离开宿主后计时器不存在，或与游戏刻漂移。
- 同 key 的新版本先注册成功再替换旧版；`step` 抛异常、返回 rejected Promise 或返回
  `{ok: false}` 都记为 `failed` 并停止，同一回调在前一次未完成时不重入。为什么：失败必须
  保留旧版或明确停止，不能出现两个循环写同一状态。违反：静默吞掉失败会让"已排程"被误当
  成"正在运行"。
- 每个 owner 最多 16 个定时器、全局最多 64 个；`ctx.after` 用内部序号，不占用稳定 key。
  违反：无界注册会把 tick 预算拖垮。
- `eval_execute` 仅凭本次关联的活动 `runtime` 确认新登记。只有历史 `schedules` 或
  `scheduled_count` 时不得宣称替换成功；仅监听器的实例查 `instances` 中的 `waiting_event`。
  `schedules` 中的 `scheduled` 只表示已排程；`last_success_tick` / `completed` / `total` /
  `error` 才是运行证据，宿主与模型都必须把注册回执与效果验证分开。
- 未传 `deployment_id` 的临时作业在本轮结束时清理。当前 `host.events` 关闭或重绑时，
  Addon 也会取消临时作业与临时订阅，拒绝旧连接尚未完成的临时注册。传了
  `deployment_id` 的正式部署经 `publishTimers` 登记，请求结束后继续运行，
  停用本人调度须指定 `target="schedule"`；重试不得切换目标。`publishTimers` 在有新排程时先 `stopDeployment` 同玩家
  同 ID 的旧登记，因此"新版本就绪再替换、失败保留旧版"成立；没有排程的版本不触发替换。
  工作区导出包用原生 `system` 实现同一套语义，不依赖宿主注入。

参考实现：[`services/gateway/server.py`](../../../services/gateway/server.py)、
[`services/gateway/business.py`](../../../services/gateway/business.py)、
[`services/agent/application.py`](../../../services/agent/application.py)、
[`services/agent/agent_core.py`](../../../services/agent/agent_core.py)。
