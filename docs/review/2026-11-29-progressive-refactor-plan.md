# MCBE AI Agent 渐进式重构：先换协议，再换内核

调研基线：Host `dev@d390778`、稳定版 `v2.6.0`、SDK `v0.3.1`；2026-11-29。本文是供评审的重构方案，每阶段在前一阶段通过验收后启动。

## 决策

**保留本仓库和产品入口；重写 Agent 内核，不重写整个产品。** 先用现有 Agent 验证新的 SDK 接线，再把传输和执行分开，最后在已验证的接口后换成从零搭建的小 Agent。这样，Minecraft 实机故障、Agent 行为变化和遥测切换不会同时发生。

| 阶段 | 只改变什么 | 做完应该能看到什么 |
| --- | --- | --- |
| 1 · 接线 | Host + 产品 Addon 切到 MCBEWS/2，保留旧 Agent 和 Pydantic AI 1.94 | 在真实基岩版，两名玩家能从聊天和 DDUI 使用原有主流程；可以整套回退 |
| 2 · 解耦 | 固定 Agent 输入、输出和世界能力接口，让旧 Worker 暂时实现它 | 改 SDK 不用改 Agent 的 prompt/loop；假世界能驱动同一业务接口 |
| 3 · 换内核 | Pydantic AI 2.x 原生循环、短提示词、一个只读世界工具、Logfire | 不装 SDK 能离线测试；实机能聊天和查询本人；在 Logfire 看见失败发生在哪里 |
| 4 · 按用例迁能力 | 一次迁一条完整的玩家任务 | 每项工具都有调用、拒绝、失败和结果验证；未验证的旧工具不进入新 Agent |

阶段 1、2 维持现有产品语义。阶段 3 才收缩 **模型可见的工具与 Agent 配置**。保留原生玩家聊天、DDUI、玩家与对话归属、普通流式回复、历史保存与恢复；**要删的是 Trace 诊断网页，不是游戏内 DDUI**。新 Agent 未提供的工具不能显示成可用，更不能静默回退到旧 Agent。

## 阶段 1：先换 MCBEWS/2，不动模型循环

### 1A · 用一次只读往返验证发布工件

以 PyPI 的 `mcbe-ws-sdk==0.3.1` 发布 wheel 和同一 tag 的 SDK 精简参考 Addon 做对照；优先取 [v0.3.1 发布运行](https://github.com/rice-awa/mcbe-ws-sdk/actions/runs/46236183252) 的配套工件，否则从同一 tag 构建。目标世界启用 Beta APIs，按 SDK 声明的最低引擎 `1.26.30` 核对实际环境。用 [`!player` 示例](https://github.com/rice-awa/mcbe-ws-sdk/blob/v0.3.1/docs/getting-started.zh.md#run-player) 实测 `/wsserver → READY_V2 → 终端打印当前 sender 的只读快照 → 断开重连`，另验原生下行能完整显示中文/emoji。固定环境和工件来源，再用同一环境验证产品 Addon。参考包只用来验 SDK，不代替产品 Addon，也不与产品包同时启动桥。

`MCBEWS/2` 就绪之前业务事件不会排队重放。旧 V1 Addon 和无 Addon 的连接不会进入业务；这属于部署前提变化，不是开关。SDK 已发布并有 Python/TS 的自动化互通证据，发行方记录的当前成品实机与回退检查仍有未完成项。见 [SDK 发行 wheel](https://pypi.org/project/mcbe-ws-sdk/0.3.1/)、[迁移说明](https://github.com/rice-awa/mcbe-ws-sdk/blob/v0.3.1/docs/migration.zh.md)、[本版验证记录](https://github.com/rice-awa/mcbe-ws-sdk/blob/v0.3.1/CHANGELOG.md)。

### 1B · 迁现有产品，不在宿主重做 SDK

首条产品纵切是 **同一连接完成原生 `#登录 → 聊天 → 旧 Agent → tellraw`，再做一次查本人快照**。随后迁移 DDUI 的输入、事件订阅、会话与审批，最后跑当前工具回归；只有参考包握手成功不算产品接线完成。

| 现路径 | 替换方式 |
| --- | --- |
| [`McbeServerFacade`、`AddonBridgeService`](../../services/gateway/server.py) | `McbeServer`、`server.v2`、产品方法注册。只在 `READY_V2` 后创建业务会话。托管钩子仍只校验、接单，不等待完整 LLM 或人工决策；宿主自建任务自行清理。 |
| [`WsCommandRunner`](../../services/gateway/ws_command_runner.py)、Addon RPC | 原生命令走 `state.command_client.run`，普通能力走 `server.v2.request`；保留旧业务结果映射，省掉重复的命令关联表。快照显式传当前玩家作 `target`，不省略成查询全员。 |
| [V1 UI/会话/审批入口](../../services/gateway/ingress.py) | Host 和产品 Addon 自有 DTO、版本和错误码。聊天提交返回是否受理；会话请求保留 list/new/switch/save/restore/delete 等业务语义；审批决定用有应答的 request，不用单向 notify。 |
| [`McbewsV1Delivery`](../../services/gateway/broker_bridge.py) | 原生 tellraw 等继续用 SDK delivery；DDUI 消费产品事件流。保留玩家、`cid`、响应 ID、标题、工具/审批状态和 usage；一次完成只结算一次。SDK 负责 UTF-8 分片，V1 会话单帧所限不再作为 V2 接口约束，长列表仍分页。 |
| [产品 Addon 的 V1 bootstrap/router](../../MCBE-AI-Agent-addon/scripts/bootstrap.ts) | 固定同 tag 的 SDK TS 源参与产品构建，用 `startAddon(register…)` 注册原有产品能力和 DDUI；SDK npm 项目为 private，不能把它当公共 npm 依赖。替换硬编码 V1 的 [协议资产校验](../../MCBE-AI-Agent-addon/scripts/protocol-assets.mjs)，不复制 SDK 编解码器；产品 BP/RP 标识和 UI 数据继续归产品。 |

**DDUI 流按连接订阅，由 Addon 常驻消费并按玩家路由。** [当前实现](../../MCBE-AI-Agent-addon/scripts/bridge/responseSync.ts#L326) 在面板关闭时也会保存历史和用量，不能把流绑定到面板开关。推荐 Host 在就绪后调用产品 `agent.bind`，Addon 从 `context.client` 获取端点，绑定应答后再开始订阅；重连重绑。合并文本增量，明确处理 SDK 的流空闲期限、限额和慢消费结束；重订阅若有缺口，按响应 ID 恢复最终状态或显示交付中断，不重放玩家聊天或审批。按 V2 SDK 的实测 **461 UTF-8 字节下行命令预算**验证中文/emoji，不能按字符或 token 逐项发送。[扩展接口](https://github.com/rice-awa/mcbe-ws-sdk/blob/v0.3.1/docs/extension-authors.md) · [V2 线协议和限额](https://github.com/rice-awa/mcbe-ws-sdk/blob/v0.3.1/docs/protocol-v2.zh.md)

**登录和玩家归属是两回事。** 阶段 1 保留连接级 `#登录`，原生聊天用 `event.sender`；DDUI 从受信产品 Addon 的实际 `Player` 回调取身份，不接受 UI 自填玩家名。Host 所有入口检查连接登录和玩家对会话/审批的归属；[当前会话入口](../../services/gateway/command_handlers.py#L564) 缺连接登录检查，应在迁移时明确补上。传输用的 `MCBEWS_BRIDGE`、V2 metadata 和端点 epoch 都不认证玩家。这一方案信任世界管理者与部署的产品包；如果需要防恶意世界包，须另有玩家身份证明，不是换协议就能获得。

**验收：** 正式 wheel 隔离安装，Python/TS 实际产品路由互通；两玩家 × 两对话测试聊天与 DDUI、关闭面板后历史仍更新、CJK/emoji、标题、usage 去重、长会话、未登录、跨玩家审批、超时和断线任务清理；新旧配对失败不执行游戏业务。用复制的真实世界验收升级、断线重连及整套回退。阶段 1 固定 Pydantic AI 和旧工具集，不把模型质量变化算入协议升级。

## 阶段 2：让旧 Agent 先穿过新接口

先让 Gateway 只调用一个应用接口，再换接口背后的实现。现在 [`MessageBroker`](../../core/queue.py#L57) 同时持有请求队列、连接输出和会话状态；[`AgentWorker`](../../services/agent/worker.py#L479) 又加载历史、创建 SDK 回调、执行模型、处理审批和写回。另建一个转发类而不改变所有权，不能解耦。

```text
MCBEWS/2 入口 ─┐
               ├─ AgentApplication：接单 → 事件 → 完成 / 挂起 / 取消
测试 / 本地 CLI ─┘                      │
                 LegacyAdapter，阶段 3 换成 Pydantic AI Agent
                                       │
                      游戏能力接口 ← 实机适配器 / 内存假世界
```

| 所有者 | 接口与应守的约束 |
| --- | --- |
| **Gateway / Addon** | 验证来源和连接级登录，把真实玩家、会话及路由传给应用；将文本和状态映射成游戏聊天与 DDUI。只在这里知道连接对象、协议版本、分片、颜色与广播。 |
| **应用模块** | `submit(intent)` 只校验和接单，明确 accepted / busy / rejected；输出类型化事件。聊天、会话管理与审批不在 Gateway 直接修改 Worker。应用持有队列、每玩家串行、会话历史、活跃任务和取消；同连接不同玩家可并行。 |
| **Agent 执行模块** | 输入为本轮玩家与对话、模型配置和绑定该玩家的世界能力；输出文本增量、工具状态、待审批、用量和终态。不见 SDK DTO、带 Future 的游戏命令、审批 UI 或原生分片。模型可见的是具名游戏能力，不是 `request(method, payload)`；旧通用桥只在 LegacyAdapter 内临时映射。 |

两条语义不能合并：历史 revision 用于正常写回，失效 epoch 用于 clear/switch/restore 等操作拒绝旧工作。同一玩家的跨对话串行暂保留；历史按路由作用域、玩家、对话隔离。业务 `run_id` 稳定，审批恢复生成新的 `attempt_id`；恢复所需模型历史与决定留在应用，Gateway 只提交 owner、审批 ID 与决定。对最后一项审批，把「批次决定已接受」与「成功接手该续跑」明确关联；不得先消耗全部决定再因队列满遗失。见 [会话 revision/epoch](../../core/session.py#L242) 与 [当前恢复路径](../../services/gateway/command_handlers.py#L1164)。

**施工次序：** 从当前队列和会话模块提取接口、单一所有者与行为测试；用 LegacyAdapter 包住旧实现；最后在 CLI 组装点接回 Gateway。不搬运旧内部类型作为公共接口，不同时运行两个模型循环或双写历史。现在断线会清 SDK 资源但不会主动取消进行中的 LLM；阶段 2 明确由应用接收断线信号、阻止旧任务继续调工具或写回。已发出的世界修改不能当作已撤销。

**验收：** 会话、审批、隔离回归从旧入口移到新接口；同玩家先后输入均进入历史，清空后旧结果不复活，队满和重复审批不丢决定也不重复执行，阻塞中的连接断开不影响另一玩家。用**未安装 SDK**的环境测试应用接口和假世界闭环，不能只测试 DTO 能 import；修掉 [`services` 的预加载](../../services/__init__.py) 和 [`cli.py`](../../cli.py) 的顶层 Gateway 依赖。旧引擎通过游戏入口继续过阶段 1 门禁；新引擎的 SDK-free 测试在阶段 3 加入。

## 阶段 3：从零搭一个能用的 Agent

### 3A · 一条原生循环，两次小步验收

1. **先闭合零工具对话。** 在新模块用 Pydantic AI **`2.77.0`** 跑一个有名字的 Agent，输入为本轮玩家与对话，输出为文本；CLI 调假世界，旧运行时继续作为已验收基线。离线测试普通对话、同一对话连续两轮、两个玩家的历史隔离、取消和用量预算。
2. **再接一个只读工具。** 先只注册 `get_player_snapshot`，参数中不让模型自由选玩家。跑通「我在哪？」→ 模型发起工具调用 → 假世界或 SDK 返回当前玩家快照 → 模型据结果回答；普通合成问题不调用。工具返回领域结构而不是预格式化字符串；区分不可用、未执行、失败与执行结果未知。

统一使用 [`Agent.run_stream_events()`](https://github.com/pydantic/pydantic-ai/blob/v2.77.0/docs/agent.md) 消费模型与工具事件，由最终运行结果决定是否完成。早到的文本、`FinalResultEvent` 和 SDK 流结束都不等于业务成功；CLI、聊天、DDUI 各自选择实时显示或攒到结束。保留请求与整轮超时、请求及工具调用预算、显式历史与终态唯一性。不能把新 `Conversation` 的跨轮累计用量直接当原来的单轮预算；普通玩家新一轮重新计预算，审批续跑继承同一逻辑运行的消耗。

**第一个可用版本包含：** 游戏与 DDUI 聊天、连续会话、保存/恢复、基本工具循环、本人只读快照、取消与清楚的失败反馈；**不开放写世界工具**。审批接口和权威记录留在应用，真正开放写工具前再接 Core 的 [Deferred Tools](https://github.com/pydantic/pydantic-ai/blob/v2.77.0/docs/deferred-tools.md)，验证预览、同意、拒绝、超时与一次执行。它不是 VNext 首次只读验收的阻塞项。

### 3B · 提示词从一份短指令开始

现在 [`prompt.py`](../../services/agent/prompt.py#L311) 会拼基础配置、模板、玩家变量和整套工具卡片；[`tools.py`](../../services/agent/tools.py#L83) 又把目录说明和工具 docstring 拼到 schema 描述上。静态盘点是 **21 个注册工具**，全量卡片却不随实际工具可见性变化。旧风格模板可能遗漏基础指令，生产注册还把 `ToolResult` 提前转成字符串，使执行层可能把失败看成成功。与其压缩旧模板，不如换掉这条组合链。

新输入只保留三种材料：

- **稳定指令**：角色、什么情况必须观察世界、只凭结果报告、失败或未知时不编造成功。用 Core 的 `instructions`；确实需要每轮刷新的受控规则才用 `@agent.instructions`。风格偏好只改表达，不覆盖基础规则。
- **当前任务与资料**：玩家文本、世界观察、工具返回、历史摘要。按数据传入，限制大小，不拼进高优先级指令；连接 ID、模型名、时间、上下文用量不默认进 prompt。
- **本轮实际启用的工具 schema**：每项只保留一处说明，写清何时使用、关键约束、副作用与结果含义。需要风险级别时用注册点的结构化元数据，不再生成完整的第二套工具指南。

用一组固定场景评估新版本：普通知识问答不查世界、当前状态必须查本人、工具无数据/超时不能编造、外部文本不能诱导出额外工具、连续对话不串历史。[Pydantic AI 测试](https://github.com/pydantic/pydantic-ai/blob/v2.77.0/docs/testing.md) 的 `FunctionModel` 测确定性执行；用真实模型比较工具选择时固定模型和场景，只改一项提示或能力，比任务成功率、误调用率、调用数和输入 tokens。仓库的 [现有在线样例](../../tests/test_agent_multi_tool_live.py) 直接点名工具，不能当自然意图选择的基准；可用本地 `pydantic_evals` 保存样例，不默认上传数据集。

### 3C · 升级依赖，保留上游协议意义

截至调研日，正式 [Pydantic AI 2.77.0](https://pypi.org/project/pydantic-ai/2.77.0/) 与 [Pydantic AI Harness 0.77.0](https://pypi.org/pypi/pydantic-ai-harness/0.77.0/json) 都要求 Python ≥3.11；后者精确依赖 `pydantic-ai-slim==2.77.0`。**首版只用 Core**，不安装 Coder、Shell、SubAgents、Code Mode 或持久化执行套件。出现真实的长结果或长历史之后，分别试显式截断的 [ToolOutputLimits](https://pydantic.dev/docs/ai/harness/tool-output-limits/) 或一项 [Compaction](https://pydantic.dev/docs/ai/harness/compaction/)，替换对应职责，不叠加新旧实现。默认结果溢写到工作区的行为不直接启用。

迁移时集中处理几处已确认断点：`history_processors`、`instrument` 转 capabilities；事件/usage 取值适配；模型选择显式构造 Model，不能依赖 `openai:` 前缀的默认协议；Anthropic 的注入客户端检查 `httpx2`，不顺手换掉世界工具的 HTTP；以后回迁 MCP 时用 `MCPToolset` 和最小子进程环境。按锁定版本实测已有存档、工具调用历史和客户端关闭，保留当前启用的用户入口，或在切换前明确列为不再支持。[V1→V2 迁移表](https://github.com/pydantic/pydantic-ai/blob/v2.77.0/docs/migration.md) · [升级说明](https://github.com/pydantic/pydantic-ai/blob/v2.77.0/docs/changelog.md)

仓库已有 [四协议配置计划](../../.trellis/tasks/10-02-llm-api-protocols/prd.md)：Chat Completions、Responses、Anthropic Messages、Gemini 原生；新版配置不兼容旧格式，原生 Ollama 的退役属于该契约的发布。**它独立于 MCBEWS/2，也独立于最小 Agent 的依赖升级**。不能因实验先接一个 provider 就移除其余部署入口，也不在 SDK 阶段执行该计划的后续批次。把厂商实例与协议的解耦留给原计划，不重新造 HTTP 协议转换层。

### 3D · Logfire 接手观测，旧平台一起退场

**只保留原生观测和必要的业务信号。** 入口配置一次 Logfire，用 Pydantic AI 原生 instrumentation 采集 Agent、模型、工具和用量，不另外包装同一批模型请求。当前 [Agent 默认观测设置](../../services/agent/core.py#L67) 通过构造器显式传 `instrument=False`；换内核时统一配置点，不能只加全局调用就当接入完成。自定义信号仅覆盖原生看不到的入队与队列等待、审批决定与恢复、结构化业务失败、下行失败；返回了失败结果但没抛异常也要记为业务失败，把校验失败与已执行分开。

- **关联：** 请求和响应跨队列明确传 OTel 上下文；业务 `run_id` 与 OTel trace ID 分开。审批挂起结束本次 attempt，恢复用新 attempt，通过稳定 `run_id` 与前一 span 关联，不开一条跨度等玩家几分钟。业务仍传当前玩家，遥测用不含玩家实名的关联值。[原生集成](https://pydantic.dev/docs/logfire/integrations/llms/pydanticai/) · [上下文传播](https://pydantic.dev/docs/logfire/instrument/python/distributed-tracing/)
- **默认发送范围：** 不采集 prompt/completion 正文、二进制、工具原始参数和结果、原始 WS 帧、URL 查询、认证信息或完整异常文本。只允许操作名、错误分类、耗时、计数和必要关联值。明确关 `include_content` 与二进制采集，不靠 scrubbing 猜聊天文本中的秘密。测试进程不发送；真实启用前确认目标组织、区域和项目，部署凭据走密钥渠道。[数据清洗限制](https://pydantic.dev/docs/logfire/instrument/python/scrubbing/)
- **验收与退役：** 用测试 exporter 在消息、异常、URL、参数中放不同的假敏感值，核对最终导出内容没有原文；在确认后的 Logfire 项目按 `run_id` 找到聊天、工具成功/失败、取消和下行故障的实际 trace。写工具回迁时再验审批链。停用遥测或模拟出口不可用，业务仍能执行；正常退出有限时 flush。验收后删除 JSONL 审计与 Trace producer/writer、`runtime-harness analyze`、`trace list/show/health/serve`、`trace_query.py`、`trace_api.py`（包括删除接口）、`web/trace/`、旧平台配置和测试。旧日志保留受限离线归档，不上传回灌，不长期双写。[Logfire 测试](https://pydantic.dev/docs/logfire/reference/testing/) · [Live 视图](https://pydantic.dev/docs/logfire/observe/live/)

Logfire 是新诊断平台，不是审批或执行凭据的权威存储。网络、额度、保留期和采样都会影响日志完整性；先用低噪声和实际每轮 record 数控制成本。玩家批准了什么、是否可以重试、是否允许恢复，仍由应用状态和工具执行合同决定。

## 阶段 4：按玩家用途迁工具，不按文件搬家

| 顺序 | 迁什么 | 加回条件 |
| --- | --- | --- |
| 1 · 观察 | 在本人快照后，按需求接准星方块、背包、实体查询。 | 每次只迁一个真实用例；验证 owner、空结果、缺少能力和结果大小。 |
| 2 · 知识 | Wiki 先保留搜索与读页；不默认添加命名空间、健康检查等模型工具。 | 已知页名直接读，模糊问题再搜；检索文本不授予任何世界权限。 |
| 3 · 有限写入 | 先实现「检查一小片区域 → 预览平台 → 本人批准 → 应用 → 读回」。复用必要的方块坐标、范围、预期原状态和投影规则，不移植整套 [`block_ops`](../../services/agent/block_ops/) 与 [旧执行包装器](../../services/agent/harness/execution.py)。 | 不审批、过期、别人审批均不修改；执行前复核预览条件；重复决定不重复写，部分完成如实报告；请求超时且作用未知时先读回，不重试。基岩版方块 ID、命令与 Script API 状态语法按目标版本验实机，勿复制旧提示例句当合同。 |
| 4 · 专门能力 | 标题/actionbar、MCP、批量命令、复杂建造逐项后置；默认聊天回复不是单独的发消息工具。 | 有明确场景和负例才迁。MCP 首个只读工具绑定 server 身份与允许的工具；不用当前 [继承全部父环境的 stdio 路径](../../services/agent/mcp.py#L252)。模型通用命令不作为方块工具失败后的默认旁路。 |

工具回迁顺序不限制管理员已有的独立命令入口；是否废弃玩家可见命令须在发布时单列，不能混同于关闭模型 API。

### 旧代码处置清单

| 处置 | 内容与时机 |
| --- | --- |
| **保留契约** | 玩家/会话隔离、历史与存档、执行结果分类、预算与取消。真实游戏变更的权限、审批、预检、结果未知与去重，在任何写工具上线前保留或补齐。 |
| **替换后删** | 旧 `worker.py`、双执行分支、面向旧 Broker 的消息包装、`runtime.py` 中已无调用者的装配，以及旧 `harness/execution.py` 包装器。必须先把仍有用的会话/安全职责落到新拥有者，再移除其调用链。 |
| **不带入首版** | 全量工具卡片、重复 legacy 工具指南、`_enhance_registered_tool_descriptions`、`_stringify_tool_results`、旧自由模板/全量变量插值、自定义观测平台、自动 LLM 标题与摘要。标题先用可读的本地规则，历史先保留有限的完整轮次。旧存档中的模板和变量不丢弃，若新版不再执行其配置，应在升级说明里写清楚。 |
| **留在旧基线，按需捡回** | 尚未迁移的工具实现和对应行为样本由稳定 tag/旧工件保存。在新运行链不保留“隐藏但可调用”的兼容模块，不为了等每个旧工具回归而长期双跑。 |

删除门禁只看新合同：无入口仍引用被删功能，设置、帮助、文档与测试一起调整；保留下来的用例通过，不再为旧实现的私有函数或全文提示快照写兼容层。对外入口和数据变更列入升级说明，不用“没用”代替实际处置条件。

## 发布与回退

- **阶段 1、2 先在 `dev` 产出独立可验收工件。** 实施时分别从最新 `dev` 开 `refactor/mcbews2-transport`、`refactor/agent-transport-seam`、`refactor/minimal-agent-core`；不把三个里程碑塞进一个 PR。没有实机、数据和回退证据的候选留在集成线。稳定版发布前列出 Addon 必装、最低目标环境、旧工具的变化与被移除的诊断入口。
- **配套发布。** CI 与发布产物记录 Host 基线、Python SDK wheel、TS SDK 源版本、产品 Addon 版本。当前 [SDK Wheel Contract](../../.github/workflows/sdk-wheel-contract.yml) 默认构建 `v0.2.1` 且测试 V1 公开符号；阶段 1 将它改为隔离安装正式 V2 wheel 的产品契约测试，触发范围覆盖 Host Gateway、Addon、合同和依赖变化。保留 [Addon 构建](../../.github/workflows/ci-build.yml) 的包测试，增加真实装配跨语言验证，避免嵌套 editable 源路径掩盖 wheel 与源码的差异。
- **用户数据与协议分开。** [Host 存档](../../core/conversation.py#L629) 用玩家 owner、`conversation_id` 和 Pydantic AI 消息，另有标题、模板、变量等元数据；[DDUI](../../MCBE-AI-Agent-addon/scripts/ui/storage.ts) 用 `mcbeai:ui_state` + 独立 Token 累计键。阶段 1 不改数据 schema 和产品包 UUID，验证复制世界内升级前后的历史、会话 ID、当前选中项、设置和累计用量；待审批项不是存档，跨进程/协议切换时明确过期，不自动重放。阶段 3 先测旧存档读取和继续对话；新格式若旧版读不了，写入独立路径/版本并留旧数据，回退说明标明如何处理新版期间新增的对话，不能用旧备份覆盖新数据。
- **回退不是 V1 fallback。** 先备份世界和当前数据，保存稳定版 Host、经验证的旧依赖和对应产品 `.mcaddon`。演练停止候选 Host、停用候选行为包和资源包、按同 UUID 降版导入规则替换、恢复旧 Host + SDK + Addon，验证旧世界与存档。产品 [v2.6.0 工件](https://github.com/rice-awa/MCBE-AI-Agent/releases/tag/v2.6.0) 可作基线；同 UUID、同版或低版导入可能被游戏忽略，参照 [Minecraft manifest 版本规则](https://learn.microsoft.com/zh-cn/minecraft/creator/reference/content/addonsreference/examples/addonmanifest)。

## 首个实施批次

第一批只做 **阶段 1A：发布版 SDK 实机接线验证**。它依赖一套可用的基岩版测试环境，不依赖模型凭据、Logfire 项目或 Agent 重写。保存 SDK/包版本、目标游戏版本、握手和快照结果、重连与拒绝场景；过关后再开始 Host + 产品 Addon 的 V2 改造。

本轮核对了 SDK 和 Pydantic AI 官方发行、实际仓库链路、Pydantic AI/Logfire skills 与官方文档。当前 1.94 的离线探针已验证原生审批恢复（两次模型请求、一次工具执行）；没有在 2.77 上跑新内核，也没有启动真实 Minecraft 或向 Logfire 发送数据。文中阶段门禁均是后续实施的验收要求。
