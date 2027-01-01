# 配置参考

[快速开始](../README.md#快速开始) · [示例配置](../config.example.json) · [密钥模板](../.env.example) · [动态 JS](dynamic-js.md)

`python cli.py init` 只创建缺失的文件。普通设置写在 `config.json`，密码和密钥写进 `.env`。
修改后运行 `python cli.py info` 检查实例、工具和压缩设置，然后重启服务。不要提交这两个本地文件。

配置中的 `${VAR}` 优先读取项目 `.env`。只有变量未定义或留空时，才读取同名系统环境变量。

## 换一个模型

只想换用已有实例？在 `.env` 填好密钥，把 `providers.default` 设为对应的实例名（例如 `gemini`）。
也可以复制 `providers.main` 并改名，给同一服务配置多个模型。下例只展示 `providers` 部分：

```json
{
  "providers": {
    "default": "main",
    "main": {
      "protocol": "openai-chat-completions",
      "model": "deepseek-v4-flash",
      "api_key": "${DEEPSEEK_API_KEY}",
      "base_url": "https://api.deepseek.com",
      "context_window": 128000,
      "thinking": null
    }
  }
}
```

`${VAR}` 指向的变量缺失或为空时：`api_key` 只让该 provider 实例暂不可用（启动时打印
`⚠️ 以下 provider 实例缺少 API Key`，其余实例照常工作，服务仍会启动）；其他位置的
`${VAR}`（`auth.jwt_secret`、`auth.default_password` 等）仍然直接导致启动失败并显示
JSON 路径和变量名。

使用其他 OpenAI 兼容端点时，修改 `base_url`、`model` 和密钥引用即可。标准 DeepSeek 模型 ID
（如 `deepseek-v4-flash`）无需填写 `vendor`。旧配置的 `"vendor": "deepseek"` 仍可用，
换到其他服务商时请删除。项目不接受 `deepseek-chat`，配置后会在启动时提示更换模型。
用 `python cli.py test-provider main` 测试实例，这会发出一次真实请求。

系统提示词不在 provider 配置中，而由 `agent.system_prompt_file` 指定（默认
`prompts/system.md`），启动时读取一次。修改提示词后需要重启服务。

## 调整思考强度

四种协议都用 `thinking`。默认值 `true` 由 Pydantic AI 选择强度（例如 `gpt-6.3-astra` 使用 `medium`），`false` 请求关闭。
若要让上游决定强度，将全局 `agent.thinking` 显式设为 `null`，未单独指定强度的实例就不会发送强度参数。
也可以指定 `"minimal"`、`"low"`、`"medium"`、`"high"`、`"xhigh"` 或 `"max"`。
Pydantic AI 负责转换为模型支持的参数；实际档位和能否关闭取决于模型。

例如，把 `agent.thinking` 设为 `"high"`，再把 `providers.main.thinking` 设为 `false`，
就只有 `main` 请求关闭思考，其他未单独配置的实例都用 `"high"`。
将实例的 `thinking` 改回 `null` 或删除该字段即可恢复继承。用 `python cli.py info` 查看各实例的设置和来源。

想让模型返回可读摘要，设置 `agent.thinking_summary`；想在游戏里看到模型返回的思考内容，
打开 `agent.show_thinking`。显示开关不改变模型请求。

## 配置字段

| 配置路径 | 说明 | 示例配置值 |
|--------|------|--------|
| `server.host` / `server.port` | 监听地址 / 端口 | `0.0.0.0` / `8080` |
| `server.tls.enabled` | 在同一个游戏连接端口启用 WSS；关闭时继续使用 WS | `false` |
| `server.tls.cert_file` / `server.tls.key_file` | PEM 证书链 / 私钥路径；仅启用 TLS 时必填并读取 | `null` / `null` |
| `auth.*` | JWT 密钥、过期时间、默认密码 | 见 `config.example.json` |
| `providers.default` | 默认 provider 实例名 | `main` |
| `providers.<name>.protocol` | 四协议之一 | 必填 |
| `providers.<name>.model` / `.api_key` / `.base_url` / `.timeout` / `.context_window` | 实例参数；`timeout` 省略（`null`）时继承 `agent.request_timeout` | 见示例 |
| `providers.<name>.thinking` | 同 `agent.thinking`，省略或设为 `null` 时继承全局值 | `null` |
| `providers.<name>.vendor` | 兼容旧配置，仅限 OpenAI 兼容协议的 `deepseek` | 省略 |
| `agent.system_prompt_file` | 系统提示词单文件路径，启动时读取一次 | `prompts/system.md` |
| `agent.thinking` | 统一思考强度：`null`（不指定）/ `true` / `false` / `minimal` / `low` / `medium` / `high` / `xhigh` / `max` | `true` |
| `agent.show_thinking` | 仅在游戏内以灰色流式输出思考内容，不参与模型请求 | `false` |
| `agent.thinking_summary` | `true` 请求可读摘要，`false` 请求关闭摘要，`null` 交给框架默认处理 | `null` |
| `agent.compaction.enabled` | 摘要式上下文压缩开关；关闭时历史原样送入模型 | `true` |
| `agent.compaction.trigger_tokens` | 绝对 token 触发阈值；与 `trigger_ratio` 互斥 | `null` |
| `agent.compaction.trigger_ratio` | 触发阈值占模型窗口的比例；与 `trigger_tokens` 互斥，未配置时取 `0.75` | `0.75` |
| `agent.compaction.keep_ratio` | 压缩后保留的逐字尾部占阈值的比例（必须 `< 1`） | `0.6` |
| `agent.compaction.notify_in_game` | 压缩开始 / 失败时发灰色 tellraw | `true` |
| `agent.compaction.summary_max_tokens` | 摘要正文 token 上限 | `1200` |
| `agent.compaction.timeout_seconds` | 摘要调用超时（秒） | `30.0` |
| `agent.compaction.provider` | 摘要使用的 provider 实例；`null` = 本轮实例 | `null` |
| `agent.mid_turn.mode` | `steer` 将同一模型实例的补充注入当前轮；切换实例后的新问题独立排队。`queue` 始终独立排队 | `steer` |
| `agent.mid_turn.notify_in_game` | steer 受理时发一条灰色 tellraw 提示 | `true` |
| `agent.context_output_reserve_tokens` | 为输出预留的 token；实际取 `min(该值, context_window // 4)` | `16384` |
| `agent.request_limit` / `agent.tool_calls_limit` | 每轮模型请求 / 工具调用上限，分别计数 | `300` / `1000` |
| `agent.request_timeout` | 等待模型首次输出及单次网络等待的时限（秒），实例 `timeout` 优先；不限制流式回复总时长 | `300` |
| `agent.idle_timeout` | 模型出流后等待后续内容的时限（秒），工具执行不计入，心跳不续期 | `300` |
| `agent.tool_timeout` | 单次异步工具默认等待时间（正数，秒）。模型可传 `timeout_seconds` 调整本次等待时间，省略或传 `null` 时用配置值。工具自身较短的时限仍有效；本地文件写入和计划更新不强制中断 | `120` |
| `agent.run_timeout` | 已停用，整轮不限时；旧值仍可读取，重启后不生效，可删除 | 无 |
| `agent.reminder_max_tokens` | 每轮 `<system-reminder>` 注入文本的 token 预算。已有配置中的显式值（如 `400`）优先于默认值 | `2048` |
| `agent.agent_retries` | Agent 纠错重试次数，与模型网关的 HTTP 重试分开计数 | `5` |
| `agent.max_pending_per_player` | 每玩家排队上限 | `4` |
| `agent.wiki_base_url` / `agent.wiki_timeout_seconds` | Wiki 服务地址与请求超时 | `https://mcwiki.rice-awa.top` / `10` |
| `agent.wiki_max_chars` | 单次 `wiki_get_page` 返回字符上限 | `8000` |
| `agent.mcp.enabled` | MCP 总开关；关闭时零网络请求、不显示 MCP 工具 | `true` |
| `agent.mcp.servers[]` | 每个 server 的 `name` / `transport`（`http` / `stdio`）/ `enabled` / `timeout_seconds`；`http` 用 `url`，`stdio` 用 `command` / `args` / `env` / `cwd`，字段互斥 | 内置 `sapi_docs` HTTP server |
| `agent.command_denylist` | 宿主命令 denylist（大小写不敏感，前导 `/` 会被忽略） | 见示例 |
| `agent.enabled_tools` | 显式启用的工具名列表；存在时以它为准，`disabled_tools` 被忽略 | `null`（全部启用） |
| `agent.disabled_tools` | 禁用的工具名列表；未知工具名会让启动失败并指出字段 | `[]` |
| `agent.dynamic_js.enabled` | 动态 JS 执行（需 `mcai.script`）；关闭时动态 JS 工具强制禁用，优先于 `enabled_tools` | `false` |
| `agent.dynamic_js.max_code_bytes` / `timeout_ms` / `max_subscriptions` | 代码字节上限、Addon 入口时限（毫秒）与订阅上限 | `16384` / `3000` / `32` |
| `agent.dynamic_js.guards_file` / `audit_file` | 双端共享准入规则与审计路径；网关构造时无条件校验 | 见示例 |
| `agent.dynamic_js.notify_risk` / `allow_commands` | 首次执行风险提示 / 是否授予 `ctx.cmd` | `true` / `true` |
| `agent.dynamic_js.fault_feedback.enabled` | 活动实例在末次请求后报错时，额外发起一次受限诊断。关闭后仍可在原对话的后续请求中读取故障 | `true` |
| `agent.dynamic_js.fault_feedback.reserve_tokens` | 故障诊断独立预留的 token（按实际渲染含标签计算，不从提醒预算扣） | `512` |
| `agent.dynamic_js.fault_feedback.cooldown_seconds` | 同一玩家故障唤醒的冷却期，期间到达的故障合并处理 | `30` |
| `flow_control.command_line_byte_budget` | 完整 `commandLine` 的 UTF-8 字节预算，含命令名、目标和转义开销。旧配置显式填写的值仍然生效 | `400` |
| `flow_control.max_chunk_content_length` | 每片正文字符数上限，仍须满足整条命令的字节预算 | `400` |
| `flow_control.chunk_sentence_mode` / `flow_control.chunk_delays` | 按句分片与发送间隔 | 见示例 |
| `websocket.*` | ping / 队列 / 大小限制 | 见示例 |
| `minecraft.welcome_message_template` | 连接欢迎语；`{login_hint}` 提示首次使用 `#login <密码>`，开发模式下提示已自动登录；`{help_command}` 显示为 `#help` | 见示例 |
| `storage.conversations_dir` | JSONL 对话历史根目录 | `data/conversations_v2` |
| `storage.tokens_file` | 按玩家持久化的 JWT 文件 | `data/tokens.json` |
| `storage.broadcast_file` | 按世界 UUID 保存的 AI 广播策略（原子写入，启动时加载一次） | `data/broadcast.json` |
| `auth.admins` | 唯一有权管理权限的玩家名单，去首尾空白、不区分大小写，修改后重启 | `[]` |
| `permissions.file` | 授权差异文件，相对主配置所在目录；可省略，不可指向主配置 | `configs/permissions.json` |
| `permissions.watch_files` | 自动加载外部编辑；关闭后仍可用 `#perms reload` 和游戏内改权 | `true` |
| `logging.*` | 级别、文件、原始日志开关 | `INFO`；raw log 默认 `false` |
| `logfire.*` | Logfire 上传与本地审计（`audit_db`）开关 | 启用；本地审计写 `data/audit.sqlite3` |
| `dev_mode` | 开发模式（跳过登录） | `false` |

## 玩家权限与升级

**升级后，普通玩家默认不能切换模型，也不能让 AI 执行游戏命令。** 新旧配置采用同一套默认值。保留 `auth.admins` 即可启动，空名单表示无人能改权。`dev_mode` 跳过登录并放行全部业务能力，名单外玩家仍不能使用 `#perms`。仅在隔离的测试世界使用。

| 预设 | 默认能力 |
| --- | --- |
| `player` | 用默认模型聊天、查询游戏信息和 Wiki、管理自己的对话和任务计划、停止请求 |
| `builder` | 另可切换模型和执行游戏命令，建议只授予可信玩家 |
| `developer` | 另可编辑共享工程、预检、导出、临时运行脚本和管理本人调度 |
| `admin` | 可使用所有已启用功能，包括世界部署、广播和授权管理，仅来自 `auth.admins` |

只给 Steve 建造能力，管理员输入 `#perms user Steve role builder`。要禁止他在生存存档中执行命令，进入该存档再输入 `#perms world user Steve set mcai.command false`。用 `#perms check Steve mcai.command` 核对来源。复制存档若保留相同 UUID，会共用规则；仅连接可信的桥接客户端，UUID 本身不能验证客户端身份。[全部权限命令](commands.md#管理玩家权限)

### 恢复原有能力

首次成功改权才会创建差异文件。也可手动创建，已有文件请合并对应字段。以下两份示例二选一，写入 `permissions.file` 指向的文件，**不要放进主配置**。

只恢复普通玩家的模型切换：

```json
{"roles":{"player":{"permissions":{"mcai.model":true}}}}
```

同时恢复模型切换与游戏命令：

```json
{"roles":{"player":{"permissions":{"mcai.model":true,"mcai.command":true}}}}
```

三个业务预设彼此独立。自定义角色必须通过 `extends` 继承一个已有业务角色。例如，只让 Alex Wu 在指定世界管理广播：

```json
{
  "roles": {"moderator": {"extends": "player", "permissions": {"mcai.broadcast": true}}},
  "worlds": {"9d511343-731e-4934-9e81-3942702a3b68": {"users": {"Alex Wu": {"role": "moderator"}}}}
}
```

用 `#perms world` 获取实际 UUID。世界角色替换全局角色，不清除个人例外。节点按**世界个人 → 世界角色及父角色 → 全局个人 → 全局角色及父角色 → 内置预设**查找。同一来源先查精确节点，再查 `mcai.*`。显式 `false` 即拒绝，删键才继承。通配符不包含 `mcai.permissions`；不能分配或继承 `admin`。管理员的普通规则暂不生效，移出名单前先检查旧规则。

### 排错与回退

- `python cli.py info` 检查权限文件；只输出摘要。启动时文件无效会报错。运行中若文件损坏或丢失，Host 保留上一版并拒绝覆盖。修复后等自动加载或用 `#perms reload`；清空差异请保存 `{}`，不要删除文件。遇到外部编辑冲突，先查权再重试。
- 权限允许但操作不可用时，检查工具名单、功能开关和 `agent.command_denylist`。存档身份未就绪时，依赖存档的动作需稍后重试。新授权下一轮完整生效；旧任务不能证明能力相同时，请用 `#new` 开新对话。撤权后另行[核查运行中的脚本](dynamic-js.md#授权与撤权)。
- 升级前备份主配置、差异文件、广播文件与进度数据库。旧版会重新放开选模与命令执行，且无法表达世界拒绝。回退前先限制访问、关闭有风险的工具，另存新进度、授权和审计，再恢复匹配版本与备份。不要用旧备份覆盖后来发生的世界改动。

## 多人工作区与旧配置迁移

`agent.workspace.enabled` 和 `agent.workspace.export.enabled` 默认关闭，与动态 JS 分开启用。
`agent.workspace.lock_lease_seconds` 已弃用，旧值可删除。若自定义了工具名单，移除已下线的 `workspace_lock` 和 `workspace_unlock`。

同世界有工作区权限的玩家可以并行修改不同文件。修改已有文件前先读；遇到 `FILE_CHANGED`，重新读取返回路径再合并。
本轮草稿在运行、导出或正常结束时成组提交。中断后管理员可在 `<root_dir>/.drafts/<world_id>/` 中找到未提交的草稿（日志 `workspace_draft_retained` 按请求号记录恢复路径），
与 `<root_dir>/<world_id>/` 的最新源码比对，手动合并需要的改动。恢复源码不会启动脚本。

`run_workspace` 和 `export_workspace` 默认使用 `agent.workspace.export.entry`（`src/main.ts`）。
独立试玩或导出可传相对路径 `entry="players/Alex/pong.ts"`，不修改默认入口。

新玩法优先用 `run_workspace(lifecycle="persistent", deployment_id="alex-pong")`。模型显式选择生命周期。省略 `lifecycle` 时，带 ID 是个人调度，不带 ID 仅在本轮运行。`check_only=true` 只预检。

配置工具名单时保留原来的能力名称。

- 工作区持久化需要 `run_workspace` 和 `put_js_deployment`。模型可在内联事件工具收起时直接持久化。禁用 `put_js_deployment` 仍会拒绝世界写入。
- 同时启用 `list_js_subscriptions` 和 `list_js_deployments` 时，模型使用 `list_js_runtime`。只启用一项时保留原名。`list_js_runtime` 是模型入口，无需写入配置。`workspace_status(entry=...)` 核对世界版本需要 `list_js_deployments`。
- 有 `dynamic-js` 指南时，模型按需读取后可在本轮使用已启用的临时订阅和退订工具。挂载工作区时，内联事件写入也按需显示。没有可读指南时按配置直接提供。

## 迁移游戏内命令

[游戏内命令](commands.md)与提及标记由 Host 内置。**旧的 `AI 对话 list` 会变成聊天请求**，不会列出会话；自动化脚本若继续使用它，可能产生模型费用。

1. 备份 `config.json` 和已有的 `storage.broadcast_file`，留好当前 Host、Addon 与脚本版本。核对自定义别名、提及和删掉的入口。如果曾通过删除命令限制功能，先确认能否重新开放：选模和广播分别由 `mcai.model` 和 `mcai.broadcast` 控制。
2. 删除 `minecraft` 下的 `command_tree`、`chat_mentions` 和更早版本的 `commands`（如有）。即使是默认值或空值也要删除整个字段。残留字段会让服务在监听前报错，程序不会自动改写配置。保留 `auth.admins`、`agent.command_denylist`、工具开关、密钥和 `storage` 路径。
3. 已有的欢迎语不会自动更新。建议将 `minecraft.welcome_message_template` 的末行改为 `{login_hint}  ·  查看命令：{help_command}`。上线前通知玩家并[更新脚本中的旧命令](commands.md#从旧命令切换)，尤其是登录、会话和广播。无需创建额外的命令或权限文件。
4. 使用配套的 Host 与 Addon，运行 `python cli.py info` 核对设置后重启。分别用普通玩家和管理员登录，检查 `#help`、`#list`、`#models`，确认只有获授权者能查询 `#broadcast status`。
5. 旧广播文件的全局开关和名单不会自动分配给任何世界。请在需要公开问答的世界中分别设置[广播](commands.md#管理员广播)。首次修改会将文件改写为按世界保存的格式。

**回退**：停服，恢复备份的 Host、Addon、`config.json` 和对应脚本。回到全局广播版本时一并还原旧广播文件，再启动。会话历史和 JWT 原地保留。

## 启用游戏连接 WSS

默认还是明文 WS，现有 `/wsserver <IP>:8080` 不用改。要让 Host 直接提供 WSS，将
以下字段合并到现有的 `config.json`：

```json
{
  "server": {
    "tls": {
      "enabled": true,
      "cert_file": "/path/to/fullchain.pem",
      "key_file": "/path/to/privkey.pem"
    }
  }
}
```

相对路径以启动 Host 的工作目录为准。使用游戏设备信任、与连接主机名匹配的证书及未加口令的
私钥；限制私钥文件的读取权限。重启 `python cli.py serve` 后，在目标游戏里验证
`/wsserver wss://你的域名:8080` 能进入 `READY_V2`。证书或私钥无法加载时会报错退出。
启用后该端口只接受 WSS，不提供明文回退；更换证书后需要重启。

WSS 加密传输，不认证连接方，也不实现游戏的 `enableencryption` 机制。请只向可信客户端
开放监听端口，公开网络优先使用 VPN 或来源访问控制。

## 密钥

`start.sh` 和 `start.ps1` 在 `SECRET_KEY` 缺失、留空或为示例值时自动补齐。已有有效密钥会保留。若使用系统环境变量提供密钥，脚本不会把它复制到 `.env`。新建 `.env` 时，未通过环境变量指定的 `WEBSOCKET_PASSWORD` 也会随机生成。

`SECRET_KEY` 用于签发 JWT，不能留空或使用示例值：`python cli.py init` 会自动生成，
手动创建时可用 `python -c "import secrets; print(secrets.token_urlsafe(48))"` 生成。
更换密钥会让所有已签发的登录令牌失效，玩家需要重新使用 `#login` 登录。

只保留敏感变量：`SECRET_KEY`、`WEBSOCKET_PASSWORD`、`DEEPSEEK_API_KEY`、
`OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`GOOGLE_API_KEY`、`LOGFIRE_TOKEN`。
不要提交 `.env`。

## 可观测性（Logfire）

服务启动时自动接入 Pydantic Logfire：Agent 运行、工具调用与 LLM 请求会形成 trace，
应用日志也会转发到同一项目。

1. 在 [logfire.pydantic.dev](https://logfire.pydantic.dev) 创建项目并生成写 token；
2. 在 `.env` 填入 `LOGFIRE_TOKEN=...`；
3. 运行 `python cli.py serve`。

没有 token 时服务照常启动，只是不上传遥测。默认不采集对话内容、工具参数和 HTTP
正文（`logfire.capture_content` / `logfire.capture_http_bodies` 默认 `false`）；
开启本地审计时会自动采集正文并只写入本地 SQLite。`websocket.raw` 与 `llm.raw`
原始日志不会进入 Logfire。需要自托管实例时设置 `logfire.base_url`；完全关闭设置
`logfire.enabled: false`。

本地审计平台默认开启，不需要 `LOGFIRE_TOKEN`：`logfire.audit_db`（默认
`data/audit.sqlite3`）会接收每次真实 Agent 运行的 trace、消息、工具调用、token
与耗时。前端默认以「会话」为主视图，按 `(player, conversation)` 聚合多轮请求，每个会话
内以轮次时间线展示；「请求」视图保留按单轮 trace 查看。失败轮次也会记录错误码与部分输出。
Host 和查看器分别运行即可实时刷新：

```bash
python cli.py serve --audit  # 同时启动审计前端并打开浏览器
# 或分开运行：
python cli.py serve          # 真实请求写入 data/audit.sqlite3
python tools/audit_viewer.py # http://127.0.0.1:8765
```

把 `logfire.audit_db` 设为 `null` 可关闭本地审计；`MCBE_AUDIT_DB` 可临时覆盖路径。
详见 [本地审计平台](audit-platform.md)。

## 代码中访问配置

```python
from config.settings import get_settings

settings = get_settings()
print(settings.default_provider)
for name in settings.providers.names():
    print(name, settings.providers.get(name).protocol)
```
