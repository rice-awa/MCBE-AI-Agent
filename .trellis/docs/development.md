# 开发指南

面向本仓库开发者的指南。协作与 Git 规范见 [`AGENTS.md`](../../AGENTS.md)。

[开发导航](../README.md) · [架构与会话](architecture.md) · [测试与验收](testing.md)

## 环境准备

- Python 3.11+，建议使用虚拟环境
- 依赖安装：`pip install -r requirements.txt`
- [requirements.txt](../../requirements.txt) 中的 `pydantic-ai` 与 `pydantic-ai-harness` 按各自声明的
  `pydantic-ai-slim` 依赖配对，升级时确认两者要求的版本一致。
  Harness 提供上下文压缩、系统提醒、技能加载和工作区文件工具。许可见 [NOTICE](../../NOTICE)。
- 升级 `mcbe-ws-sdk` 时只改 `requirements.txt` 的固定版本。先确认对应的 SDK 标签和 wheel 已发布，
  再按[构建指南](../../docs/build-addon.md)检出同版源码。CI、发布构建和 wheel 契约检查共用这个版本。
- 配置初始化：`python cli.py init`（生成 `config.json` 与 `.env`，均不入库）

常用命令：

```bash
python cli.py init                     # 初始化配置
python cli.py info                     # 查看 provider 实例与摘要
python cli.py test-provider main       # 用一次真实请求测试 provider
python cli.py serve                    # 启动 Host + Agent
pytest                                 # 运行测试
ruff check .                           # 静态检查（以仓库配置为准）
```

## 目录速览

| 路径 | 职责 |
|------|------|
| `cli.py` | 应用入口；组装 `HostGatewayServer` + `AgentApplication` |
| `config/settings.py` | `config.json` 加载、provider 实例、Agent/流控/存储/Logfire 配置 |
| `config/observability.py` | Logfire 初始化、审计接入与 instrumentation（Pydantic AI / httpx / 日志） |
| `core/session.py` | 连接 / 玩家运行时标识；认证与 active 会话挂在玩家上 |
| `services/gateway/` | MCBEWS/2 适配：server / hook / business / delivery / auth / session store |
| `services/gateway/settings_map.py` | 将服务配置映射到 SDK 设置 |
| `services/gateway/commands/` | 内置命令清单、SDK 首词注册、参数解析、访问条件与帮助用法 |
| `services/gateway/command_handlers.py` | 游戏内命令动作、帮助输出、会话、模型切换与广播管理 |
| `services/gateway/broadcast.py` | 广播策略持久化、`BroadcastSink` 包装器与管理员判定 |
| `services/agent/` | Model registry、摘要式压缩 / 上下文裁剪、Agent 内核、AgentApplication |
| `services/agent/compaction.py` | 摘要式上下文压缩：惰性触发、尾部轮次保留、摘要落盘与失败降级 |
| `services/agent/reminders.py` | `<system-reminder>` 注入通道：去重 / 优先级 / 预算、渲染与持久化前剔除 |
| `services/agent/error_feedback.py` | 上一轮失败/取消/超时的终态缓存与 `volatile` 提醒渲染 |
| `services/agent/steering.py` | 回合中途消息：`SteerInbox` 与注入当前 run 的 `SteeringCapability` |
| `services/gateway/broadcast.py` | AI 消息广播：策略持久化与 `BroadcastSink` sink 包装 |
| `services/agent/tools/` | 工具定义（`deps` / `world` / `command` / `wiki`）与 `manager.py` 的 `ToolManager` 注册表 |
| `services/agent/prompts.py` | 加载 `agent.system_prompt_file` 指定的单个文件；启动时读取一次 |
| `services/agent/history.py` | JSONL 会话存储：meta 头、轮次追加、数字 ID、列表与历史读取 |
| `prompts/system.md` | 系统提示词单文件（启动时读取一次，不热重载） |
| `services/auth/jwt_handler.py` | 按玩家名签发 / 校验 / 持久化 / 滑动续期 JWT |
| `MCBE-AI-Agent-addon/` | Minecraft 行为包 + 资源包（含 DDUI，构建见其 README） |
| `tools/audit_viewer.py` | 本地审计平台启动入口：轨迹界面、请求详情与 SSE |
| `tools/audit/trajectory.py` | 纯函数：请求 + span + 消息 → 有序轨迹步骤 |
| `data/conversations_v2/` | 按玩家分目录的 `.jsonl` 会话（不入库） |
| `data/tokens.json` | 按玩家索引的 JWT 持久化文件（不入库） |
| `docs/` | 使用与部署指南（Termux、审计平台） |
| `.trellis/` | [开发指南、规范、设计与任务](../README.md) |

## 添加新的 LLM Provider 实例

Provider 实例写在 `config.json` 的 `providers` 下，字段为
`protocol` / `model` / `api_key` / `base_url` / `timeout` / `context_window` /
`thinking`。实例的 `thinking` 省略或为 `null` 时继承 `agent.thinking`，显式 `false` 请求关闭。
`Settings.thinking_for(name)` 是统一解析入口，供 CLI 和 `ModelRegistry.model_settings` 共用。

OpenAI 兼容协议按模型 ID 选择适配器，不按实例名或 `base_url` 猜测。标准 DeepSeek ID 用
`DeepSeekProvider`，带 `组织/模型` 前缀的自定义网关模型用 `OpenAICompatibleProvider`，
由 Pydantic AI 处理模型能力和思考回传。旧 `vendor` 仅支持 OpenAI 兼容协议的 `deepseek`，优先于自动选择。旧 `profile` 字段不再接受。

`protocol` 只接受：

- `openai-chat-completions`
- `openai-responses`
- `anthropic-messages`
- `google-generate-content`

实例名只是身份；第三方服务通过 `base_url` 与所选协议接入。`services/agent/providers.py`
的 `ModelRegistry` 显式构造 Model 与 Provider，不使用实例名拼 `vendor:model` 字符串。
原生 Ollama 已删除；需要 Ollama 时按 OpenAI 兼容协议显式配置。

`gpt-6.3-astra` 使用 `openai-responses` 且指定 `base_url` 时，`ModelRegistry.model_settings`
提供固定的 `prompt_cache_key`，帮助网关把相同前缀路由到同一缓存。该键不含玩家或会话信息；
历史仍由本地逐次发送，实际命中量以网关报告的缓存读取 token 为准。

## 添加一个只读世界能力

1. 产品 Addon 用 `registerCapability("method.name", handler)` 注册；
2. Host 在对应业务层通过 `server.v2.request(connection_id, "method.name", params)` 调用；
3. 在 `services/agent/tools/` 包内新增或扩展工具模块，把结构化结果交给模型；
4. 在 `services/agent/tools/manager.py` 的 `TOOL_REGISTRY` 登记一行（`ToolSpec.name`
   必须等于工具函数的 `__name__`）；`build_agent` 从 `ToolManager` 取工具，不需要改
   `agent_core.py`；
5. 工具必须区分「不可用 / 未执行 / 失败 / 结果未知」，不要返回预格式化字符串；
6. 需要默认关闭时把工具名写进 `agent.disabled_tools`；`agent.enabled_tools` 存在时以它
   为准。两者都只在配置期生效，改完重启。

写入或高权限能力需要先设计审批、超时、失败与回退语义，再接入工具层。

## 审计

本地审计由 `config/observability.py` 接入，数据写入 `logfire.audit_db`（默认
`data/audit.sqlite3`）。审计仍以「一轮 Agent run = 一条 request = 一个 trace」为粒度；
`tools/audit/trajectory.py` 在其上纯函数拼出有序轨迹步骤（`user` / `model` / `think` /
`tool` / `sub` / `answer` / `error` / `compact` / `remind`），前端按 `(player, conversation)` 聚合
会话、按轮次展示账本，并在右侧抽屉里查看单步详情。工具调用与正文增量以步骤级事件
（`record_step_event`）在 span 结束前就通过 SSE 推出；摘要式压缩另发
`step.compaction_started` / `step.compaction_finished` / `step.compaction_failed`，并在
轨迹中生成 `compact` 步骤。失败轮次会记录错误码、错误消息和已流出的部分输出，取消统一
落 `CANCELLED`。

数据模型、HTTP API、前端结构与测试说明见
[`docs/audit-platform.md`](../../docs/audit-platform.md)；启动方式：

```bash
python cli.py serve --audit          # Host + 审计前端
python tools/audit_viewer.py         # 单独启动查看器
```
