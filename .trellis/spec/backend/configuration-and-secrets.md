# 配置与敏感信息

## 配置来源

运行时配置分成两层：

- `config.json` 保存普通应用配置，模板是 [`config.example.json`](../../../config.example.json)。
- `.env` 保存密钥、密码等敏感值，模板是 [`.env.example`](../../../.env.example)。
  `config.json` 中通过 `${VAR}` 引用这些值；`.env` 和 `config.json` 都不提交。

[`config/settings.py`](../../../config/settings.py) 负责读取 JSON、加载 `.env` / 进程环境
变量、解析 `${VAR}`、校验必填路径并构造 Pydantic `Settings`。进程环境变量覆盖同名 dotenv
值。所有配置模型默认 `extra="forbid"`：拼错的字段会在启动时失败，而不是被静默忽略。

## 游戏端 WebSocket TLS

- `server.tls.enabled` 默认关闭；不读取证书文件，原有 WS 地址和端口保持不变。
- 启用时，Host 在监听前加载 PEM 证书链和私钥，通过公开的
  `WebsocketTransportConfig.ssl_context` 交给 SDK。证书加载错误必须中止启动，不回退到明文。
  证书路径是配置，私钥内容不得写入配置、日志或仓库。
- 单个监听端口只用一种传输模式。TLS 不改变 MCBEWS/2 协商、Addon 或玩家认证。

## Provider 实例

`providers` 是命名实例字典：

```json
{
  "providers": {
    "default": "main",
    "main": {
      "protocol": "openai-chat-completions",
      "model": "deepseek-v4-flash",
      "api_key": "${DEEPSEEK_API_KEY}",
      "base_url": "https://api.deepseek.com",
      "timeout": 60,
      "context_window": 128000,
      "vendor": "deepseek"
    }
  }
}
```

- `protocol` 只接受 `openai-chat-completions` / `openai-responses` /
  `anthropic-messages` / `google-generate-content`。
- 实例名只是身份；第三方服务通过 `base_url` 接入，不要用实例名拼 `vendor:model` 字符串。
- `vendor` 是显式模型语义开关，目前只接受 `deepseek`，且只能用于 OpenAI 兼容协议；
  它选择 pydantic-ai 内置的 `DeepSeekProvider`（自带思考字段与 `reasoning_content`
  回传规则），不再手动传 ModelProfile；不按实例名或 `base_url` 猜测。旧 `profile`
  字段不再接受。
- `model: "deepseek-chat"` 不支持思考，配置校验阶段直接拒绝；使用
  `deepseek-v4-flash` 等支持思考的模型。
- `default` 必须指向一个存在的实例。
- 旧版扁平 provider 字段（`deepseek_api_key` 等）不再接受，必须迁移为实例格式。

## Agent 提示词与思考

- `agent.system_prompt_file`（默认 `prompts/system.md`）指定系统提示词单文件，启动时读取
  一次；文件缺失、不是文件或为空白时 `serve` 在监听前退出。旧 `agent.instructions` /
  `agent.prompt_dir` 不再接受。
- `agent.thinking` 接受 `true` / `false` / `minimal` / `low` / `medium` / `high` /
  `xhigh` / `max`，映射到 pydantic-ai `ModelSettings.thinking`。
- `agent.show_thinking` 默认 `false`；它只控制是否以灰色 tellraw 把思考内容输出到游戏内，
  不参与模型请求，不发布诊断事件，也不改变 JSONL 中保存的消息。
- `agent.thinking_summary` 默认 `null`，表示不传递该参数、交给 provider 默认；只有显式
  `true` 时才请求可读思考摘要（映射到 `ModelSettings.thinking_summary`）。它不是界面显示
  开关，与 `show_thinking` 相互独立。

## Agent 预算与长程运行

四层预算分别配置、分别归因，任何一层都不能被另一层近似替代：

| 字段 | 默认 | 约束与语义 |
|---|---|---|
| `agent.run_timeout` | `3600.0` | 允许显式 `null` 关闭整轮时限，其余预算仍生效 |
| `agent.request_limit` | `300` | 每轮新建 `UsageLimits`，不跨轮累计 |
| `agent.tool_calls_limit` | `1000` | 同上；超限时整批未执行 |
| `agent.request_timeout` | `300.0` | provider 未写 `timeout` 时的单次请求超时 |
| `agent.idle_timeout` | `300.0` | 只有流式增量与工具事件刷新，连接心跳不刷新 |
| `agent.agent_retries` | `5` | 传给 `Agent(retries=...)` |
| `agent.context_output_reserve_tokens` | `16384` | 运行时与 `context_window // 4` 取小 |
| `agent.reminder_max_tokens` | `1500` | `<system_remind>` 注入预算，与裁剪同一估算口径 |
| `agent.workspace.export.compile_timeout_seconds` | `60.0` | 编译超时，与写锁租约分开 |

- `providers.<name>.timeout` 默认 `null`，表示继承 `agent.request_timeout`；
  `Settings.request_timeout_for(name)` 是唯一解析点，`run_agent`、`cli.py info` 与
  `ModelRegistry` 都从这里取。为什么：以前 provider 的 60 秒默认值会盖住 Agent 级设置。
  违反：两处各算一次会出现"info 显示 300 秒、实际 60 秒"。
- 升级保留显式值：`config.json` 写死的 `run_timeout` / `request_limit` /
  `tool_calls_limit` 不会因为模板变化而失效，只有缺失字段才用新默认。为什么：静默放大预算
  会让已有部署的成本与延迟突变。违反：用模板覆盖用户配置，长轮行为无法复现。
- 压缩默认值随长程调整：`agent.compaction.trigger_ratio` 未显式配置时取 `0.75`，
  `keep_ratio` 默认 `0.6`；`trigger_tokens` 与 `trigger_ratio` 仍互斥。
- 进度检查点没有独立开关，路径由 `storage.conversations_dir` 派生
  （`progress.sqlite3`）；`python cli.py info` 的"单轮预算"行打印实际生效值。

## Agent 世界与 Wiki 工具配置

- `agent.wiki_base_url`（默认 `https://mcwiki.rice-awa.top`）必须以 `http://` 或
  `https://` 开头；`wiki_timeout_seconds` 必须大于 0；`wiki_max_chars` 至少 500。
  Wiki 服务不可用时工具返回 `unavailable`，不阻塞聊天。
- `agent.command_denylist` 是宿主侧命令策略的唯一配置来源，默认沿用旧 SDK 列表。校验时
  去除空白、统一小写并去掉前导 `/`；空白项会被拒绝。SDK 与 Addon 不做命令过滤。
- 这两个配置由 `services/agent/application.py` 注入 `AgentDeps`；新增字段时同步更新
  `config.example.json`、本文件与 `README.md` 的配置表。

## MCP 与 Agent Skills

- `agent.mcp` 是 `{"enabled": bool, "servers": [...]}`。每个 server 声明唯一的 `name`
  （作为 `MCPToolset` 的 `id`）、`transport`（`http` / `stdio`）、`enabled` 与
  `timeout_seconds`（必须 > 0）。`http` 必须有 `url` 且不得带 `command` / `args` /
  `env` / `cwd`；`stdio` 必须有 `command` 且不得带 `url`。字段缺失或混用在启动边界失败。
  `url` 接受 `http://` 与 `https://`；生产 server 使用 `https://`，`http://` 只用于本机调试。
- 默认 `enabled: true`，内置 `sapi_docs` HTTP server 指向
  `https://sapi.dogelake.cn/mcp`，只读查询 SAPI。关闭 `enabled` 或单个 server 时不构造
  `MCPToolset`、零网络请求；`serve` 启动时逐个有界探测，失败只跳过该 server 并记
  warning，不影响聊天。`python cli.py info` 会联网探测并显示每个 server 的状态与工具名。
- MCP 工具名与 `TOOL_REGISTRY` 或另一个 MCP server 冲突时启动失败并指出名称。
- Agent Skill 位于 `skills/dynamic-js/SKILL.md`，由
  `pydantic_ai_harness.skills.Skills`（`services/agent/skills.py`）以 deferred capability
  接入：系统提示只出现名称与描述，正文按需加载。Skill 目录缺失、frontmatter/YAML 非法或
  没有任何可解析 Skill 时 `serve` 在监听前退出。

## Agent 工具开关

- `agent.enabled_tools`（默认 `null`）与 `agent.disabled_tools`（默认 `[]`）是配置期工具
  开关，改 `config.json` 后重启生效；不做游戏内运行时（按玩家）开关。
- 解析规则：两者都为空时注册 `TOOL_REGISTRY` 中的全部工具；`disabled_tools` 从全集中剔除；
  `enabled_tools` 存在时以它为准（`disabled_tools` 被忽略并记录 warning）；`enabled_tools`
  为 `[]` 表示不注册任何工具。输出顺序按 `TOOL_REGISTRY` 顺序，不按配置书写顺序；重复项折叠。
- Settings 只做形状规范化（条目必须是非空字符串，去首尾空白），**不**校验工具名是否存在，
  以免 `config/` 反向依赖 `services/`。工具名由
  `services/agent/tools/manager.py` 的 `ToolManager.from_settings` 在启动边界校验：未知工具名
  抛 `ToolConfigurationError`（消息含字段名、未知名与全部可用名），`serve` 在监听前以非零码
  退出。
- 存在被禁用工具时，管理器给出一行"本次未启用"说明并追加到系统提示词；该字符串仍同时用于
  Agent 构造与上下文预算。`prompts/system.md` 文件本身不改。

## 管理员动态 JS 执行配置

- `agent.dynamic_js.enabled` 默认 `false`。关闭时 `execute_js` / `subscribe_js` /
  `unsubscribe_js` / `list_js_subscriptions` 由 `ToolManager.from_settings` 强制并入
  disabled，优先于 `enabled_tools`。
- 数值范围：`max_code_bytes` 1–16384（默认 16384，与 Addon 的 `MAX_CODE_BYTES` 一致）、
  `timeout_ms` 100–3000（默认 3000）、`max_subscriptions` 1–256（默认 32）。
- `guards_file` 与 `audit_file` 是部署资产：网关构造时无条件读取规则文件并检查审计父目录，
  与 `enabled` 无关；缺失或格式错误会让 `serve` 在监听前退出。
- `notify_risk` 控制执行器的风险提示；`allow_commands` 控制 `grants` 是否包含 `command`。
- `grants` 只是审计标签，不是运行时隔离；非管理员在 Host 侧直接返回 `FORBIDDEN`，不产生
  bridge 请求。

## Agent 工作区文件工具

- `agent.workspace.enabled` 默认 `false`。关闭时不构造 Harness `FileSystem`、不挂载
  workspace、不创建工作区目录，`workspace_lock` / `workspace_unlock` / `workspace_status`
  强制并入 disabled（优先于 `enabled_tools`）。
- `root_dir` 默认 `data/workspaces`，相对当前工作目录。服务启动时创建父目录，失败则退出。
  管理员首次使用时在其下按持久 UUID 创建世界目录和入口父目录。同世界共享，不自动迁移旧目录。
- `lock_lease_seconds` 默认 `300`；`max_read_lines` / `max_read_chars` /
  `max_list_results` / `max_search_results` 透传给 `FileSystem`（默认沿用 Harness 值）。
- 文件工具来自 capability，不在 `TOOL_REGISTRY`；只对管理员可见（`dev_mode` 或
  `auth.admins`）。写锁状态只在进程内，断线与玩家离开释放，重启清空。
- 启动时 `WorkspaceManager.ensure_roots()` 只准备一次编译器，所有世界共用可执行文件。显式路径
  必须存在、可执行、位于工作区之外且 `--version` 可解析；只有默认值 `esbuild` 才回落到
  `PATH` → 缓存 `~/.cache/mcbe-ai-agent/esbuild/0.27.7/` → `npm install --ignore-scripts`
  安装固定 `0.27.7` 并校验。为什么：首次启用不该让模型写完代码才发现没有编译器，也不该在
  工作区内跑安装脚本。失败不阻止启动：`workspace_status` 返回 `compiler_available: false`
  与含恢复方式的 `compiler_error`，`run_workspace` 与 `runtime` 导出返回
  `ESBUILD_MISSING`；关闭工作区不联网、不建目录。

## 工作区导出配置

- `agent.workspace.export.enabled` 默认 `false`。关闭时 `export_workspace` 强制并入
  disabled（优先于 `enabled_tools`），不构造 `WorkspaceExporter`、不创建 `output_dir`，也
  不校验 `template_dir`。`enabled=true` 要求 `agent.workspace.enabled=true`，否则 Settings
  校验期失败。
- `template_dir` 默认 `config/templates/addon`，必须含 `compat.json`、`runtime/` 与 `dev/`
  全套资产；缺失让 `serve` 在监听前退出。`compat.json` 提供 `min_engine_version` 与
  `@minecraft/*` 兜底版本；工作区 `package.json` 的 `dependencies` 声明了版本时优先使用
  工作区版本（去掉 `^` / `~` / `>=` 等前缀），再由 `node_modules/<module>/package.json`
  的 `version` 覆盖，非法值忽略。`min_engine_version` 始终来自 `compat.json`，并与产品
  addon 保持同一引擎基线（`tests/test_export_config.py` 的对齐断言兜底）。
- `output_dir` 默认 `data/exports`，产物落在
  `<output_dir>/<server_id>/<world_id>/<yyyymmdd-hhmmss>-<4hex>/`（`server_id` 默认 `default`）。
  `keep_exports` 只清理本世界中匹配导出 id 的旧目录，其他文件不动。
- `entry` 默认 `src/main.ts`，必须是工作区内相对路径；绝对路径、`..` 越界或文件不存在返回
  `INVALID_PARAMS`。`esbuild_path` 含路径分隔符时按文件校验，否则按 `PATH` 查找，启动不校验。
- `compile_timeout_seconds` 默认 `60`；`max_export_bytes` 默认 8388608（payload 字节总和）；
  `include_pack_icon`、`script_eval`（仅显式为真时写 `capabilities: ["script_eval"]`）、
  `pack_name_prefix` 控制产物内容。
- 工具可传 `name` / `description`，只影响 manifest 展示字段（目录名与 `pack_name` 不变）。
  两者先规范化：去首尾空白，把换行 / 制表 / 控制字符折叠为空格并压缩连续空白。`name`
  规范化后超过 48 字符、`description` 超过 200 字符返回 `INVALID_PARAMS`，不静默截断；
  留空分别使用包名与默认描述（runtime 为 `Exported from MCBE AI Agent workspace`，dev 追加
  `(development project)`）。`name` 与 `description` 应由模型先阅读工作区实际代码后生成，
  避免泛化名称。
- 失败语义固定：除 `DEST_EXISTS` 外任何失败都删除临时目录且不写 `export_meta.json`；导出全程
  持有工作区写锁，锁被其他玩家持有时立即返回 `BUSY`。`SIZE_EXCEEDED` 时若本次是新编译，
  同时删除 `<workspace>/build/<compile_hash>/`；命中既有缓存时保留。审计复用
  `agent.dynamic_js.audit_file`，一行 `kind: "export"`，不写源码或密钥。
- 两种模式都产出行为包 + 资源包双包，二者 `dependencies` 互指（BP 写 RP 的 header uuid，
  RP 写 BP 的 header uuid），导入后一起生效；导出时 `validate_linked_packs` 校验双向
  uuid 与版本对得上。`runtime` 为 `payload/behavior_packs/<pack>` +
  `payload/resource_packs/<pack>`，`dev` 为 `payload/<pack>/behavior_packs/<pack>` +
  `payload/<pack>/resource_packs/<pack>`。资源包只含 `resources` 模块，不声明
  `@minecraft/*`；工作区若 import `@minecraft/server-ui`，行为包依赖表自动补上对应模块。
- 编译缓存：`<workspace>/build/<compile_hash>/main.js` 由导出的编译步骤写入，同一工作区的
  `runtime` / `dev` 导出复用；运行时执行通道（`eval_execute`）直接执行 JS，不读取该缓存。
  编译以工作区为 cwd、入口用相对路径传给 esbuild，导出 JS 中的模块注释只含工作区相对路径，
  不泄露主机绝对路径。
  关闭导出时 `export_workspace` 不出现在系统提示词的未启用工具说明里，但 `info` 与审计仍
  能看到它被禁用。

## 游戏内命令树与聊天触发

`minecraft` 配置使用层级 `command_tree`，不再接受扁平 `commands`：

```json
{
  "minecraft": {
    "command_tree": {
      "login": {"aliases": ["#登录"], "type": "login", "usage": "<密码>"},
      "ai": {
        "aliases": ["AI", "Assistant"],
        "type": "chat",
        "usage": "<内容>",
        "children": {
          "chat": {"aliases": ["聊天", "chat", "聊"], "type": "chat"},
          "conversation": {
            "aliases": ["对话", "会话", "conversation", "conv"],
            "type": "conversation",
            "children": {
              "new": {"aliases": ["new", "新建", "新"], "type": "conversation.new"},
              "clear": {"aliases": ["clear", "清空", "清除"], "type": "conversation.clear"},
              "resume": {"aliases": ["resume", "恢复", "切换", "switch"], "type": "conversation.resume"},
              "list": {"aliases": ["list", "列表"], "type": "conversation.list"}
            }
          }
        }
      },
      "model": {"aliases": ["切换模型"], "type": "switch_model"},
      "help": {"aliases": ["帮助"], "type": "help"}
    },
    "chat_mentions": ["@ai", "＠ai"]
  }
}
```

- 节点 key 是稳定 ID，不参与匹配；`aliases` 必须是非空单 token。
- `services/gateway/settings_map.py:compile_command_tree()` 递归展开
  `根别名 × 子别名 × …`，按 `(-depth, -token_length)` 排序后交给 SDK
  `CommandRegistry`；重复前缀在启动时抛错，不允许静默覆盖。
- `type` 只允许 `SUPPORTED_COMMAND_TYPES`（login / chat / conversation /
  conversation.new|clear|resume|list / switch_model / help）；旧 `template`、`variable`、
  `mcp`、`broadcast`、`approve`、`run_command` 在编译期 warning 后跳过，不注册。
- `chat_mentions` 中的任一标记在消息任意位置出现（大小写不敏感）即优先进入聊天，优先于
  命令解析；清洗后为空则回复用法。

## 认证 token 文件

`storage.tokens_file` 使用按玩家名索引的 v2 格式：

```json
{"version": 2, "players": {"Alice": {"token": "...", "updated_at": "..."}}}
```

- 写入使用临时文件 + `os.replace` 原子替换。
- 根为 list 的旧 `{uuid, token}` 格式记录 warning 后视为空，不迁移；升级后需要重新登录一次。
- JWT payload 必须带 `sub=player_name`；校验签名、过期时间与 `sub`，并支持滑动续期。

## 新增配置字段

1. 在 `config.example.json` 写入可运行的默认值和正确的嵌套路径。
2. 在 `config/settings.py` 的对应 Pydantic 模型中声明类型、默认值和验证规则。
3. 如果 Settings 会映射给 SDK，在 `services/gateway/settings_map.py` 中显式转换。
4. 增加相邻测试，覆盖默认值、缺失字段、环境变量引用和非法值
   （参考 [`tests/test_cli_config_validation.py`](../../../tests/test_cli_config_validation.py)）。
5. 在[配置表](../../../docs/configuration.md)中补充用户可见字段，涉及协作约束时同步更新 `AGENTS.md`；密钥只写变量名。

新增敏感字段只放 `.env.example` 和配置引用中，不要把 API key、JWT secret、WebSocket
密码、完整凭据或 token 写入 Python 默认值或日志。

## 兼容和迁移

- 配置错误要在启动边界快速失败，并指出 JSON 路径和环境变量名；不要等到第一次聊天才暴露
  缺失配置。
- 旧 `data/conversations`、Task Harness、Trace、旧 MCP 运行时等配置已删除；提供明确的未知
  字段错误即可，不恢复兼容读取。内置只读 `agent.mcp` 与 `skills/` 是本仓库当前契约。
- SDK 版本以 `requirements.txt` 为准；发布门禁使用 `tools/check_sdk_wheel.py` 验证 wheel
  metadata、MCBEWS/2 符号和已删除的 MCBEWS/1 符号，不得用 nested editable checkout 掩盖
  缺失 API。
