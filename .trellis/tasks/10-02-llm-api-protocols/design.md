# 多协议接入设计

## 1. 边界与数据流

```text
config.json + .env
  → 配置插值 / 新版结构校验 / 逐实例校验
  → Settings 中唯一的规范化实例集合
  → get_provider_config(instance_id) → LLMProviderConfig
  → RuntimeAdapterRegistry（模型构建、缓存、连接生命周期）
  → PydanticAI Model + Provider → 上游 API

玩家事件(sender) → 玩家会话(current_provider = instance_id)
  → Worker → registry Model → 现有 Agent / ModelMessage 历史
  → BrokerResponseBridge / SDK delivery
```

不新建第二个 registry。只增加配置归一化与 Model 工厂分派，不把原生 JSON 请求转换责任从 PydanticAI 搬进项目。实例名、协议、元数据厂商是不同概念。

## 2. 协议映射

| 配置 protocol | API 名称 | PydanticAI Model | Provider |
| --- | --- | --- | --- |
| `openai-chat-completions` | OpenAI Chat Completions | `OpenAIChatModel` | `OpenAIProvider` |
| `openai-responses` | OpenAI Responses | `OpenAIResponsesModel` | `OpenAIProvider` |
| `anthropic-messages` | Anthropic Messages | `AnthropicModel` | `AnthropicProvider` |
| `google-generate-content` | Gemini Native generateContent | `GoogleModel` | `GoogleProvider(vertexai=False)` |

枚举是本项目的规范命名，不是 PydanticAI model-string 前缀。禁止用实例 ID 拼接 `vendor:model` 后交给 infer_model。官方文档在版本间对字符串默认路由可能调整，显式 Model 可避免这种漂移。

仅支持表中四种协议。删除原生 `OllamaModel` 分派，不增加 `ollama-native`，也不把旧 Ollama 配置隐式映射到 OpenAI 接口。

## 3. 配置契约

采用扁平实例字典，`default` 是保留键，不引入无必要的 `providers.instances` 层级；所有实例都必须采用新版字段契约。示例为结构说明；模型 ID 需由使用者替换为端点实际支持的 ID，不承诺示例模型在线可用。

```json
{
  "providers": {
    "default": "primary-chat",
    "primary-chat": {
      "protocol": "openai-chat-completions",
      "model": "your-chat-model",
      "api_key": "${OPENAI_API_KEY}",
      "base_url": null,
      "timeout": 60,
      "enabled": true
    },
    "reasoning": {
      "protocol": "openai-responses",
      "model": "your-responses-model",
      "api_key": "${OPENAI_API_KEY}"
    },
    "claude": {
      "protocol": "anthropic-messages",
      "model": "your-anthropic-model",
      "api_key": "${ANTHROPIC_API_KEY}"
    },
    "gemini": {
      "protocol": "google-generate-content",
      "model": "your-gemini-model",
      "api_key": "${GOOGLE_API_KEY}"
    }
  }
}
```

### 字段与校验契约

- instance_id：配置键作为唯一身份；区分大小写并保持原样，不再 `.lower()` 合并自定义实例。deepseek/openai/anthropic/ollama 与其他实例 ID 一视同仁，没有特殊默认或兼容入口。
- protocol：所有实例必填、精确枚举，不接收模糊别名或根据 URL 猜测。实例名为 `openai` 且指定 Responses 时只按 protocol 构造，不存在旧默认回退。
- model：启用实例必须非空；API key：四种远程协议启用时必须可解析且非空，不从未配置的 SDK 环境变量意外兜底。无认证本地 OpenAI 兼容端点可显式给占位 key，不自动发送其他实例凭据。
- enabled：新显式实例默认 true；false 允许省略密钥且不列入可用实例，但仍检查字段类型和协议拼写；不能作为 default。禁用项未定义的 `${VAR}` 需在插值阶段按禁用状态处理，不能先全局抛错使其无法占位。
- default：必须引用存在、启用且可构造的实例。重复 JSON 键、保留键误用和实例字段拼写错误应有明确处理，不静默覆盖有效配置。
- base_url：可省略，使用该协议官方 Provider 默认；自定义时接受 HTTP(S)（支持本机服务），拒绝 URL userinfo 与内嵌鉴权查询参数，密钥仅通过 api_key 传入。不得重写/删除合法的服务路径前缀。
- timeout：正值秒数，延续 60 秒默认；验证底层实际使用，尤其 Gemini SDK 的秒到毫秒转换。
- context_window：显式正整数优先；否则使用 metadata_provider + model 查询 models.dev，再退回现有保守值。自定义实例 ID 不自动当成 models.dev 厂商名。
- metadata_provider：可选元数据厂商名，仅用于查询上下文窗口，不驱动协议或认证。不根据实例名补隐式映射；新示例需要厂商元数据时显式填写。
- 不开放任意 model_settings/profile 字典。本轮仅在模型工厂中集中设置保证历史兼容所需的协议默认值；后续增加用户设置时另定白名单与优先级。

### C1：不向下兼容（已确认）

用户要求所有部署同步新版配置，因此不设计旧配置映射表、弃用过渡期、兼容解析器或自动迁移器。旧配置缺失 protocol 时给出准确路径及新版示例提示，不补默认值；禁用实例也必须声明合法协议。enabled 统一默认 true，不再根据密钥有无推断；占位实例必须显式 enabled=false。

`Settings` 内以规范化集合为唯一权威。删除旧厂商专属扁平字段及 `Settings(openai_api_key=...)` 等构造方式，所有调用点和测试夹具同步新集合；显式传入这些已移除字段时必须报错，不能被 Pydantic extra=ignore 静默吞掉。无需为了兼容保留同名属性或双写逻辑。移除旧四厂商的全局必填路径，改为逐实例条件校验；其他配置路径的校验保持不变。

原生 Ollama 与按名称特判 DeepSeek 的工厂分支一起移除。DeepSeek 等第三方通过显式协议、base_url、api_key 接入；OpenAI 协议省略 base_url 时一律使用 OpenAI 官方默认，不因实例叫 deepseek 而更换端点。若需要厂商专属 profile 能力，应另行提供明确配置契约和测试，不通过实例名恢复隐藏行为。

## 4. URL、Provider 与 profile

- 不手写 `/chat/completions`、`/responses`、`/v1/messages`、`:generateContent` 请求；这些由对应 SDK 构造。
- 文档以不同 SDK 的 base_url 语义分别举例：OpenAI 通常给 API root（可能带 `/v1`）；Anthropic 支持服务前缀；Google 原生 Provider 处理版本与方法路径。用真实 SDK + MockTransport 检查最终 URL，不能在公共层统一追加 `/v1`。
- 第三方仅承诺“实现所选协议”，不能据此假设支持 strict schema、reasoning、工具计数或所有可选参数。使用原生适配器的默认 profile 并做契约测试；不根据实例名或任意 hostname 猜厂商，不把 Chat 专属 profile 无条件用于 Responses，也不承诺旧 DeepSeek profile 行为。
- API 协议与功能能力分开：原生 Anthropic/Google Model 在 1.94.0 实现 count_tokens，但兼容端点未必提供该接口。官方默认端点可采用核查后的能力；自定义端点默认不启用请求前计数，必要时后续增加明确能力开关。不得吞掉明确的 token 预算超限。

## 5. 运行时与消息历史

- Agent 默认模型直接采用 registry 生成的 Model；运行时覆盖、预热、摘要/压缩和反馈建议仍通过同一工厂。删除内部对 model-string 的依赖及仅为兼容保留的 helper；展示信息直接使用实例 ID、协议和模型。
- `ModelMessage` 仍是唯一历史表示。用四协议的参数化契约测试验证工具调用 ID、工具结果、finish reason 和 usage，不重新设计工具回合。
- Responses 集中设置 `openai_store=False`，不启用 `openai_previous_response_id` / `openai_conversation_id`，针对历史裁剪设置 `openai_send_reasoning_ids=False` 并在 1.94.0 验证实际请求。它们是客户端发送约束，不等价于对第三方数据保留政策的保证。
- 厂商私有 reasoning signature、opaque state 和 response/item ID 不能跨账号/端点当成服务端引用。先复用 PydanticAI 的映射；若实际测试发现跨端点同族消息仍携带私有引用，只在发送副本边界做最小清理，保留原始历史、文本、工具参数与结果，不全量重写历史。
- MVP 可移植契约覆盖文本和完整工具回合，不承诺私有推理状态跨协议无损。切换时不能清空历史掩盖问题；未完成工具回合必须遵循已有锁和执行次序，不能把工具调用丢给另一个玩家。
- 使用 `player_name` / `sender` 保持玩家隔离；不改下行消息组装、分片、MCBE SDK 或 Addon。

## 6. 缓存、关闭和日志

- 模型缓存键使用结构化的有效配置指纹：instance_id、protocol、model、有效 base_url、timeout、凭据摘要以及影响请求的内部设置/profile。不要把裸 key 放入键或日志。
- HTTP client 可以保守地按相同连接配置与实例隔离，优先正确性而非激进跨实例共享；协议变化、URL 变化、key 轮换必须失效。配置变更本轮通过重启生效，不新增热加载。
- 明确拥有关系：registry 创建 httpx client，SDK 使用注入的 client；核查各 SDK 是否另建同步或异步资源，仅由所有者关闭一次。不关闭外部注入的测试/共享资源。
- 模型构建失败要回收本次新增资源，但不能关闭其他已缓存 Model 在用的连接。shutdown 逐项处理错误、清空缓存并可重复调用；不在正在执行请求时随意清理共享客户端。
- raw log hooks 不得为记录 SSE 而读取/消费响应体。复用现有 redact helper，补齐 `x-goog-api-key`，覆盖大小写、URL 查询、普通日志 `base_url` 字段及 SDK 异常。
- 错误应包含安全的 instance_id/protocol/model 和可修复原因；不输出完整 Pydantic 输入字典或鉴权头。

## 7. CLI、配置同步与回滚

- `info` 与玩家列表展示实例 ID / 协议 / 模型；未知实例统一按配置集合报错，不能由 Click 固定 Choice 提前拒绝。
- `test-provider` 默认仅离线验证并关闭所建资源；`--live` 使用 registry 的 Model 发短文本请求，输出安全结果和失败退出码，不调用游戏工具；默认不计费。
- 发布时明确标记配置破坏性变更，要求按新版 config.example.json 手动同步后才能启动；不自动重写用户文件。给出四协议、第三方自定义端点和双实例完整示例，说明旧扁平字段与原生 Ollama 已移除。仍使用 Ollama 的部署须自行确认其接口支持所选协议，不承诺原生接口等价。
- 回滚：停服、恢复旧代码和备份的旧配置后启动。旧版本不能读取新增自定义实例；上线前保存配置备份。不得声称回退代码即可读取所有新配置。

## 8. 状态

本设计已按用户确认的 C1 收敛为四协议、新配置单一契约。版本 API 已核查，但真实网络、第三方兼容行为和跨协议工具历史必须在实施阶段验证；提交本计划不授权实施。
