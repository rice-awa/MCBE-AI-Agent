# 设计：系统提示词文件化与思考强度配置

## 总原则

- 保持 `Settings → AgentApplication → Agent` 的现有边界；提示词只解析一次，Agent 构造与上下文裁剪共用同一份文本。
- 思考强度使用 pydantic-ai 2.77 的统一抽象（`ModelSettings.thinking` / `thinking_summary`），不手写各厂商参数。
- 显示层只扩展游戏内 tellraw，不改变 DDUI 的 `host.events` 契约。
- Provider 差异用显式配置表达，不按实例名或 `base_url` 猜测。
- 不做旧 `agent.instructions` 的兼容读取；启动错误要能直接指出新配置。

## 1. 提示词加载

### 1.1 配置模型

`config/settings.py`：

```python
class AgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt_dir: Path = Path("prompts/system")
    thinking: bool | Literal["minimal", "low", "medium", "high", "xhigh", "max"] = True
    show_thinking: bool = False
    # 其余字段保持
```

- 删除 `instructions`。
- 路径相对当前工作目录，与 `storage.conversations_dir` 的现有行为一致。
- `prompt_dir` 允许为空字符串吗？不允许：`field_validator` 拒绝空白并转成 `Path`。

### 1.2 加载器

新增 `services/agent/prompts.py`：

```python
class PromptConfigurationError(ValueError):
    """提示词目录/内容不可用。"""


def load_system_prompt(prompt_dir: Path) -> str:
    if not prompt_dir.is_dir():
        raise PromptConfigurationError(
            f"prompt directory not found: {prompt_dir}; set agent.prompt_dir"
        )
    files = sorted(prompt_dir.glob("*.md"))
    if not files:
        raise PromptConfigurationError(
            f"no *.md files in prompt directory: {prompt_dir}"
        )
    chunks: list[str] = []
    for file in files:
        text = file.read_text(encoding="utf-8").strip()
        if text:
            chunks.append(text)
    if not chunks:
        raise PromptConfigurationError(
            f"all prompt files are empty: {prompt_dir}"
        )
    return "\n\n".join(chunks)
```

- 只读直接子级，不递归；`prompts/` 下的其他子目录留给后续提示词类别。
- 不把文件名写进 system prompt，避免文件名影响模型语义。
- 文件读取异常（权限、编码）原样向上抛，但 `cli.py serve` 统一转成启动错误。

### 1.3 装配

```python
# services/agent/agent_core.py
def build_agent(settings: Settings, *, instructions: str) -> Agent[AgentDeps, str]:
    return Agent(
        name=AGENT_NAME,
        deps_type=AgentDeps,
        output_type=str,
        instructions=instructions,
        tools=[get_player_snapshot],
        retries=settings.agent.agent_retries,
    )
```

```python
# services/agent/application.py
class AgentApplication:
    def __init__(...):
        self._settings = settings
        self._instructions = load_system_prompt(settings.agent.prompt_dir)
        ...
        self._agent = build_agent(settings, instructions=self._instructions)
```

`_run()` 中：

```python
trimmed = await trim_history_with_model(
    history,
    ...,
    instructions=self._instructions,
)
```

`tests/test_audit_integration.py` 的 `build_agent(settings)` 改为传入测试用 instruction 字符串。

### 1.4 启动失败边界

`cli.py serve` 在 `asyncio.run(_run(settings))` 外层捕获 `PromptConfigurationError`：

```python
except PromptConfigurationError as exc:
    click.echo(f"❌ 提示词加载失败: {exc}", err=True)
    raise SystemExit(1) from exc
```

这样目录缺失/为空时不会先启动网络监听；错误信息直接给出目录路径和 `agent.prompt_dir`。

### 1.5 仓库默认内容

新增 `prompts/system/00-identity.md`，内容沿用当前 `AgentConfig.instructions` 的提示词语义。后续片段建议用 `10-tools.md`、`20-style.md` 等数字前缀控制顺序；加载器只按文件名排序，不解释前缀含义。

## 2. 思考强度

### 2.1 ModelSettings

`services/agent/providers.py`：

```python
def model_settings(self, provider_name: str | None = None) -> ModelSettings:
    config = self.provider_config(provider_name)
    settings: dict[str, Any] = {
        "request_timeout": config.timeout,
        "thinking": self._settings.agent.thinking,
        "thinking_summary": self._settings.agent.show_thinking,
    }
    if config.protocol in _OPENAI_PROTOCOLS:
        settings["openai_store"] = False
    return cast(ModelSettings, settings)
```

- `thinking=True` 表示使用 provider 的默认强度；`False` 表示关闭，或在不能关闭的模型上使用最低档。
- `thinking_summary` 与 `show_thinking` 绑定：关闭时不请求可读思考内容；开启时请求摘要/原文。
- 不发送 `openai_reasoning_effort` 等厂商字段；统一字段由 pydantic-ai 翻译。

### 2.2 配置校验

`thinking` 使用 `bool | Literal[...]`。Pydantic v2 的 union 校验会拒绝 `"foo"`、`""` 与数字；错误信息自然带 JSON 路径。`show_thinking` 为严格 bool。

## 3. 思考内容输出

### 3.1 Agent 事件

`services/agent/events.py`：

```python
@dataclass(frozen=True, slots=True)
class ThinkingDelta:
    player_name: str
    conversation_id: str
    response_id: str
    text: str


AgentEvent = TextDelta | ThinkingDelta | ToolStatus | RunCompleted | RunFailed
```

### 3.2 `run_agent` 事件循环

在现有 `PartStartEvent` / `PartDeltaEvent` 分支内，先判断思考类型：

```python
from pydantic_ai import ThinkingPart, ThinkingPartDelta

if isinstance(event, PartStartEvent):
    part = getattr(event, "part", None)
    if (
        isinstance(part, ThinkingPart)
        and part.content
        and settings.agent.show_thinking
    ):
        await _emit(sink, ThinkingDelta(..., text=part.content))
    elif isinstance(part, TextPart) and part.content:
        ...
elif isinstance(event, PartDeltaEvent):
    delta = getattr(event, "delta", None)
    if (
        isinstance(delta, ThinkingPartDelta)
        and delta.content_delta
        and settings.agent.show_thinking
    ):
        await _emit(sink, ThinkingDelta(..., text=delta.content_delta))
    elif isinstance(delta, TextPartDelta) and delta.content_delta:
        ...
```

- `show_thinking=false` 时完全不发事件，即使 provider 返回思考内容。
- 思考内容不进入 `partial_text`；失败审计仍只记录可见正文，保持现有语义。
- 不把思考内容单独累计到 `RunOutcome`；它随 `final.new_messages()` 进入 JSONL。

### 3.3 游戏内交付

`services/gateway/delivery.py` 增加独立缓冲，避免思考与正文交叉刷新：

```python
_THINKING_COLOR = "§7"
_THINKING_PREFIX = "思考: "

class TextDelivery:
    def __init__(...):
        ...
        self._thinking_pending = ""
        self._thinking_started = False

    async def _on_thinking(self, event: ThinkingDelta) -> None:
        self._thinking_pending += event.text
        if self._should_flush(event.text):
            await self._flush_thinking()

    async def _flush_thinking(self) -> None:
        if not self._thinking_pending:
            return
        text, self._thinking_pending = self._thinking_pending, ""
        prefix = "" if self._thinking_started else _THINKING_PREFIX
        self._thinking_started = True
        await self._send_tellraw(f"{prefix}{text}", _THINKING_COLOR)
```

- 复用现有 `_should_flush()` 的句子边界与 `_FLUSH_THRESHOLD`。
- `_on_completed` / `_on_failed` 先 `await self._flush_thinking()`，再处理正文/失败。
- 不调用 `_publish()`；DDUI 完全看不到思考事件，Addon 不需要改动。
- 每轮首次思考加 `思考: ` 前缀；若思考被拆成多条 tellraw，后续只发灰色正文，避免重复前缀。

## 4. Provider profile

### 4.1 配置

```python
ProviderProfile = Literal["deepseek"]


class ProviderConfig(BaseModel):
    ...
    profile: ProviderProfile | None = None

    @model_validator(mode="after")
    def _profile_protocol(self) -> "ProviderConfig":
        if self.profile is not None and self.protocol not in {
            "openai-chat-completions",
            "openai-responses",
        }:
            raise ValueError(
                "provider profile is only supported for OpenAI-compatible protocols"
            )
        return self
```

### 4.2 构造

`services/agent/providers.py`：

```python
from pydantic_ai.providers.deepseek import DeepSeekProvider

_PROFILE_FACTORIES = {
    "deepseek": DeepSeekProvider.model_profile,
}


def _model_profile(config: ProviderConfig) -> ModelProfile | None:
    if config.profile is None:
        return None
    return _PROFILE_FACTORIES[config.profile](config.model)
```

`_build_model()` 把 profile 传给 OpenAI 系模型：

```python
profile = _model_profile(config)
return OpenAIChatModel(config.model, provider=chat_provider, profile=profile)
return OpenAIResponsesModel(config.model, provider=responses_provider, profile=profile)
```

- `DeepSeekProvider.model_profile()` 是静态方法，只取 profile，不改变 transport；仍然使用项目自己的 `OpenAIProvider` 与 `httpx2.AsyncClient`。
- 不根据 `base_url` 或实例名自动选择 DeepSeek；只有显式 `profile: "deepseek"` 才应用。
- profile 只影响模型语义（思考字段、回传、工具限制），不影响端点与鉴权。

### 4.3 缓存键

```python
return (
    name,
    config.protocol,
    config.model,
    config.base_url or "",
    config.timeout,
    config.profile or "",
    _credential_fingerprint(config.api_key),
)
```

避免同一实例在运行期改 profile 后复用旧 Model。运行期配置本身不热更新，但测试与未来扩展需要键完整。

## 5. 数据流

```text
prompts/system/*.md
      │ 启动时 load_system_prompt()
      ▼
AgentApplication._instructions ──┬─> build_agent(instructions=...)
                                 └─> trim_history_with_model(instructions=...)
                                          │
AgentModelSettings: thinking / thinking_summary
      │
      ▼
pydantic-ai run_stream_events
      ├─ ThinkingPart/Delta ──> ThinkingDelta ──> TextDelivery ──> 灰色 tellraw
      ├─ TextPart/Delta ──────> TextDelta ──────> TextDelivery ──> 绿色 tellraw + host.events
      └─ Tool events ─────────> ToolStatus ─────> TextDelivery ──> host.events
```

## 6. 测试设计

### 6.1 提示词

- 用 `tmp_path` 建 `00-a.md`、`10-b.md`、空文件、非 md 文件，断言拼接顺序与内容。
- 缺失目录、空目录、全部空白文件分别抛 `PromptConfigurationError`。
- 用 `FunctionModel` + `AgentInfo.instructions` 断言运行期收到拼接后的文本。

### 6.2 思考设置

- `Settings(agent={"thinking": "high", "show_thinking": True})` → `registry.model_settings()` 包含 `thinking="high"` 与 `thinking_summary=True`。
- 默认值：`thinking=True`、`show_thinking=False`。
- 非法 `thinking` 值在 `Settings.model_validate()` 阶段失败。

### 6.3 思考流

- `FunctionModel` 的 `stream_function` 先 yield `{0: DeltaThinkingPart(content="思考")}`，再 yield `"答案"`。
- `show_thinking=True`：`Collector` 收到 `ThinkingDelta` 且文本为“思考”，随后收到正文。
- `show_thinking=False`：没有 `ThinkingDelta`，但正文正常。
- `TextDelivery` 单测：`ThinkingDelta` 只调用 tellraw（灰色），不向 `ConnectionEventBus` 发布；完成/失败前刷新剩余思考。

### 6.4 Provider profile

- `profile="deepseek"`、`model="deepseek-flash"` 构造 `OpenAIChatModel`，断言其 profile 含 `supports_thinking=True`、`openai_chat_thinking_field="reasoning_content"`。
- 同一实例不同 profile 产生不同缓存键；未设置 profile 时行为与现有测试一致。
- `profile` 配到 Anthropic/Google 协议时配置校验失败。

## 7. 兼容与回滚

- 旧 `config.json` 含 `agent.instructions` 时，因 `extra="forbid"` 启动失败；错误信息会带上字段路径。README 给出迁移方法：把该字符串写入 `prompts/system/00-identity.md`。
- 本地 `config.json` 不提交，但实现时同步更新，保证 `python cli.py serve` 可直接运行。
- 回滚点：
  1. 只移除 `agent.instructions` 并引入 prompt loader；
  2. 只增加 `thinking` / `thinking_summary`；
  3. 只增加游戏内思考输出；
  4. 只增加 provider profile。
- 每一步都可以独立通过 `pytest -q`，避免把配置迁移、事件扩展与 profile 变更绑成一个不可回滚的大提交。
