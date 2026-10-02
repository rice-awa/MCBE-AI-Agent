# 实施计划（不执行）

## 进入实施的门禁

- [x] 用户确认 C1：不考虑向下兼容，要求同步新版配置；PRD 与设计按四协议单一契约收敛。
- [ ] 展示最终计划，取得后续消息中明确的实施批准；本轮不可 `task.py start`。
- [ ] 实施前重新检查 `git status --short` / worktree，保留已提交的计划；从最新 origin/dev 建 `feature/llm-api-protocols`，按仓库规范隔离开发。本轮只在 dev 提交计划文档，不启动实现。
- [ ] 重读 backend specs 和本任务 research；检查实际 PydanticAI/SDK 版本仍符合 1.94.x，不直接套用 main / 2.x 文档。

## P1：新版配置契约

- [ ] 先补 `tests/test_json_settings.py`、`tests/test_cli_config_validation.py`：单自定义实例、四协议、多实例同模型、无旧厂商项、旧配置/旧扁平字段被拒绝、所有实例必填 protocol（含禁用项及旧厂商名）、拒绝 ollama-native、未知协议、未知默认、禁用默认、空 key、环境变量引用、禁用占位、URL/timeout/context_window 校验。
- [ ] 在 `config/settings.py` 集中声明协议枚举和规范化实例模型，替换固定 Literal/必填厂商路径/展平分支；保留非 provider 配置语义。
- [ ] 删除厂商专属扁平 Settings 字段和构造兼容入口，消费者及测试夹具统一新集合；拒绝旧字段而非静默忽略，不实现迁移层；metadata_provider 与实例 ID 分离，显式上下文值优先。
- [ ] CLI 的错误仅输出脱敏的字段路径/原因，不能展示包含密钥的 Pydantic 原始输入。
- [ ] P1 验收：A2、A3 的配置部分，新配置通过、旧配置准确报错并提示同步新版示例。

## P2：原生 Model 工厂与生命周期

- [ ] 在 `tests/test_agent_provider_lifecycle.py` 增加四协议构造分派、协议与实例名无关、自定义端点测试；删除旧 DeepSeek 名称特判和原生 Ollama 的实现及对应保留行为断言，改测它们没有隐藏协议/端点默认。
- [ ] 扩展现有 registry；四种 Model 显式创建，各 Provider 注入 api_key/base_url/http_client；不写自定义网络协议转换。
- [ ] 扩展缓存有效配置指纹，检查构建失败回收、重复 shutdown、关闭异常、所有权和取消行为。
- [ ] 更新 `config/redaction.py` 的 Gemini key 识别，并覆盖 URL/错误/headers；SSE hook 不能预读流。
- [ ] P2 验收：A1 构造部分、A6、A8；不增加框架主版本升级。

## P3：运行时消费者贯通

- [ ] 修改 `services/agent/core.py` 默认 Agent 模型初始化，移除实例字符串推断路径；请求前 token 计数改为协议/端点能力判定。
- [ ] 检索 `services/agent/worker.py`、上下文压缩、运行时 Harness 反馈及其他 LLM 调用，统一使用规范化配置和 registry，避免只修主聊天。
- [ ] 验证 ModelMessage 的跨协议/同族跨端点历史，Responses 无服务端自动接续；若需要清理私有状态，先增加失败用例再做最小边界处理。
- [ ] 保持实例选择、日志和 AgentDependencies 一致；玩家切换保留显式 player_name，确保两名玩家并发不互换实例/历史。
- [ ] P3 验收：A4、A5、A7 的运行时部分。

## P4：用户入口与文档

- [ ] `cli.py` 移除固定 Choice，info 展示协议；离线 test-provider 文案准确，新增显式 --live 且关闭资源。
- [ ] 检查 `services/gateway/command_handlers.py` 与 `services/agent/tools.py` 列表来源，支持任意配置实例；不改工具目录或 UI 协议。
- [ ] 更新 `config.example.json`、`.env.example`、README、CLAUDE；同步所有示例和测试夹具，说明规范协议值、base_url 分协议语义、配置破坏性变更、手动同步和回滚步骤。
- [ ] 如确认形成项目级稳定契约，实施完成后更新 `.trellis/spec/backend/configuration-and-secrets.md`；计划阶段不提前把建议写成全局规范。
- [ ] P4 验收：A7、A9；核查示例不含真实凭据，不修改用户配置。

## P5：离线契约测试与验收

新增建议文件 `tests/test_agent_protocol_contracts.py`，以真实 PydanticAI Model + SDK + httpx.MockTransport 验证序列化，不仅 mock 构造器。

| 维度 | 必须覆盖 |
| --- | --- |
| 请求协议 | Chat /chat/completions；Responses /responses；Anthropic Messages；Google generateContent 与 streamGenerateContent；自定义 base path 不被错误追加/吞掉 |
| 响应与工具 | 普通文本、流式文本、分片工具 JSON、工具结果后的最终文本、多工具回合；无游戏副作用的测试工具 |
| 失败与取消 | 401/429/5xx、超时、流中断、错误 JSON；保留现有有界重试，不跨协议重试，不重复执行已完成工具 |
| 历史 | 四协议之间 12 个有向切换组合，文本与工具回合；Responses → Responses 不同端点；历史裁剪/摘要；私有 reasoning 状态降级 |
| 会话 | 同连接两名玩家各自选实例并发聊天；切换失败不污染已选实例、历史或另一名玩家 |
| 安全与生命周期 | 凭据隔离、URL 和 headers 脱敏、取消后连接可用、退出关闭、raw SSE 日志不消费流 |
| 能力 | Anthropic/Google 官方预计数；自定义端点保守禁用；Chat/Responses 1.94 不预计数；显式 token 限制不因改造消失 |

实施阶段建议按以下顺序运行；本轮未执行这些产品测试：

```bash
.venv/bin/python -m pytest tests/test_json_settings.py tests/test_cli_config_validation.py tests/test_agent_provider_lifecycle.py
.venv/bin/python -m pytest tests/test_agent_protocol_contracts.py
.venv/bin/python -m pytest tests/test_agent_worker.py tests/test_queue_context.py tests/test_agent_trace.py
.venv/bin/python -m pytest
```

仓库已有 ruff/mypy 配置；工具已安装时针对变更文件运行，记录既有失败，不把无关修复混入任务。Addon/SDK 未改动时不强制新增它们的构建范围。

## P6：可选真实端点验证

- [ ] 默认 pytest 标记仍排除 live；真实端点由使用者提供并明确允许付费请求后执行。
- [ ] 四个目标协议各做一次文本调用和一次无副作用工具回合；流式也需实际验证。CLI --live 仅验证文本，不能代替工具契约测试。
- [ ] 不使用真实游戏世界工具，不改用户 config.json，不保存完整聊天或密钥；记录实例/协议/模型/实际版本与成功或失败原因。
- [ ] 缺凭据的协议标记“离线通过、真实端点未验证”，不得推断上游一定兼容。

## 风险与回滚检查点

- 配置切换：P1 单独保持可审查，尤其所有实例必填协议、禁用占位与环境变量插值顺序；旧配置应失败且错误可操作，不做兼容读取或自动重写。
- 工具历史：以已有存储格式为基准，仅对发送副本处理厂商私有状态；不能丢弃工具结果解决序列化报错。
- 协议工厂：移除 DeepSeek 名称特判及原生 Ollama 是有意的破坏性变更；新示例必须写明第三方端点，不让沿用旧实例名的用户误向官方默认端点发送请求。
- SDK 生命周期：特别核查 Google client 的同步/异步资源与注入 httpx 所有权。
- 发布前保留旧配置；回滚需要代码与配置成对恢复。实现、测试、文档同一主题分支，PR 目标 dev，不直接合入 master。

## 当前完成情况

仅完成代码/文档证据阅读、本地 1.94.0 签名检查和计划撰写；未实施上述任一阶段、未运行真实 LLM 请求、未运行产品测试。
