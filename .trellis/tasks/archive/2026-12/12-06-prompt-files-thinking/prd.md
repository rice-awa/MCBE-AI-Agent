# 系统提示词文件化与思考强度配置

## Goal

把 system prompt 从 `config.json` 的单个字符串迁移到 `prompts/system/*.md`，启动时按文件名顺序拼接加载；新增全局统一的思考强度开关与游戏内思考内容输出；为 provider 增加显式 profile，让默认 DeepSeek 实例能正确使用 pydantic-ai 的思考语义。

## 背景与已确认事实

- 当前 system prompt 硬编码在 `config/settings.py:246` 的 `AgentConfig.instructions`，示例值在 `config.example.json:48`。
- `build_agent()` 在启动时读取一次（`services/agent/agent_core.py:62-72`），上下文裁剪又读取一次（`services/agent/application.py:236`），两处必须使用同一份文本。
- `ModelRegistry.model_settings()`（`services/agent/providers.py:134-142`）目前只设置 `request_timeout` 与 `openai_store`，没有思考配置。
- `run_agent()` 的事件循环（`services/agent/agent_core.py:154-207`）只处理 Text / PartDelta / 工具事件，没有 `ThinkingPart` 分支。
- `TextDelivery`（`services/gateway/delivery.py:117-207`）把事件映射为 `host.events` 与游戏内 tellraw；Addon 对未知事件类型默认忽略（`MCBE-AI-Agent-addon/scripts/bridge/hostSync.ts:548`）。
- 当前安装 `pydantic-ai==2.77.0`，内置统一思考抽象：
  - `ModelSettings.thinking: bool | Literal['minimal','low','medium','high','xhigh','max']`
  - `ModelSettings.thinking_summary: bool`
- 流式思考内容对应 `pydantic_ai.messages.ThinkingPart` / `ThinkingPartDelta`；`FunctionModel` 可用 `DeltaThinkingPart` 在离线测试中模拟。
- DeepSeek 的正确思考语义由 pydantic-ai 的 `DeepSeekProvider` profile 定义（`reasoning_content` 回传、effort 映射、工具轮次要求等）；当前默认 `main` 走通用 `OpenAIProvider` + `base_url`，不会自动获得这些 profile。
- `AgentApplication` 在测试中大量直接构造；规划中的 prompt 加载必须让默认 `Settings()` 在仓库根目录可用，不能要求测试先造配置。

## 已确认决策

1. **Prompt 结构**：`prompts/system/*.md`，按文件名升序拼接；`prompts/` 下保留其他子目录给后续提示词类别。配置项 `agent.prompt_dir` 默认 `prompts/system`。
2. **加载时机**：启动时加载一次，运行期不热重载；修改 markdown 后重启生效。
3. **思考强度**：全局 `agent.thinking`，默认 `true`（交给 provider 决定默认强度）；支持 `false` 与 `minimal/low/medium/high/xhigh/max`。
4. **思考输出**：新增 `agent.show_thinking`，默认 `false`；开启后只输出到游戏内 tellraw，灰色流式逐段显示，不发布 DDUI 事件。
5. **Provider profile**：新增显式 `providers.<name>.profile`，本次支持 `deepseek`；不按实例名或 `base_url` 猜测。
6. **思考落盘**：思考内容继续随 `final.new_messages()` 进入 JSONL；显示开关只影响游戏内输出，不改变历史消息，避免破坏 DeepSeek 工具轮次的思考回传。

## Requirements

### R1. 提示词文件加载

- `AgentConfig` 删除 `instructions`，新增 `prompt_dir: Path = Path("prompts/system")`。
- 新增 `services/agent/prompts.py`：
  - `load_system_prompt(prompt_dir: Path) -> str`；
  - 只读取目录直接子级的 `*.md`，按文件名升序；
  - 去掉每个文件首尾空白，跳过空文件，用两个换行拼接；
  - 目录不存在、不是目录、没有 `.md`、全部为空时抛出 `PromptConfigurationError`。
- `AgentApplication.__init__` 加载一次并保存，`build_agent()` 显式接收 `instructions`；上下文裁剪使用同一份字符串。
- `cli.py serve` 在启动边界捕获 `PromptConfigurationError`，输出明确错误并以退出码 1 结束，不进入网络监听。
- 仓库新增 `prompts/system/00-identity.md`，内容沿用当前 system prompt 语义；后续片段用 `10-`、`20-` 前缀排序。

### R2. 思考强度

- `AgentConfig` 新增：
  - `thinking: bool | Literal['minimal','low','medium','high','xhigh','max'] = True`
  - `show_thinking: bool = False`
- `ModelRegistry.model_settings()` 把 `thinking` 与 `thinking_summary=show_thinking` 写入每轮 `ModelSettings`。
- 非法字符串、空字符串或错误类型在配置加载时失败，并指出 JSON 路径。
- 不新增 per-provider 思考强度覆盖；provider 差异由统一字段与 profile 处理。

### R3. 游戏内思考输出

- `services/agent/events.py` 新增 `ThinkingDelta`（`player_name` / `conversation_id` / `response_id` / `text`），加入 `AgentEvent` 联合类型。
- `run_agent()` 在 `settings.agent.show_thinking` 为真时处理：
  - `PartStartEvent.part` 是 `ThinkingPart` 且 `content` 非空；
  - `PartDeltaEvent.delta` 是 `ThinkingPartDelta` 且 `content_delta` 非空。
- `TextDelivery` 新增独立的思考缓冲与刷新逻辑：
  - 复用句子边界与约 80 字符阈值；
  - 灰色（`§7`）tellraw；
  - 每轮第一次刷新加 `思考: ` 前缀，后续灰色续写；
  - 不发布 `host.events`，不修改 `text.done` / `text.failed` 契约；
  - `RunCompleted` / `RunFailed` 前先刷新剩余思考内容。
- `show_thinking=false` 时不产生 `ThinkingDelta`；即使 provider 仍返回思考内容，也不输出。

### R4. Provider profile

- `ProviderConfig` 新增 `profile: Literal["deepseek"] | None = None`。
- `profile` 只允许用于 `openai-chat-completions` / `openai-responses`；其他协议在配置校验阶段失败。
- `ModelRegistry._build_model()` 在构造 OpenAI 系模型时传入对应 profile：
  - `deepseek` → `DeepSeekProvider.model_profile(config.model)`；
  - 未设置 → 保持当前 provider 默认 profile。
- `ModelRegistry.cache_key()` 纳入 `profile`，避免同一实例改 profile 后复用旧 Model。
- 配置示例中 `main` 显式设置 `"profile": "deepseek"`；其他实例省略。

### R5. 配置、文档与测试

- 更新 `config.example.json`：删除 `agent.instructions`，增加 `prompt_dir` / `thinking` / `show_thinking`；provider 示例增加 `profile`。
- 更新本地 `config.json`（不提交）以保持 `python cli.py serve` 可运行。
- 更新 `README.md` / `CLAUDE.md` 配置表与关键文件说明；迁移说明明确旧 `agent.instructions` 不再接受。
- 离线测试覆盖：
  - prompt 排序拼接、缺失目录、空目录、空文件；
  - `ModelSettings` 包含思考字段；
  - `show_thinking` 开/关时 `ThinkingDelta` 的有无；
  - `TextDelivery` 灰色流式输出且不向事件总线发布思考；
  - `profile=deepseek` 模型 profile 属性与缓存键；
  - 配置非法值在启动/校验阶段失败。

## Acceptance Criteria

- [ ] 删除 `agent.instructions` 后，`Settings` 不再包含该字段；旧配置含该字段时启动失败并给出可理解的错误。
- [ ] 在仓库根目录把 `prompts/system/*.md` 改名为不同顺序，加载结果按文件名升序变化。
- [ ] `prompts/system` 缺失、为空或全部空白时，`python cli.py serve` 在监听前退出并打印提示词错误。
- [ ] Agent 实际请求携带 markdown 拼接后的 instructions；上下文裁剪预算按同一文本扣减。
- [ ] `agent.thinking` 的每种合法值都进入 `ModelSettings`；默认值为 `true`。
- [ ] `agent.show_thinking=false` 时，即使 `FunctionModel` 产出 `DeltaThinkingPart`，也不会向游戏内发送思考文本。
- [ ] `agent.show_thinking=true` 时，思考内容在正文前以灰色流式 tellraw 出现，DDUI 事件流中没有思考类型。
- [ ] `providers.main.profile="deepseek"` 构造出的模型带 DeepSeek thinking profile；缓存键包含 profile。
- [ ] `pytest -q` 全绿，不请求真实 LLM、Minecraft 或外部网络。

## Non-Goals

- 不做 DDUI 思考内容展示或新的 `host.events` 思考事件。
- 不做提示词热重载、模板变量、条件片段或多语言提示词。
- 不做 per-provider 思考强度覆盖。
- 不新增第五种 provider protocol，不修改 `mcbe-ws-sdk`。
- 不清理 JSONL 中的 ThinkingPart，也不改变失败轮次的落盘语义。
- 不调整现有 `text.delta` / `text.done` / `text.failed` 契约。

## Risks / Open Questions

- DeepSeek 的实际思考能力取决于模型 id：`deepseek-chat` 的 profile 标记为 `supports_thinking=False`，`deepseek-flash/v4` 才默认思考；配置示例要避免让用户误以为所有 DeepSeek 模型都会思考。
- 灰色流式思考可能显著增加聊天条数；本次不做截断或折叠，后续可按需增加 `show_thinking` 的 `max_chars` 或摘要模式。
- 部分 provider 在 `thinking_summary=false` 时仍可能返回思考内容；客户端已用 `show_thinking` 二次拦截。
- 提示词目录路径相对当前工作目录；与现有 `storage.*` 行为一致，不额外解析项目根。
