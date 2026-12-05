# 实施计划：系统提示词文件化与思考强度配置

## 开工门禁

- [ ] 确认 `prd.md`、`design.md` 与本计划已评审；用户批准后再执行 `task.py start`。
- [ ] 工作区干净；从最新目标分支创建主题分支（建议 `feature/prompt-files-thinking`，目标 `dev`）。
- [ ] 记录测试基线：`pytest -q` 全绿；本次不涉及 Addon，不要求 `pnpm test`。
- [ ] 不修改 `mcbe-ws-sdk`，不改 Addon 事件处理；思考内容不发 DDUI。
- [ ] 不引入真实 LLM / MCBE 网络请求；测试全部使用 `FunctionModel` 与临时目录。

## 里程碑 1 · 提示词文件化

### 1.1 配置模型

- [ ] `config/settings.py`：`AgentConfig` 删除 `instructions`，新增 `prompt_dir: Path = Path("prompts/system")`，并校验非空。
- [ ] 更新 `config.example.json`：删除 `agent.instructions`，加入 `agent.prompt_dir`。
- [ ] 更新本地 `config.json`（不提交）以保持可启动。
- [ ] `tests/test_cli_config_validation.py`：覆盖默认 `prompt_dir`、空字符串失败、旧 `instructions` 被拒绝。

### 1.2 加载器

- [ ] 新增 `services/agent/prompts.py`：`PromptConfigurationError` 与 `load_system_prompt()`。
- [ ] 只读取直接子级 `*.md`，按文件名升序，跳过空文件，双换行拼接。
- [ ] 目录缺失、非目录、无 md、全部空白均给出明确错误。
- [ ] 新增单测：排序、拼接、忽略非 md、空文件跳过、四类错误。

### 1.3 装配与启动边界

- [ ] `build_agent()` 改为显式接收 `instructions`。
- [ ] `AgentApplication.__init__` 加载一次并保存 `_instructions`；`_run()` 的上下文裁剪使用同一字符串。
- [ ] `cli.py serve` 捕获 `PromptConfigurationError`，打印 `❌ 提示词加载失败: ...` 并以 1 退出。
- [ ] 更新 `tests/test_audit_integration.py` 的 `build_agent(settings)` 调用。
- [ ] 新增 `prompts/system/00-identity.md`，内容沿用当前提示词语义。
- [ ] 用 `FunctionModel` + `AgentInfo.instructions` 断言运行期收到 markdown 内容。

### 1.4 提交 1

```text
feat(agent): 从 prompts/system 加载系统提示词

- 删除 agent.instructions
- 新增 prompt_dir 与 markdown 拼接加载器
- 启动时失败并给出明确路径
```

## 里程碑 2 · 思考强度与 ModelSettings

### 2.1 配置

- [ ] `AgentConfig` 新增 `thinking: bool | Literal[...] = True` 与 `show_thinking: bool = False`。
- [ ] `config.example.json` 写入 `thinking: true`、`show_thinking: false`；README 配置表同步。
- [ ] 配置单测：合法字符串/布尔值、非法值失败、默认值断言。

### 2.2 Provider 设置

- [ ] `ModelRegistry.model_settings()` 写入 `thinking` 与 `thinking_summary=show_thinking`。
- [ ] 保留 `request_timeout` / `openai_store` 行为不变。
- [ ] 单测：四种协议实例的设置都包含统一思考字段；`show_thinking` 映射正确。

### 2.3 提交 2

```text
feat(agent): 支持统一思考强度与摘要开关

- agent.thinking 映射到 ModelSettings.thinking
- agent.show_thinking 映射到 thinking_summary
```

## 里程碑 3 · 游戏内思考输出

### 3.1 事件

- [ ] `services/agent/events.py` 新增 `ThinkingDelta` 并加入 `AgentEvent`。
- [ ] `run_agent()` 处理 `ThinkingPart` / `ThinkingPartDelta`，仅在 `show_thinking` 为真时发事件。
- [ ] 思考内容不进入 `partial_text`，不改变 `RunOutcome` 字段。

### 3.2 交付

- [ ] `TextDelivery` 增加思考缓冲、句子/长度刷新、灰色 tellraw 与首段 `思考: ` 前缀。
- [ ] `RunCompleted` / `RunFailed` 前刷新剩余思考。
- [ ] 不发布 `host.events`；DDUI 契约不变。
- [ ] 单测：
  - `show_thinking=true` 时 `Collector` 收到 `ThinkingDelta`，正文仍正常；
  - `show_thinking=false` 时没有 `ThinkingDelta`；
  - `TextDelivery` 的思考只走 tellraw、不进事件总线；
  - 完成/失败路径不丢尾部思考。

### 3.3 提交 3

```text
feat(agent): 在游戏内流式输出思考内容

- 新增 ThinkingDelta
- 灰色 tellraw 分段刷新，默认关闭
```

## 里程碑 4 · Provider profile

### 4.1 配置

- [ ] `ProviderConfig` 新增 `profile: Literal["deepseek"] | None = None`。
- [ ] 校验 `profile` 只用于 OpenAI 兼容协议。
- [ ] `config.example.json` 的 `main` 设置 `"profile": "deepseek"`；其他实例省略。
- [ ] 配置单测：合法值、未知值、协议不匹配。

### 4.2 构造与缓存

- [ ] `providers.py` 引入 `DeepSeekProvider.model_profile` 映射表。
- [ ] `OpenAIChatModel` / `OpenAIResponsesModel` 构造时传入 `profile`。
- [ ] `cache_key()` 纳入 `profile`。
- [ ] 单测：`deepseek-flash` 带 `supports_thinking`、`reasoning_content` 等 profile 属性；缓存键区分 profile。

### 4.3 提交 4

```text
feat(providers): 支持显式 DeepSeek 思考 profile

- providers.<name>.profile 显式选择，不按 base_url 猜测
- 缓存键包含 profile
```

## 里程碑 5 · 文档与最终检查

- [ ] `README.md`：配置表删除 `agent.instructions`，增加 `prompt_dir` / `thinking` / `show_thinking` / `providers.<name>.profile`；说明提示词目录与重启生效。
- [ ] `CLAUDE.md`：配置说明、Key Files 增加 `services/agent/prompts.py`；Agent 约束补充“思考内容默认不输出”。
- [ ] `docs/development.md`：如有 provider 示例，补 `profile` 与 prompt 目录说明。
- [ ] 迁移说明：旧 `agent.instructions` 写入 `prompts/system/00-identity.md`。
- [ ] 全量检查：`pytest -q`；`python cli.py info`；必要时 `python cli.py serve` 做启动冒烟（不连接真实 MCBE）。
- [ ] 代码检查：不新增未使用配置、不复制分片逻辑、不泄露密钥、不改变 DDUI 契约。

## 验收命令

```bash
pytest -q
python cli.py info
# 临时验证启动边界（不连接游戏）：
#   1. 改 agent.prompt_dir 指向不存在目录
#   2. python cli.py serve
#   预期：打印“提示词加载失败”，退出码 1，不监听端口
```

## 回滚点

| 回滚点 | 保留 | 丢弃 |
|---|---|---|
| 提交 1 后 | prompt 文件化 | 思考输出、profile |
| 提交 2 后 | prompt + thinking 设置 | 游戏内思考、profile |
| 提交 3 后 | 游戏内思考 | DeepSeek profile |
| 提交 4 后 | 全部 | — |

每个提交都应独立通过 `pytest -q`；任一里程碑失败时回到上一个提交，不把配置迁移与事件扩展混在一起修。

## 风险处理

- **DeepSeek 模型不支持思考**：`deepseek-chat` 的 profile 为 `supports_thinking=False`；示例中说明只有 `deepseek-flash` / V4 等模型会实际思考。
- **思考刷屏**：本次只提供总开关；若实机不可接受，后续增加字符上限或摘要模式，不改本次契约。
- **Provider 仍返回思考**：`show_thinking=false` 时客户端不转发，最坏情况只是 JSONL 中保留思考字段。
- **旧配置启动失败**：这是预期行为；README 给出一次性迁移步骤，不做静默兼容。
