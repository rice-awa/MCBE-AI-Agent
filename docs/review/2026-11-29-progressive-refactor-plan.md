# MCBE AI Agent 渐进式重构：先换协议，再换内核

调研基线：Host `dev@dfc93bd`、稳定版 `v2.6.0`、SDK `v0.3.1`。**2026-12-01 路线修订**：撤销原“四协议配置计划”提交 `d390778`（revert `8c7c9e6`），四协议设计并入本方案；取消独立的传输解耦阶段，MCBEWS/2 切换完成后直接重写 Agent。

## 决策

**保留本仓库和产品入口；先一次性切到 MCBEWS/2，再在干净基线上重写最小 Agent。**

| 阶段 | 只改变什么 | 做完应该能看到什么 |
| --- | --- | --- |
| 1 · 换协议 | Host 与产品 Addon 改到 MCBEWS/2；只迁移聊天、DDUI 会话、文本流、本人快照。不保留 V1 兼容。 | 真实基岩版中两名玩家共享连接也能登录、聊天、用 DDUI；断线重连正常；旧 Addon 被拒绝且无业务副作用。 |
| 基线 | 提交全部改动，从 `dev` 开 `refactor/agent-core`。 | 该分支能启动 Host 与 Addon，完成聊天 + 快照闭环。 |
| 2 · 换内核 | Pydantic AI 原生循环、短指令、连续对话、上下文管理、一个本人快照工具、四协议供应商。 | 两名玩家不串历史；上下文超限按整轮裁剪；能按快照回答；普通问答不误调工具；四种协议可显式配置。 |
| 3 · 按需加工具 | 有真实用例后一次加一个只读能力。 | 每个工具都有正常、空结果、失败和越权场景；写入能力另行设计审批。 |

首版故意缩小产品：**不迁移审批、写世界工具、模板/变量、MCP、Wiki、自建 Trace/审计**。这些代码在阶段 2 会被删除，先移植到 V2 等于为删除写代码。旧入口如需保留命令，返回明确的“不再支持”，不做静默降级。

## 当前事实

- 本地 `mcbe-ws-sdk` 检出为 `0.3.1`，`McbeServerFacade`、`AddonBridgeService`、`MCBEWS_V1`、`profiles.mcbews_v1.*` 均已删除；当前 Host 代码无法在这份 SDK 上 import，必须先迁移。
- 产品 Addon 仍使用 MCBEWS/1 的生成资产和路由：`mcbews:bridge_req`、`mcbews:text_resp`、`mcbews:session_req`、`MCBEWS|*`。
- SDK 0.3.1 的 MCBEWS/2 入口是 `McbeServer`、`server.v2`（`request` / `stream` / `registry`）、`McbeOutboundDelivery`；连接必须先到 `READY_V2`，业务帧不会在就绪前排队重放。
- 本地没有执行真实基岩版实机验证；实机结论必须在目标世界单独记录，不能用自动化互通代替。

## 阶段 1：MCBEWS/2 切换

### Host

| 现路径 | 替换方式 |
| --- | --- |
| `McbeServerFacade`、`AddonBridgeService` | `McbeServer`、`server.v2`；只在 `READY_V2` 后创建业务会话。 |
| `WsCommandRunner`、Addon RPC | 原生命令走 SDK `command_client.run`；普通能力走 `server.v2.request`。 |
| V1 UI/会话/审批 DTO | Host 自己定义业务方法与错误码；审批不迁移。 |
| `McbewsV1Delivery` | 原生下行用 SDK delivery；DDUI 用 `server.v2.stream` / 产品事件流。 |
| `MCBEWS_V1` / `McbewsV1Profile` | 删除引用；SDK manifest 是唯一权威。 |

业务方法首版至少覆盖：聊天提交、会话 list/new/switch/save/restore/delete、文本增量与完成、本人快照。聊天提交立即返回受理/繁忙/拒绝，LLM 在后台任务运行，断线取消。

**身份**：连接级 `#登录` 保留；业务玩家身份取自原生事件 `event.sender` 或受信 Addon 的真实 `Player` 回调。`MCBEWS_BRIDGE`、epoch、metadata 只是传输信息，不是玩家认证。

**下行**：UTF-8 分片由 SDK 负责，命令预算来自 MCBEWS/2 manifest 的 461 字节，只能调低。中文/emoji 必须按字节验证。

### 产品 Addon

- 用同 tag 的 SDK TS 源参与构建：`registerCapability`、`getV2Endpoint`、`registerV2Stream`、`startAddon`。
- 删除 V1 协议生成资产、旧路由和审批 UI。
- DDUI 流按连接订阅，面板关闭后仍消费并写历史；重连重绑，不重放旧请求。
- 产品 BP/RP 标识、UI 数据归属不变；不复制 SDK 编解码器。

### 验收

- 正式 wheel 隔离安装，Python/TS 产品路由互通。
- 两名玩家共享连接：登录、聊天、DDUI 会话、文本流、快照。
- 中文/emoji、长文本、断线重连、旧 Addon/无 Addon 拒绝。
- 未实机验证的场景明确标注，不写成已通过。

## 阶段 2：最小 Agent

### 边界

```text
原生聊天 / DDUI ←→ MCBEWS/2 Gateway ←→ AgentApplication
本地 CLI / 测试                  ←→ AgentApplication
AgentApplication ←→ 最小 Agent → 玩家绑定的世界能力 → SDK / 假世界
```

- Gateway 只管连接、身份、路由、交付和分片，不直接改历史。
- `AgentApplication` 持有队列、每玩家串行、活跃任务、取消和历史；同一连接不同玩家可并行。
- Agent 执行层不接 SDK DTO、DDUI 类型或分片逻辑。

### 会话与上下文

- 历史按 `(connection_id, player_name, conversation_id)` 隔离。
- 新存储格式和路径；旧 history 不读取、不迁移。
- 上下文按整轮裁剪：保留系统指令和最近完整轮次，保护工具调用与结果配对；模型支持 `count_tokens` 时使用，否则保守字符估算；首版不引入自动摘要的额外 LLM 调用。
- 每轮独立的 `UsageLimits`，不把跨轮累计用量当单轮预算。

### 指令与工具

- 一份短指令：角色、何时必须观察世界、只凭结果回答、失败或未知不编造。
- 玩家输入、工具结果、历史都作为数据传入；删除模板、变量和工具卡片渲染。
- 首版只注册 `get_player_snapshot`：宿主绑定当前玩家，模型参数不含可选玩家名；返回结构化结果；区分不可用、未执行、失败和结果未知。
- 实链路必须打通：聊天 → 模型调用工具 → Host `server.v2.request` → Addon 返回本人快照 → 模型回答 → 文本流回聊天/DDUI。

### 多供应商

```json
{
  "providers": {
    "default": "main",
    "main": {
      "protocol": "openai-chat-completions",
      "model": "your-model",
      "api_key": "${OPENAI_API_KEY}",
      "base_url": null,
      "timeout": 60,
      "context_window": 128000
    }
  }
}
```

| `protocol` | Model | Provider |
| --- | --- | --- |
| `openai-chat-completions` | `OpenAIChatModel` | `OpenAIProvider` |
| `openai-responses` | `OpenAIResponsesModel` | `OpenAIProvider` |
| `anthropic-messages` | `AnthropicModel` | `AnthropicProvider` |
| `google-generate-content` | `GoogleModel` | `GoogleProvider(vertexai=False)` |

- 显式构造 Model，不用实例名拼 `vendor:model`，不按实例名猜端点。
- 实例名只是身份；第三方通过 `base_url` + 所选协议接入。
- 删除旧四厂商扁平字段和原生 `OllamaModel`；旧配置直接报错，不做迁移。
- Responses 默认 `openai_store=False`，不使用服务端 conversation / previous_response_id。
- 模型缓存键包含实例、协议、模型、有效 base_url、timeout 和凭据摘要；创建者负责关闭自己拥有的客户端。

### 删除清单

- `services/agent/harness/`、`block_ops/`、`mcp.py`、`mcwiki.py`、`model_metadata.py`、`trace*.py`；
- 旧 `prompt.py` 模板/变量/工具卡片组合、旧 `tools.py` 的 21 个工具、旧 `worker.py` 的双执行与审批路径；
- trace CLI、`web/trace/`、JSONL 审计、相关配置和测试；
- Addon 审批 UI、模板/变量设置及已删能力的路由。

删除门禁：全仓无入口继续引用；帮助、文档、示例、测试同步调整；保留下来的用例通过。

## 发布与回退

- 阶段 1 与阶段 2 分别提交、分别验收；不把两个里程碑塞进一个 PR。
- 发布记录 Host 基线、Python SDK wheel、TS SDK 源版本、产品 Addon 版本。
- 回退是整套工件：Host、SDK、Addon 一起回到稳定版，不是 V1 fallback。
- 旧数据不迁移：回退不会自动恢复新格式期间新增的对话；升级说明写清楚。

## 执行方式

本方案是 `refactor/agent-core` 分支上的实施依据。实施时按 `.trellis/tasks/11-29-progressive-agent-refactor/implement.md` 的顺序执行；实机不可用时如实标注未验证项，不编造验收结果。
