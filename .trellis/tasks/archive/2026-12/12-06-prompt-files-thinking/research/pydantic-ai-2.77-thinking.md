# pydantic-ai 2.77 思考抽象调研

调研对象：仓库 `.venv` 中实际安装的 `pydantic-ai==2.77.0`。以下结论来自包源码，不依赖外部文档。

## 1. 统一设置

`pydantic_ai/settings.py:17-25`：

```python
ThinkingEffort: TypeAlias = Literal['minimal', 'low', 'medium', 'high', 'xhigh', 'max']
ThinkingLevel: TypeAlias = bool | ThinkingEffort
```

`ModelSettings` 是 dataclass，包含：

- `thinking: ThinkingLevel`
  - `True`：启用，使用 provider 默认强度；
  - `False`：关闭，或在不能关闭的模型上使用最低档；
  - 字符串：指定强度。
- `thinking_summary: bool`
  - `True`：请求可读思考（摘要或开放模型原文）；
  - `False`：请求不返回思考内容（模型仍可能思考并计费）。
  - 只对支持的 provider 生效：Anthropic `thinking.display`、Google `thinking_config.include_thoughts`、Groq、OpenAI Responses（只接受 `True`）等。

来源：`pydantic_ai/settings.py:619-700`。

## 2. 流式思考消息

`pydantic_ai/messages.py`：

- `ThinkingPart(content: str, id=None, signature=None, provider_name=None, provider_details=None)`
- `ThinkingPartDelta(content_delta: str | None, signature_delta=None, provider_name=None, provider_details=None)`

`run_stream_events` 的事件：

- `PartStartEvent(part=ThinkingPart(...))`
- `PartDeltaEvent(delta=ThinkingPartDelta(content_delta="..."))`

正文仍对应 `TextPart` / `TextPartDelta`。现有 `services/agent/agent_core.py` 只判断 Text，需要在同一分支前增加 Thinking 判断。

## 3. 离线测试

`pydantic_ai/models/function.py`：

- `FunctionModel(stream_function=...)` 的流函数可以 yield：
  - `str`：正文；
  - `dict[int, DeltaToolCall]`：工具调用；
  - `dict[int, DeltaThinkingPart]`：思考增量。
- `DeltaThinkingPart` 定义在 `pydantic_ai/models/function.py:308`。
- `AgentInfo` 字段包含 `instructions: str | None`（`models/function.py`），可以断言运行期实际收到的 system prompt。

因此不需要真实 LLM 就能测“思考事件顺序”和“提示词装配”。

## 4. Provider profile

`OpenAIChatModel` / `OpenAIResponsesModel` 构造函数都接受 `profile: ModelProfileSpec | None`：

```python
OpenAIChatModel(model_name, *, provider=..., profile=None)
OpenAIResponsesModel(model_name, *, provider=..., profile=None)
```

通用 `OpenAIProvider.model_profile()` 只按 OpenAI 模型名选择 profile；`base_url` 不会切换 profile（`pydantic_ai/providers/openai.py:47` 明确写明）。

`pydantic_ai/providers/deepseek.py` 的 `DeepSeekProvider.model_profile()` 提供 DeepSeek 专用 profile，包括：

- `openai_chat_thinking_field='reasoning_content'`
- `openai_chat_send_back_thinking_parts='field'`
- `openai_chat_thinking_requires_field_on_tool_calls=True`
- `thinking_enabled_by_default` 按模型 id 判断（`deepseek-flash` / V4 / `deepseek-reasoner` 为真）
- `supports_thinking=True` 仅对 `deepseek-flash` 显式声明
- `openai_chat_supports_max_reasoning_effort` 等 effort 限制

当前项目用通用 `OpenAIProvider` 接 DeepSeek，因此需要显式传入该 profile，才能让 `ModelSettings.thinking` 和 `reasoning_content` 回传行为正确。`DeepSeekProvider.model_profile` 是静态方法，只取 profile，不要求改用 DeepSeek transport；项目可以继续使用自己的 `OpenAIProvider` + `httpx2.AsyncClient`。

注意：`deepseek-chat` 在 profile 中 `supports_thinking=False`；真正会思考的是 `deepseek-flash`、V4 系列或 `deepseek-reasoner`。配置示例与文档不应暗示所有 DeepSeek 模型都会产生思考内容。

## 5. 对实现的影响

1. `ModelRegistry.model_settings()` 直接写 `thinking` / `thinking_summary`，不手写 `reasoning_effort`。
2. `run_agent()` 监听 `ThinkingPart` / `ThinkingPartDelta`，用 `agent.show_thinking` 做二次门控。
3. `TextDelivery` 只扩展 tellraw；不新增 `host.events` 类型。
4. Provider 配置增加显式 `profile`，构造时把 profile 传给模型；缓存键纳入 profile。
5. 测试用 `FunctionModel` 的 `DeltaThinkingPart` 与 `AgentInfo.instructions`，保持离线。
