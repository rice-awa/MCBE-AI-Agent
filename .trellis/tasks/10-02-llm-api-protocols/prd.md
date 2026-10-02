# LLM 多协议接入与显式配置

## 目标与用户价值

让 MCBE Chat Agent 在 `config.json` 中明确选择上游 API 协议，同一服务商可以配置多个不同协议的实例，自定义实例不再受内置厂商白名单限制。复用 PydanticAI 的原生 Model / Provider，不自行维护上游消息和工具调用序列化。

用户已确认：支持 OpenAI Chat Completions、OpenAI Responses、Anthropic Messages、Gemini 原生 generateContent；协议与服务商实例解耦；不考虑向下兼容，使用者必须同步新版配置；本轮修改并提交计划，不改代码。

## 背景与已核查事实

| 证据 | 当前约束 |
| --- | --- |
| `config/settings.py:203` | `LLMProviderConfig` 只有实例名、模型、连接和上下文配置，没有协议字段。 |
| `config/settings.py:232`、`:422`、`:762`、`:969` | 必填路径、JSON 展平、默认 provider Literal 和配置获取均绑定四个内置厂商；只改模型工厂不足以支持自定义实例。 |
| `services/agent/providers.py:30`、`:189`、`:243` | 按实例名选择 Model；支持列表与模型字符串也绑定厂商。当前 Ollama 使用原生 `OllamaModel`，不是 Chat Completions。 |
| `services/agent/core.py:94`、`:337` | token 预估能力按厂商白名单判断；Agent 默认模型拼接厂商字符串，可能绕过显式协议。 |
| `cli.py:228` | `test-provider` 使用固定 Choice，且只构造模型，不发送真实请求。 |
| `services/agent/worker.py:838`、`services/gateway/command_handlers.py:825` | Worker 经 registry 获取模型，玩家命令经 Settings 获取可用实例，是必须保持一致的消费入口。 |
| `requirements.txt:7` | 依赖约束为 `pydantic-ai~=1.94.0`，本地安装版本为 1.94.0；四种目标 Model 已可导入，暂不需要为了增加协议升级框架。 |

版本核查、官方资料及风险见 `research/pydantic-ai-protocols.md`。计划提交不代表已批准实施。

## 需求

### R1：显式协议与实例身份

- 新增必填 `providers.<instance_id>.protocol`，规范值仅为 `openai-chat-completions`、`openai-responses`、`anthropic-messages`、`google-generate-content`。
- 这些值是本项目对官方 API 名称的稳定编码，不宣称是跨厂商制定的统一枚举；不采用含糊的 `chatcompletion`、`Responses` 或单独 `openai`。
- `providers.default`、玩家选择和 CLI 参数均引用实例 ID；实例 ID 不决定 wire 协议，也不是 models.dev 厂商 ID。
- 任意自定义实例名可配置同模型、不同协议或不同端点；未知协议在加载配置时失败，不自动探测或降级。

### R2：统一新版配置

- 采用 `providers.default` + `providers.<instance_id>` 形状，不再强制每份配置包含四个内置厂商；外层形状相同不代表兼容旧字段契约。
- 配置入口统一解析环境变量引用、实例字段、默认实例、启用状态；普通配置仍在 JSON，密钥仍通过 `.env` 引用。
- 保留 model、base_url、api_key、timeout、context_window；可选 `metadata_provider` 用于模型元数据查询，不能决定协议。
- 所有实例（包括原四厂商命名及禁用实例）必须显式写 protocol；省略即拒绝加载并提示按新版 `config.example.json` 更新，不按实例名推断、不自动迁移、不维护新旧配置双轨。
- 移除旧厂商专属扁平 Settings 字段与构造兼容入口，代码、测试和示例一次性同步新版结构。原生 Ollama 不属于四协议范围，移除其工厂分支，不保留 `ollama-native`；如需使用 Ollama，用户须自行确认端点支持所选协议并显式配置。
- 无效配置在启动和 CLI 的配置边界给出 JSON 路径；错误不得泄漏密钥。

### R3：薄适配层

- 扩展现有 `RuntimeAdapterRegistry`，按 protocol 显式构建 PydanticAI Model，Provider 负责鉴权、端点、连接和适用的 model profile。
- Chat Completions 与 Responses 必须是不同 Model；Gemini 必须走原生 `GoogleModel`，不能借 OpenAI 兼容接口冒充。
- 运行时、压缩/摘要、工具智能化相关 LLM 调用、预热和 CLI 不得绕过同一配置与模型工厂。
- 不新增通用消息 DTO、HTTP 代理、插件框架或手写四套 API 转换器。

### R4：对话和能力边界

- 保持现有 PydanticAI `ModelMessage` 历史、工具目录、流式输出和工具结果链路；普通文本及完整工具调用回合可跨目标协议续聊。
- Responses 默认采用宿主保存历史，不使用服务端 conversation / previous_response_id 自动接续；考虑历史裁剪和不同端点的 ID 隔离。
- 能力判断不得再依赖自定义实例名；区分 Model 实现 count_tokens 与第三方端点实际支持 count_tokens，不能盲目发额外请求。
- 模型切换、历史及上下文始终显式携带 `player_name` / `sender`，不改变会话分桶和下行 delivery。

### R5：生命周期和可观察性

- 模型与客户端缓存包含影响行为的规范化配置；协议、端点或凭据变化不能复用错误实例。
- Registry 持有并关闭自己创建的资源；成功、构建失败、超时、取消、重复 shutdown 都不得泄漏连接或污染其他会话。
- 日志分别标注实例 ID、协议、模型；URL、SDK 异常与鉴权头统一脱敏，包含 Gemini `x-goog-api-key`。默认不输出完整正文。

### R6：使用入口与验证

- CLI info、test-provider、玩家模型列表、可用 provider 工具均读取配置实例，不保留四厂商白名单。
- 建议 `test-provider <instance_id>` 默认保留离线构造检查，文案明确“不验证连通性”；显式 `--live` 才发送短文本请求并提示可能计费。
- 示例、README、CLAUDE 和环境变量模板随实施更新，明确协议名不保证第三方端点实现全部可选能力。

## 验收标准

| 编号 | 可观察结果 | 对应需求 |
| --- | --- | --- |
| A1 | 四个 protocol 分别构造四个目标 Model；MockTransport 检查实际请求路径和请求体；同一模型可配置两种协议且互不串用。 | R1、R3 |
| A2 | 只包含一个自定义实例的配置可启动；默认项缺失、未知协议、启用实例缺密钥/模型等问题在加载时定位到 JSON 路径。 | R1、R2 |
| A3 | 旧配置因缺少 protocol 被明确拒绝，错误指向字段并提示同步新版示例；四个原厂商名与禁用实例均无豁免；旧扁平字段及 ollama-native 被拒绝，无兼容分支或自动转换。 | R2 |
| A4 | 四协议均覆盖非流式文本、流式文本、分片工具参数、工具结果回传并继续生成；取消、错误响应不产生重复工具执行或重复终态。 | R3、R4 |
| A5 | 目标协议两两切换覆盖文本及完整工具回合历史；Responses 不携带另一端点的服务端会话引用；两名玩家共享连接仍隔离。 | R4 |
| A6 | 缓存按协议/URL/凭据隔离；同配置复用；生命周期测试证明自有客户端正确关闭，关闭失败仍清理其他资源。 | R5 |
| A7 | 自定义实例可作为默认实例，被 CLI、玩家命令、工具列表和辅助 LLM 路径一致识别；不存在根据实例 ID 推断协议的旁路。 | R3、R6 |
| A8 | Gemini key、Authorization、x-api-key、URL 查询密钥和 SDK 异常中的凭据不出现在日志、CLI 错误和配置验证输出。 | R5 |
| A9 | 默认 pytest 不联网；四协议离线契约测试通过；live 验证单独记录模型/协议/结果，缺凭据明确标记未验证而非通过。 | R6 |

## 不在本轮范围

- 不升级到 PydanticAI 2.x，不顺带替换 HTTP 库。
- 不实现 Vertex AI / ADC、Azure 特有认证、Bedrock、Realtime、音视频输入、厂商托管工具或 Responses 服务端长会话。
- 不做自动协议探测、失败后跨协议重试、热加载配置、完整 model profile 编辑器或任意 SDK 参数透传。
- 不重构 MCBE 传输、工具目录、运行时 Harness、Addon UI 或模型元数据服务。
- 不保留旧配置读取、厂商名推断、旧 Settings 字段或原生 Ollama 支持，不提供自动配置迁移器。
- 本轮仅修改并提交任务文档；不编辑用户 `config.json` / `.env`，不发真实 LLM 请求，不启动功能分支或运行 `task.py start`，不推送远端。

## 已确认决策

- **C1（2026-10-02）**：用户明确不考虑向下兼容，要求同步新版配置。采用四协议单一契约，旧配置失败即提示手动更新；不保留原生 Ollama 或隐式厂商默认。此处“新版配置”不是要求升级 PydanticAI 依赖。

## 状态

计划已按 C1 收敛，无待确认的兼容决策；本轮仅提交计划，状态保持 `planning`。仍需后续明确批准实施才能进入 `in_progress`。
