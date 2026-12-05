# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

MCBE AI Agent 是一个 Minecraft Bedrock Edition AI 聊天机器人服务器，基于 Pydantic AI 2.x 构建。

- **Python**: 3.11+
- **框架**: `pydantic-ai==2.77.0`, `pydantic>=2.0`
- **SDK**: `mcbe-ws-sdk==0.3.1`（MCBEWS/2 线协议；只消费公开 API，不修改 SDK 源码）
- **主要依赖**: click, httpx, httpx2, PyJWT, structlog, websockets

架构由 MCBEWS/2 传输层与 Pydantic AI Agent 内核组成。旧 MCBEWS/1、Runtime Harness、
独立审批流、写世界工具、模板/变量、MCP、Wiki、Trace 均已删除，不提供兼容层；新增能力按
现有工具与业务方法契约扩展。

## Common Commands

```bash
python cli.py init                     # 从示例生成 config.json 与 .env
python cli.py info                     # 查看 provider 实例与配置摘要
python cli.py test-provider <name>     # 用一次真实请求测试 provider
python cli.py serve [--dev] [--audit]  # 启动 Host + Agent（--audit 同时开审计前端）
pytest                                 # 运行离线测试
cd MCBE-AI-Agent-addon && pnpm test    # Addon 测试
cd MCBE-AI-Agent-addon && pnpm build   # Addon 构建（含 protocol:check）
```

## Architecture

```text
Minecraft 客户端（原生聊天 / DDUI，MCBEWS/2）
      │ mcbews:negotiate_v2 / mcbews:packet_v2 / stream/1
      ▼
McbeServer（mcbe-ws-sdk）
  ├─ ConnectionHook（五个钩子：connect/disconnect/message/command/error）
  ├─ ResponseSink + McbeOutboundDelivery（出站 tellraw / 分片）
  └─ server.v2（V2Bridge：request / notify / stream / registry）
      ▼
HostGatewayServer（services/gateway/）
  ├─ HostBusiness：host.chat.submit / host.session.request / host.events
  ├─ HostCommandHandlers：游戏内命令
  ├─ HostSessionStore：登录态 + 每玩家会话
  └─ V2SnapshotGateway → server.v2.request("get_player_snapshot")
      ▼
AgentApplication（services/agent/application.py）
  ├─ 每玩家串行队列 + 取消 + generation token
  ├─ 历史加载 / 整轮裁剪 / 保存
  └─ Agent 内核（run_stream_events）+ 工具集合
      ▼
ModelRegistry（四个显式协议）→ OpenAI / Anthropic / Google 端点
```

核心设计：

- **单一线协议**: 只有 MCBEWS/2。禁止 MCBEWS/1 双栈、V1 fallback、旧路由或旧 Addon 兼容。
- **非阻塞钩子**: 钩子内禁止 await LLM 或桥 RTT；一律 `asyncio.create_task`。
- **会话隔离**: 身份只用 `event.sender` / 显式 `player_name`；历史、锁、上下文按
  `(connection_id, player_name, conversation_id)` 分桶。禁止用 `ConnectionState.player_name` 做业务分支。
- **Gateway 与 Agent 分离**: Gateway 管连接、身份、路由、交付、分片；Agent 不导入 SDK DTO、
  DDUI 类型或分片逻辑。
- **类型安全**: Pydantic 模型用于配置、事件、工具结果和会话结果，extra 字段默认拒绝。
- **Provider 实例**: `config.json` 的 `providers` 是命名实例，实例名只是身份；每个实例显式声明
  `protocol`（`openai-chat-completions` / `openai-responses` / `anthropic-messages` /
  `google-generate-content`）。第三方服务通过 `base_url` 接入。

## Agent 约束

- 工具在 `services/agent/tools.py` 注册，内置只读工具 `get_player_snapshot`。新增只读能力
  直接扩展；写入、Shell、SubAgent、Code Mode 等有副作用或高权限能力必须先设计审批、超时与
  失败语义，不能作为普通工具直接暴露。
- 上下文管理为整轮裁剪：保留 tool-call/result 配对，至少保留最新一轮；预算 =
  `context_window - context_output_reserve_tokens - instructions`；不做自动摘要。
- 成功只来自 `AgentRunResultEvent`；超时、取消、usage limit、异常都转成明确的终止状态。
- 离线测试用 `FunctionModel`，不要请求真实付费 API。

## Flow Control

出站长文本由 SDK `McbeOutboundDelivery` 分片，避免 MCBE 拒绝超长 `commandRequest`。宿主侧
不要再手写 `commandLine` 分片。

`config.json` → `flow_control`：

- `command_line_byte_budget`（默认 461；项目实测兼容预算，不是官方 API 上限）
- `max_chunk_content_length`（默认 400）
- `chunk_sentence_mode`（默认 true）
- `chunk_delays.tellraw / scriptevent`

文本流（`stream/1`）的增量由 `services/gateway/delivery.py` 合并、按句/长度刷新，完成帧只发
一次 `text.done` 与 usage；失败发 `text.failed`。

## Key Files

| File | Purpose |
|------|---------|
| `cli.py` | 应用入口；组装 `SnapshotBinding` + `AgentApplication` + `HostGatewayServer` |
| `config/settings.py` | Pydantic Settings；provider 实例、Agent/流控/存储/日志/Logfire 配置 |
| `config/observability.py` | Logfire 初始化：Pydantic AI / httpx instrumentation、日志转发与隐私开关 |
| `core/session.py` | 连接/玩家运行时标识与 conversation id 规范化 |
| `services/gateway/server.py` | `HostGatewayServer`：SDK Facade 生命周期 |
| `services/gateway/hook.py` | `HostConnectionHook`：五个连接钩子（非阻塞） |
| `services/gateway/business.py` | `host.chat.submit` / `host.session.request` / `host.events` |
| `services/gateway/delivery.py` | 文本流增量合并与 tellraw 发送 |
| `services/gateway/command_handlers.py` | 游戏内命令业务 |
| `services/gateway/session_store.py` | 宿主会话 / 登录态 / 玩家桶 |
| `services/gateway/agent_gateway.py` | `V2SnapshotGateway`：get_player_snapshot 适配 |
| `services/agent/application.py` | `AgentApplication`：队列、锁、取消、历史、会话管理 |
| `services/agent/agent_core.py` | Pydantic AI Agent 构建与运行 |
| `services/agent/providers.py` | `ModelRegistry`：四协议显式构造与客户端关闭 |
| `services/agent/context.py` | 整轮上下文裁剪 |
| `services/agent/tools.py` | `get_player_snapshot` 工具 |
| `services/agent/history.py` | 对话历史存储（ModelMessagesTypeAdapter） |
| `services/agent/contracts.py` | `SnapshotGateway` 协议与晚绑定 `SnapshotBinding` |
| `MCBE-AI-Agent-addon/` | 行为包 + 资源包（直接引用同 tag SDK TS 源） |
| `docs/development.md` | 开发指南 |

## Supported Providers

`config.json` 中默认提供四个实例，可自行增删：

- `main`：OpenAI 兼容 Chat Completions（默认指向 DeepSeek）
- `openai-responses`：OpenAI Responses API
- `anthropic`：Anthropic Messages
- `gemini`：Google Generative Content

原生 Ollama 已删除；需要时按 OpenAI 兼容协议显式配置一个实例。

## Supported Commands (In-Game)

| Command | Description |
|---------|-------------|
| `#登录 <密码>` | 用户认证 |
| `AGENT 聊天 <消息>` | 与 AI 对话 |
| `AGENT 保存` | 保存当前对话历史 |
| `AGENT 对话 <子命令>` | 管理对话（new/switch/clear/status/list/save/restore/delete/saved） |
| `AGENT 连续模式 <开启/关闭/状态>` | 无需前缀自动触发 AI 聊天 |
| `AGENT 上下文 <开启/关闭/状态>` | 管理对话上下文 |
| `切换模型 <实例名|list>` | 切换 provider 实例 |
| `帮助` | 显示帮助信息 |

模板、变量、MCP、广播、审批和 `运行命令` 等命令已删除；旧命令类型返回明确的
「该功能已在架构重构中移除」错误，不会静默成功。

## Configuration

配置分为普通配置和敏感配置：

- `config.json`：普通应用配置，`python cli.py init` 后由 `config.example.json` 生成；不提交。
- `.env`：只保存密钥、密码等敏感内容，`python cli.py init` 后由 `.env.example` 生成；不提交。

`.env` 保留的敏感项：`SECRET_KEY`、`WEBSOCKET_PASSWORD`、`DEEPSEEK_API_KEY`、
`OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`GOOGLE_API_KEY`、`LOGFIRE_TOKEN`。

普通配置在 `config.json` 中维护，包括：`server`、`auth`、`providers`、`agent`、
`flow_control`、`websocket`、`minecraft`、`storage`、`logging`、`logfire`、`dev_mode`。

JSON 字符串可用 `${VAR}` 引用 `.env` 或进程环境变量；缺失或空值会导致启动失败并显示
JSON 路径和变量名。旧版扁平 provider 配置（`deepseek_api_key` 等）不再接受。

## Development Workflow (Git)

完整协作约定见 `AGENTS.md`。在本仓库写代码时必须遵守：

### 分支模型

```
feature/* / fix/* / refactor/*  →  dev  →  master
                                      ↘ beta（仅用于独立实验产物）
```

1. `master` 是稳定发布线，`dev` 是日常集成线；发布只从已验证的 `dev` 合入 `master`。
2. 错别字、少量文档整理、简单配置调整等低风险小改动可直接提交到 `dev`，提交前运行相关检查。
3. 新功能、非简单 bug 修复和跨模块改动从最新 `dev` 创建主题分支：
   `git fetch origin && git switch -c <type>/<name> origin/dev`，完成后合入 `dev`。
   合并时默认使用 `--no-ff` 保留分支拓扑。
4. 实现、测试和配套文档属于同一主题时放在同一分支 / PR。
5. 新功能分支统一使用 `feature/*`，不使用 `feat/*`；`feat` 仅用于提交类型。
   其他允许的分支类型为 `fix/*`、`refactor/*`、`test/*`、`chore/*`。
6. 合并完成后及时删除主题分支。

### 分支命名

格式：`<type>/<short-kebab-desc>`（英文小写 kebab-case）。提交信息遵循 Conventional Commits
（如 `feat(chat): ...`、`fix(agent): ...`）。推送 / 开 PR 时主题分支目标默认是 **`dev`**，
发布 PR 才指向 `master`。

## MCBEWS/2 发布与 smoke gate

SDK 是独立仓库。发布顺序：先验证 SDK wheel（PyPI artifact、manifest、wheel-installed
contract），再合并/发布 Host 与产品 Addon。本仓库不自动 push、tag 或上传 PyPI。

真实 MCBE smoke 必须检查：`READY_V2` 后业务才执行、事件 `sender` 与 ScriptEvent
source 可信、两玩家×两 conversation 的 CJK/emoji 与 461 字节预算、长 session 响应单帧或
结构化超限错误、断线后 pending/task cleanup、旧 Addon/无 Addon 被拒绝。自动化测试不等于
实机通过；未验证项必须如实标注"未实机验证"。

## Minecraft Connection

```
/wsserver <服务器IP>:8080
#登录 123456
AGENT 聊天 你好
```
