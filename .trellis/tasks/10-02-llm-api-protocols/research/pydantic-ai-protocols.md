# PydanticAI 多协议接入调研

核查日期：2026-10-02。结论限定于本项目安装的 PydanticAI 1.94.0；不是“最新版本推荐”。

## 证据来源与版本可信度

1. Context7 解析 `/pydantic/pydantic-ai`，查询 OpenAI 显式 Model/Provider、Anthropic/Google 自定义连接；返回官方仓库 docs/main 的示例。
2. Context7 查询 `/pydantic/pydantic-ai/v1.97.0` 的消息复用、Responses 服务端状态与 reasoning IDs。该版本比项目稍新，只作为设计参考，不直接当作 1.94.0 API 保证。
3. 本地 `.venv/bin/python` 通过 importlib.metadata、inspect.signature 和 inspect.getsource 核查 1.94.0 实现，无网络模型调用。项目 `requirements.txt:7` 使用 `~=1.94.0`。
4. 浏览工具尝试访问官方模型文档，但未返回可用正文；以下结论依赖 Context7 的官方仓库来源及本地安装源码，不把浏览失败写成在线验证成功。

官方资料入口（源码 URL 为复查位置）：

```text
https://github.com/pydantic/pydantic-ai/blob/main/docs/models/openai.md
https://github.com/pydantic/pydantic-ai/blob/main/docs/models/anthropic.md
https://github.com/pydantic/pydantic-ai/blob/main/docs/models/google.md
https://github.com/pydantic/pydantic-ai/blob/v1.97.0/docs/message-history.md
https://github.com/pydantic/pydantic-ai/blob/v1.97.0/docs/models/openai.md
https://github.com/pydantic/pydantic-ai/blob/v1.97.0/docs/thinking.md
```

## 已确认的可用能力

| 结论 | 证据与限制 |
| --- | --- |
| Chat 与 Responses 使用不同原生 Model，连接由 OpenAIProvider 配置 | Context7 openai.md；本地 OpenAIChatModel/OpenAIResponsesModel 均可导入，支持 provider、profile、settings |
| Anthropic 支持自定义 base_url 与 http_client | Context7 anthropic.md；本地 AnthropicProvider 签名包含 api_key/base_url/anthropic_client/http_client；现有项目已接入 |
| Gemini 原生 Model 不需要自建转换器 | 本地 GoogleModel/GoogleProvider 已存在；GoogleProvider 包含 api_key、base_url、http_client、vertexai 和 client |
| Gemini 应显式 vertexai=False | 本地 GoogleProvider 源码会依据 project/location/credentials 选择 Vertex；显式 false 明确本轮只走 Generative Language API |
| Google 超时已由适配器处理 | 本地 GoogleProvider 从注入 http_client 的 read timeout 读取秒数，写入 HttpOptions.timeout 毫秒值；实施需通过行为测试确认 |
| ModelMessage 可跨模型复用 | 官方 v1.97.0 message-history 示例；不代表私有 reasoning state、服务端 ID 和所有第三方工具历史无条件可移植 |
| Responses 可禁用服务端状态与 reasoning IDs | 本地 OpenAIResponsesModelSettings 存在 openai_store/openai_previous_response_id/openai_conversation_id/openai_send_reasoning_ids；默认与实际请求组合仍需测试 |
| 预计数不能按实例名判定 | 本地 Model 方法对比：AnthropicModel/GoogleModel override count_tokens；OpenAIChatModel/OpenAIResponsesModel 没有 override。第三方端点是否支持另外验证 |

## 避免套用新版本文档

- Context7 main 的 Google 示例已经使用 httpx2，并说明 legacy httpx 的弃用；本项目 1.94.0 GoogleProvider 接受 httpx.AsyncClient，本任务不据此迁移 HTTP 库。
- main 的 infer_model 默认路由不应当作项目 1.94 的行为保证；本任务显式构造 Model，避免前缀含义随版本改变。
- main 的 profile 字段和服务商 Responses 支持范围不能倒灌到 1.94.0。不从文档中的新模型名称推断本地依赖或第三方端点支持它。
- 四类目标 Model 已存在，不以“接入过时”为理由扩大成框架主版本升级。

## 仓库中必须一起处理的路径

- `config/settings.py:232` / `:422` / `:762` / `:969`：固定必填路径、展平、默认值类型、按厂商构造与列表。
- `services/agent/providers.py:30` / `:243`：按名字分派与模型字符串；缓存键目前没有 protocol。
- `services/agent/core.py:94` / `:337`：计数白名单、默认 Agent 模型字符串。
- `services/agent/worker.py:838`：主请求已经通过 registry；仍需核查辅助 LLM 路径是否一致。
- `cli.py:228`：Choice 固定且“测试连接”实际仅创建模型；方案必须区分离线构造与真实联网。
- `config/redaction.py:22`：已有 x-api-key/authorization 等键，需显式验证新增 x-goog-api-key。
- `tests/test_agent_provider_lifecycle.py:689`、`:726`、`:793`、`:832`、`:895`：DeepSeek 自定义/默认端点、Anthropic URL、Ollama 原生和 SSE hook 的现有行为锚点；按已确认的不兼容方案，旧名称特判和原生 Ollama 断言将移除，不作为新实现必须保留的行为。
- `.trellis/tasks/archive/2026-08/08-08-anthropic-base-url/prd.md`：此前明确第三方 Anthropic 支持和 CLI 不真正联网的已知行为。

## 未完成的验证

没有发送真实 API 请求；没有验证全部 SDK 的最终 URL、跨协议流式工具调用、同族跨端点私有状态、资源关闭、第三方 count_tokens。它们已进入 implement.md 的离线契约矩阵与可选 live 验证，不以签名检查代替功能验收。

## 规划决策补充（2026-10-02）

用户明确要求不考虑向下兼容，直接同步新版配置。上文对旧四厂商和原生 Ollama 的描述仅是现状证据，不构成保留要求；实施只支持四个明确协议，所有实例必须声明 protocol，旧配置与厂商专属 Settings 字段被拒绝，不建立迁移/兼容层。本次未重新查询框架文档，也未把“新版配置”解释为升级依赖。
