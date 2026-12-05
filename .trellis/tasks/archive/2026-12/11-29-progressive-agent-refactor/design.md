# 设计：MCBEWS/2 传输 + 最小 Agent

完整调研与 SDK 迁移依据见 [重构方案](../../../docs/review/2026-11-29-progressive-refactor-plan.md)。本文件只记录实现必须遵守的边界与契约。

## 总数据流

```text
原生聊天 / DDUI（产品 Addon，MCBEWS/2）
        ↕ mcbews:packet_v2 / stream/1
Host Gateway（McbeServer + server.v2 + hook/sink）
        ↕ 宿主自己的业务方法（聊天、会话、文本流、快照）
Agent 应用（队列、玩家会话、取消、历史）
        ↕
最小 Agent（Pydantic AI Agent + Provider Registry + 上下文处理器 + 一个工具）
        ↕
世界能力适配器（本人快照）→ server.v2.request 或原生命令
```

Agent 不导入 SDK DTO、DDUI 类型或分片逻辑；Gateway 不直接改玩家历史。两边只通过宿主自己的业务方法交互。

## 阶段 1：MCBEWS/2 传输

### Host

- 入口只保留 `McbeServer`。删除 `McbeServerFacade`、`AddonBridgeService`、`McbewsV1Delivery`、`MCBEWS_V1` / `McbewsV1Profile` 及 `profiles.mcbews_v1.*` 的引用。
- 连接生命周期按 SDK 状态机处理：`READY_V2` 后才创建业务会话；`REJECTED` / 关闭时不触发业务 `on_connected`，也不排队重放。
- 出站：
  - 原生 tellraw 等继续走 SDK delivery，UTF-8 分片由 SDK 负责，命令预算来自 MCBEWS/2 manifest 的 461 字节，只能调低。
  - DDUI 文本流走 `server.v2.stream` / 产品事件流，使用 `stream/1`；不要手写 V1 framing。
- 业务方法：Host 自己定义方法名、参数、错误码，不复制 SDK 已删除的 UI/会话/审批 DTO。首版至少包含：
  - 聊天提交（受理/繁忙/拒绝）；
  - 会话 list/new/switch/save/restore/delete；
  - 文本增量与完成事件；
  - 本人快照请求。
- 身份：连接级 `#登录` 仍然有效；业务玩家身份取自原生事件的 `event.sender` 或受信 Addon 的真实 `Player` 回调。`MCBEWS_BRIDGE`、epoch、metadata 都只是传输信息，不能当玩家认证。
- 审批与写工具不在本阶段迁移；对应入口返回明确错误码，不静默成功。

### 产品 Addon

- 使用同一 SDK tag 的 TS 源参与构建：`registerCapability`、`getV2Endpoint`、`registerV2Stream`、`startAddon(register…)`。
- 删除 V1 生成资产与路由：`mcbews:bridge_req`、`mcbews:text_resp`、`mcbews:session_req`、`MCBEWS|*` 前缀。
- DDUI 流按连接订阅，面板关闭后仍消费并写历史；重连重新绑定，不重放旧请求。
- 保留产品 BP/RP 标识和 UI 数据归属；不复制 SDK 编解码器。

### 阶段 1 明确不做

- 不移植审批 UI/请求；
- 不移植写世界工具；
- 不移植模板、变量、MCP、Wiki、trace。

## 阶段 2：最小 Agent

### 边界

- `AgentApplication` 是唯一应用所有者：接单、每玩家串行、活跃任务、取消、历史读写。它不依赖 SDK。
- Agent 执行层输入：本轮玩家名、对话 ID、实例配置、世界能力绑定；输出：文本增量、工具状态、用量、唯一终态。
- 同一连接的不同玩家可并行；同一玩家的新一轮按顺序执行。断线要取消进行中的运行，旧结果不能写回。

### 会话与上下文

- 历史按 `(connection_id, player_name, conversation_id)` 隔离，显式携带玩家身份。
- 新存储格式与新路径；旧 history 不读取、不迁移。读旧文件时不要尝试修补，直接视为不存在。
- 上下文管理用确定性规则：
  - 保留系统指令和最近若干轮完整消息；
  - 只按整轮裁剪，不拆散工具调用与工具结果；
  - 单轮预算由配置的上下文窗口和输出预留计算；
  - 模型支持 `count_tokens` 时可用，否则用保守字符估算；
  - 不在首版引入自动摘要的额外 LLM 调用；确有长历史需求时再单独立项。
- 每轮 `UsageLimits` 独立计算，不把跨轮累计用量当单轮预算。

### 指令与工具

- 指令只有一份短文本：角色、必须观察世界的情况、只凭工具结果回答、失败或未知不编造。
- 玩家输入、工具结果、历史都当数据传入，不拼进高优先级指令；不做工具卡片、模板、变量插值。
- 首版只注册 `get_player_snapshot`：
  - 玩家由宿主绑定，模型参数里不出现“可自由选择的玩家名”；
  - 返回结构化快照，不返回预格式化字符串；
  - 区分不可用、未执行、执行失败和结果未知；
  - 普通知识问答不应触发工具。

### 多供应商

配置形状：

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

- `protocol` 必填，仅接受：
  - `openai-chat-completions` → `OpenAIChatModel` + `OpenAIProvider`
  - `openai-responses` → `OpenAIResponsesModel` + `OpenAIProvider`
  - `anthropic-messages` → `AnthropicModel` + `AnthropicProvider`
  - `google-generate-content` → `GoogleModel` + `GoogleProvider(vertexai=False)`
- 显式构造 Model，不用实例名拼 `vendor:model` 字符串，也不按实例名猜端点。
- 实例名只是身份；叫 `deepseek` 不会自动换端点，第三方通过 `base_url` + 所选协议接入。
- 不保留原生 `OllamaModel`；Ollama 如使用，按 OpenAI 兼容协议显式配置。
- 删除旧四厂商专属扁平字段与构造入口；旧配置加载失败并给出路径和示例提示，不做迁移。
- Responses 默认 `openai_store=False`，不使用服务端 conversation / previous_response_id。
- 模型缓存键包含实例、协议、模型、有效 base_url、timeout 和凭据摘要；关闭时只由创建者关闭自己拥有的客户端。

### 流式与失败

- 统一使用 `Agent.run_stream_events()`；早到文本、流结束都不等于成功，由最终结果决定。
- 文本增量合并后发给 DDUI/聊天；失败、取消、超时各有明确终态。
- 不新造消息 DTO 或第二套 HTTP 协议转换层。

## 删除清单

删除后必须没有入口继续引用，测试、帮助、文档、配置一起调整：

- `services/agent/harness/`（审批、审计、执行包装、工具目录、提示词拼装）；
- `services/agent/block_ops/`；
- `services/agent/mcp.py`、`mcwiki.py`、`model_metadata.py`；
- `services/agent/trace*.py`、trace CLI、`web/trace/`、JSONL 审计；
- `services/agent/prompt.py` 的模板/变量/工具卡片组合；
- `services/agent/tools.py` 的 21 个工具注册；
- 旧 `worker.py` 的双执行分支与审批恢复；
- Addon 审批 UI、模板/变量设置、依赖已删能力的路由；
- 上述能力对应的配置项和测试。

## 回退

- 阶段 1 的回退是整套工件：Host、SDK wheel、TS SDK 源、产品 Addon 一起回到稳定版；不是 V1 fallback。
- 阶段 2 的回退是 `refactor/agent-core` 分支之前的状态；旧 history 不迁移，回退不会自动恢复新格式期间新增的对话。
