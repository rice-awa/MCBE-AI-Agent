# MCBE AI Agent v2.7.0

基于 **Pydantic AI 2.x** 的 Minecraft Bedrock Edition AI 聊天机器人服务器。这是
[MCBE WebSocket GPT](https://github.com/rice-awa/MCBE_WebSocket_gpt) 项目的重构版本：
MCBEWS/2 线协议、连接与 LLM 完全解耦、多人会话隔离、四协议多 Provider 实例，以及可验证的
Pydantic AI Agent 内核。

> **升级提示（2026-11 重构）**：本项目已移除 MCBEWS/1、Runtime Harness、工具审批、写世界
> 能力、模板/变量、Trace、旧 MCP 运行时与原生 Ollama；Wiki 检索工具在之后的迭代中已回归，
> 内置只读 `sapi_docs` MCP 与 `skills/dynamic-js` Agent Skill 也已接入（见下文
> 「Agent 内核」）。旧 `config.json` 的扁平 provider 字段
> **不再兼容**，必须按本 README 的 `providers` 实例格式重写；`data/` 下旧对话历史不会被读取
> 或迁移。升级前请自行备份 `config.json`、`.env` 与 `data/`。服务端不会删除这些文件。
>
> **聊天触发与会话重构（2026-12）**：游戏内聊天改为 `AI <内容>`、`AI 聊天 <内容>`，或消息
> 中任意位置出现 `@ai` / `＠ai`（大小写不敏感）时触发；`AGENT 聊天`、`AGENT 对话`、
> `AGENT 保存`、连续模式与上下文开关命令已删除。登录改为按玩家名签发并持久化 JWT，升级后
> 每个玩家需要重新 `#登录` 一次。每次新连接都从空会话开始，历史以 JSONL 追加保存；旧
> `data/conversations_v2/**/*.json` 不读取、不迁移。`minecraft.commands` 也改为
> `minecraft.command_tree` + `minecraft.chat_mentions`。

## 核心特性

### 🚀 架构
- **MCBEWS/2 单一协议**: `mcbews:negotiate_v2` / `mcbews:packet_v2` / `stream/1`，由
  `mcbe-ws-sdk` 拥有；没有 V1 双栈或 fallback。
- **异步非阻塞**: 连接钩子不等待 LLM；请求通过每玩家队列和后台任务执行。
- **聊天优先触发**: `AI <内容>` / `AI 聊天 <内容>` 直接对话；消息任意位置出现 `@ai`
  （含全角 `＠ai`，大小写不敏感）时优先按聊天处理；普通聊天不会触发 AI。
- **多人隔离**: 世界共享一条 `/wsserver` 连接时，认证、历史、锁、上下文按玩家隔离。
- **玩家级登录**: `#登录` 为当前玩家签发绑定玩家名的 JWT 并持久化；重连后第一条消息自动
  恢复并滑动续期，在线期间 token 临期自动换发；已登录时再发 `#登录` 只提示无需重复登录。
  同一连接上的其他玩家仍需各自登录。
- **连接即新会话**: 每次新 WebSocket 连接从空会话开始；旧会话保留，可用数字 ID `list` /
  `resume` 找回。每轮成功聊天以 JSONL 追加保存，失败/超时/取消不写入。
- **类型安全**: Pydantic 配置、事件、工具结果与会话结果；未知字段默认拒绝。
- **结构化日志**: structlog；可选原始 WebSocket / LLM 日志（默认关闭）。
- **出站流控**: 长文本由 SDK `McbeOutboundDelivery` 按实测 `461` 字节预算分片。

### 🤖 Agent 内核
- **Pydantic AI 2.x**: `run_stream_events` 流式运行，成功只以最终 `AgentRunResultEvent` 为准。
- **提示词文件化**: 系统提示词来自单文件 `prompts/system.md`，启动时加载一次，Agent 构造
  与上下文预算共用同一份文本；存在被禁用的工具时，会向同一份文本追加一行"本次未启用"
  说明，`prompts/system.md` 本身不需要改。
- **统一思考配置**: `agent.thinking` 映射到 pydantic-ai `ModelSettings.thinking`；
  `agent.thinking_summary` 默认不传，显式 `true` 才请求可读思考摘要；`agent.show_thinking`
  开启时思考内容只以灰色 tellraw 出现在游戏内，不进入 DDUI 事件流。
- **工具集**: 工具定义集中在 `services/agent/tools/` 包，由 `ToolManager` 统一注册。当前包含
  只读世界工具 `get_player_snapshot`（位置、维度、生命值、游戏模式、标签）、
  `get_look_block`（视线命中方块）、`get_inventory_snapshot`（背包）、
  `find_entities`（附近实体），命令工具 `run_command`（`server` 原生命令通道 / `addon`
  附加包通道），以及 Wiki 工具 `wiki_search` / `wiki_get_page`（页面按 `offset` 分页读取）。
  工具不可用、未执行、失败或结果未知时会如实告知模型，不编造；新增工具沿用同一套
  结构化结果与失败语义。`agent.enabled_tools` / `agent.disabled_tools` 可在配置期启用或
  禁用单个工具。
- **上下文管理**: 每轮从当前会话 JSONL 加载，预算为
  `context_window - context_output_reserve_tokens - instructions`。历史超过压缩阈值时做
  摘要式压缩（`agent.compaction`，默认开启）：阈值取 `trigger_tokens` /
  `trigger_ratio`（占窗口比例）/ 预算三者之一并与预算取 `min`，压缩后按
  `keep_tokens = floor(threshold × keep_ratio) - summary_max_tokens` 保留逐字尾部，更早
  的轮次折叠为一条摘要。未超阈值时零额外 LLM 调用；摘要失败 / 超时只在内存内做一次紧急
  裁剪，本轮照常运行；关闭压缩时历史原样送入模型。只有成功的轮次会追加到磁盘。
- **压缩可恢复**: 摘要以 `{"kind":"summary",...}` 行追加到同一 JSONL，不改写已有 `turn`
  行；重连、`resume` 与进程重启都会复用已有摘要，不重复为同一批轮次付费摘要。
- **流式回复**: 增量合并后按句/长度刷新，完成帧只发一次 `text.done` 与 usage。
- **取消与超时**: 切换会话、断线、超时、取消都有明确终止状态，不丢成"成功"；失败轮次的
  已流式输出会记录到本地审计，但不写入对话历史，下一次成功轮次仍基于上次成功上下文。
- **四协议 Provider**: 命名实例可指向 OpenAI 兼容、Responses、Anthropic 或 Google 端点。

## 项目结构

```
MCBE-AI-Agent/
├── cli.py                     # 应用入口（init/info/test-provider/serve）
├── config/                    # Pydantic Settings、日志、脱敏
├── core/                      # 连接/玩家运行时标识
├── services/
│   ├── gateway/               # MCBEWS/2 适配：server/hook/business/delivery/auth/session
│   ├── agent/                 # AgentApplication、Agent 内核、Provider、上下文、JSONL 历史
│   │   └── tools/             # 工具定义（deps/world/command/wiki）与 ToolManager
│   └── auth/                  # 按玩家签发/校验 JWT
├── prompts/system.md          # 系统提示词（启动时加载一次）
├── MCBE-AI-Agent-addon/       # Minecraft 行为包 + 资源包工程（含 DDUI）
├── tests/                     # 离线测试（FunctionModel，不调用付费 API）
├── docs/                      # 使用/部署指南；开发文档在 docs/dev/
├── data/                      # JSONL 对话历史、tokens.json、审计数据库（不入库）
├── _version.py                # 版本唯一真源
└── config.example.json        # 配置模板
```

## 快速开始

### 1. 准备环境（推荐虚拟环境）

**Windows:**
```powershell
python -m venv venv
.\venv\Scripts\activate
```

**Linux/macOS:**
```bash
python3 -m venv venv
source venv/bin/activate
```

**Termux (Android):** 见 [docs/termux.md](docs/termux.md)。

### 2. 安装依赖

```bash
pip install -r requirements.txt
```
### 3. 初始化配置

```bash
python cli.py init
```

生成两个本地文件（均不提交到 Git）：

- `.env`：只保存密钥、密码等敏感内容。
- `config.json`：普通应用配置，模板来自 `config.example.json`。

先编辑 `.env`：

```env
SECRET_KEY=<至少 32 字节随机串，python cli.py init 已自动生成>
WEBSOCKET_PASSWORD=your-password
DEEPSEEK_API_KEY=your-api-key-here
```

`SECRET_KEY` 用于签发 JWT，不能留空或使用示例值：`python cli.py init` 会自动生成，
手动创建时可用 `python -c "import secrets; print(secrets.token_urlsafe(48))"` 生成。
更换密钥会让所有已签发的登录令牌失效，玩家需要重新 `#登录`。

再按需编辑 `config.json` 的 `providers`：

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

`${VAR}` 指向的变量缺失或为空时：`api_key` 只让该 provider 实例暂不可用（启动时打印
`⚠️ 以下 provider 实例缺少 API Key`，其余实例照常工作，服务仍会启动）；其他位置的
`${VAR}`（`auth.jwt_secret`、`auth.default_password` 等）仍然直接导致启动失败并显示
JSON 路径和变量名。
`vendor` 是显式的模型语义开关，目前只支持 `deepseek`，且只能用于 OpenAI 兼容协议；
它让 pydantic-ai 选择内置 `DeepSeekProvider`（自带思考字段与 `reasoning_content`
回传规则），而不是手动传 ModelProfile。是否实际产生思考仍取决于模型 ID（例如
`deepseek-v4-flash` / V4 系列）。`deepseek-chat` 不支持思考，项目不再接受；配置该模型
会在启动校验阶段直接报错。

系统提示词不在 provider 配置中，而由 `agent.system_prompt_file` 指定（默认
`prompts/system.md`），启动时读取一次。修改提示词后需要重启服务。

### 4. 查看与测试

```bash
python cli.py info                  # 查看 provider 实例与启用/未启用工具
python cli.py test-provider main    # 用一次真实请求测试连接
```

### 5. 启动服务器

```bash
python cli.py serve
```

### 开发模式

```bash
python cli.py serve --dev
```

或在 `config.json` 中设置 `"dev_mode": true`。

**⚠️ 安全警告**：开发模式跳过登录，**仅用于本地开发调试**，切勿在生产环境启用。

## 游戏内使用

### 1. 连接服务器

> ⚠️ 游戏设置 → 通用中**启用 WebSocket**，并**关闭"需要加密的 WebSocket"**。服务端默认
> `ws://` 明文连接，开启加密后 MCBE 会拒绝连接。

```
/wsserver <服务器IP>:8080
```

### 2. 登录与聊天

```
#登录 123456
AI 你好，请介绍一下自己
```

聊天有三种等价触发方式：

```
AI 你好
AI 聊天 你好
@ai 你好
```

`@ai` 可以出现在消息任意位置，大小写不敏感，全角 `＠ai` 也有效（例如 `你好 @ai`）。
提及标记优先于命令解析：`@ai AI 对话 list` 会被当作聊天内容 `对话 list`，不会执行会话
命令。既没有 `AI` / `AI 聊天` 前缀、也没有 `@ai` 的普通聊天不会送给 AI。

登录按玩家生效：`#登录` 成功后，该玩家会获得一个绑定玩家名的 JWT 并写入
`storage.tokens_file`。同一连接上的其他玩家仍需各自登录；重连后的第一条消息会自动恢复
登录并滑动续期，在线期间 token 临近过期时后台任务会自动换发。已登录（本连接或缓存
token 仍有效）时再次发送 `#登录` 只提示「你已登录，无需重复登录」，不会重新签发。
`dev_mode` 下自动认证。

### 3. 命令大全

`帮助` 可列出游戏内命令；根别名、动作别名和子命令别名来自 `config.example.json` 的
`minecraft.command_tree`，聊天提及标记来自 `minecraft.chat_mentions`。

| 命令 | 说明 | 用法 |
|------|------|------|
| `#登录 <密码>` | 玩家级认证；重连后自动恢复 | `<密码>` |
| `AI <内容>` / `AI 聊天 <内容>` | 与 AI 对话 | `<内容>` |
| `@ai <内容>` | 在消息任意位置提及 `@ai` 即触发聊天 | `<内容>` |
| `AI 对话 <子命令>` | 管理当前玩家的对话 | `new/clear/resume/list` |
| `切换模型 <实例名\|list>` | 切换当前玩家的 provider 实例 | `<实例名\|list>` |
| `#stop` / `#停止` | 取消本玩家正在运行或排队的请求，保留当前会话 | - |
| `#广播 ...` | 管理员管理 AI 消息广播（全服 / 指定玩家） | 见下文 |
| `帮助` | 显示帮助信息 | - |

`#stop` 的别名带 `#` 前缀：SDK 命令解析是整词前缀匹配，裸 `stop` / `停止` 会把玩家正常
聊天里的这两个词当成命令吞掉。取消不递增 generation、不清空当前会话，已流出的文本保留，
被取消的轮次在审计里记为 `CANCELLED`。

`#广播` 只对管理员生效（`auth.admins`，`dev_mode` 下所有人都是管理员）。子命令：

| 命令 | 行为 |
|------|------|
| `#广播` / `#广播 状态` | 显示全服开关与指定玩家列表 |
| `#广播 全服 on\|off` | 开关全服广播（也接受 `开/关`、`true/false`） |
| `#广播 玩家 <名字> on\|off` | 加入 / 移出指定玩家列表 |
| `#广播 列表` | 列出指定玩家 |
| `#广播 重置` | 关闭全服广播并清空列表 |

广播状态保存到 `storage.broadcast_file`，重启后保留；默认两者都关闭，玩家与 AI 的对话只有
请求者可见。命中策略的问答在**成功轮次**结束后，以 `@a` 额外发送提问与回答两条 tellraw，
请求者本人也会收到一份副本。失败、超时、取消、思考与工具状态不广播；广播发送失败只记日志，
不影响请求者的回答与历史。

根别名默认是 `AI` 和 `Assistant`；聊天动作别名是 `聊天` / `chat` / `聊`；会话动作别名是
`对话` / `会话` / `conversation` / `conv`；子命令别名：

- `new`：`new` / `新建` / `新`
- `clear`：`clear` / `清空` / `清除`
- `resume`：`resume` / `恢复` / `切换` / `switch`
- `list`：`list` / `列表`

命令示例：

```
AI 对话 list              # 列出该玩家的对话，显示 #数字编号
AI 对话 new               # 新建一个空对话并设为当前
AI 对话 resume 2          # 按数字编号切换到对话 #2
AI 对话 clear             # 等价于 new：开始新的空对话，旧对话保留
Assistant conv list       # 别名组合同样可用
切换模型 anthropic        # 切换当前玩家的 provider 实例
#stop                     # 取消本玩家正在运行的请求
```

`AGENT 聊天`、`AGENT 对话`、`AGENT 保存`、`AGENT 连续模式`、`AGENT 上下文`，以及
`save` / `restore` / `delete` / `status` / `saved` 子命令都已删除；模板、变量、旧 MCP 命令、
旧的广播动作、审批、`运行命令` 也不再注册。旧 `config.json` 中的这些命令条目会在启动时被忽略并记录
告警，不会静默执行。

### 多人会话说明

MCBE 世界通常只有一条 `/wsserver` WebSocket 连接，所有玩家的聊天命令和 Addon UI 消息复用
这条连接。后端以 `(connection_id, player_name)` 区分玩家，并在玩家内用 `conversation_id`
区分对话：

- 认证按玩家隔离：Alice 登录不会让同一连接上的 Bob 通过认证；每人各自持有 token。
- 玩家 A 和玩家 B 的历史互不读取；同一玩家的不同对话也互不读取。
- 每次新连接开始时，每个玩家的当前会话为空；第一次交互才会创建新会话。旧会话保留，
  可用 `AI 对话 list` 查看、`AI 对话 resume <数字>` 切回。
- 每个玩家的数字 ID 从 `1` 开始独立编号，只增不复用；`new` / `clear` 创建新的空会话，
  不删除旧会话。
- DDUI 传入的 `conversation_id` 不作为聊天归属的权威来源；宿主始终使用当前 active 会话，
  只有显式 `resume` 才会切换。
- 会话切换（游戏内命令或 DDUI 请求）会发布 `session.changed`，DDUI 据此更新当前会话。
- `切换模型` 只影响发起命令的玩家。
- 同一玩家的请求串行处理，不同玩家可以并发。
- 身份只来自当前消息的 `sender` / 显式 `player_name`；不读取 SDK 连接的 `player_name`。

### 对话存储

对话保存在 `<storage.conversations_dir>/<玩家目录>/<conversation_id>.jsonl`
（默认目录 `data/conversations_v2`）。文件第一行是会话头：

```json
{"kind":"meta","version":1,"player_name":"Alice","conversation_id":"c-1a2b3c4d","numeric_id":1,"title":"你好","created_at":"...","updated_at":"..."}
```

之后每个成功轮次追加一行：

```json
{"kind":"turn","version":1,"run_id":"...","timestamp":"...","user":"你好","assistant":"你好！","usage":{"i":12,"o":8},"messages":[...]}
```

- 只有 `outcome.success` 才追加；失败、超时、取消不写 JSONL，也不会改变下一次成功轮次的
  上下文。
- 加载时跳过损坏或半截行；确定性裁剪只在内存和 prompt 中执行，磁盘保留完整聊天记录。
- 压缩成功时追加一行摘要（不删除、不改写已有 `turn` 行）：

```json
{"kind":"summary","version":1,"run_id":"...","timestamp":"...","messages":[...],"covered_messages":10,"kept_messages":12,"covered_turns":8,"provider":"main","model":"...","usage":{"i":0,"o":0}}
```

  `load()` 应用**最后一条** summary 行：摘要前缀 + 未被摘要覆盖的尾部原文
  （`turn` 消息取 `covered_messages` 之后的部分）；`AI 对话 list` 的轮次计数不受影响。
  摘要只在成功后写入，失败、超时、取消不写任何行。
- 旧 `.json` 对话文件不读取、不迁移。

## 配置

### `config.json`

| 配置路径 | 说明 | 默认值 |
|--------|------|--------|
| `server.host` / `server.port` | 监听地址 / 端口 | `0.0.0.0` / `8080` |
| `auth.*` | JWT 密钥、过期时间、默认密码 | 见 `config.example.json` |
| `providers.default` | 默认 provider 实例名 | `main` |
| `providers.<name>.protocol` | 四协议之一 | 必填 |
| `providers.<name>.model` / `.api_key` / `.base_url` / `.timeout` / `.context_window` | 实例参数 | 见示例 |
| `providers.<name>.vendor` | 显式模型语义（`deepseek`，仅 OpenAI 兼容协议） | `null` |
| `agent.system_prompt_file` | 系统提示词单文件路径，启动时读取一次 | `prompts/system.md` |
| `agent.thinking` | 统一思考强度：`true` / `false` / `minimal` / `low` / `medium` / `high` / `xhigh` / `max` | `true` |
| `agent.show_thinking` | 仅在游戏内以灰色流式输出思考内容，不参与模型请求 | `false` |
| `agent.thinking_summary` | 显式 `true` 时请求可读思考摘要；`null` 交给 provider 默认 | `null` |
| `agent.compaction.enabled` | 摘要式上下文压缩开关；关闭时历史原样送入模型 | `true` |
| `agent.compaction.trigger_tokens` | 绝对 token 触发阈值；与 `trigger_ratio` 互斥 | `null` |
| `agent.compaction.trigger_ratio` | 触发阈值占模型窗口的比例；与 `trigger_tokens` 互斥 | `null` |
| `agent.compaction.keep_ratio` | 压缩后保留的逐字尾部占阈值的比例（必须 `< 1`） | `0.5` |
| `agent.compaction.notify_in_game` | 压缩开始 / 失败时发灰色 tellraw | `true` |
| `agent.compaction.summary_max_tokens` | 摘要正文 token 上限 | `1200` |
| `agent.compaction.timeout_seconds` | 摘要调用超时（秒） | `30.0` |
| `agent.compaction.provider` | 摘要使用的 provider 实例；`null` = 本轮实例 | `null` |
| `agent.mid_turn.mode` | 回合中途消息语义：`steer` 注入当前 run，`queue` 排在当前轮之后 | `steer` |
| `agent.mid_turn.notify_in_game` | steer 受理时发一条灰色 tellraw 提示 | `true` |
| `agent.context_output_reserve_tokens` | 为输出预留的 token | `1024` |
| `agent.request_limit` / `tool_calls_limit` | 单次运行限制 | `8` / `4` |
| `agent.run_timeout` / `request_timeout` | 超时（秒） | `180` / `90` |
| `agent.agent_retries` | Agent 重试次数 | `3` |
| `agent.max_pending_per_player` | 每玩家排队上限 | `4` |
| `agent.wiki_base_url` / `agent.wiki_timeout_seconds` | Wiki 服务地址与请求超时 | `https://mcwiki.rice-awa.top` / `10` |
| `agent.wiki_max_chars` | 单次 `wiki_get_page` 返回字符上限 | `8000` |
| `agent.mcp.enabled` | MCP 总开关；关闭时零网络请求、不显示 MCP 工具 | `true` |
| `agent.mcp.servers[]` | 每个 server 的 `name` / `transport`（`http` / `stdio`）/ `enabled` / `timeout_seconds`；`http` 用 `url`，`stdio` 用 `command` / `args` / `env` / `cwd`，字段互斥 | 内置 `sapi_docs` HTTP server |
| `agent.command_denylist` | 宿主命令 denylist（大小写不敏感，前导 `/` 会被忽略） | 见示例 |
| `agent.enabled_tools` | 显式启用的工具名列表；存在时以它为准，`disabled_tools` 被忽略 | `null`（全部启用） |
| `agent.disabled_tools` | 禁用的工具名列表；未知工具名会让启动失败并指出字段 | `[]` |
| `agent.dynamic_js.enabled` | 管理员动态 JS 执行；关闭时四个 `*_js` 工具强制禁用，优先于 `enabled_tools` | `false` |
| `agent.dynamic_js.max_code_bytes` / `timeout_ms` / `max_subscriptions` | 代码字节上限、Host 请求截止与订阅上限 | `16384` / `3000` / `32` |
| `agent.dynamic_js.guards_file` / `audit_file` | 双端共享准入规则与审计路径；网关构造时无条件校验 | 见示例 |
| `agent.dynamic_js.notify_risk` / `allow_commands` | 首次执行风险提示 / 是否授予 `ctx.cmd` | `true` / `true` |
| `flow_control.*` | 出站长文本分片与刷新节奏 | 见示例 |
| `websocket.*` | ping / 队列 / 大小限制 | 见示例 |
| `minecraft.command_tree` | 层级命令树：稳定节点 ID + `aliases` / `type` / `children` | 见示例 |
| `minecraft.chat_mentions` | 触发聊天的提及标记（大小写不敏感） | `["@ai", "＠ai"]` |
| `storage.conversations_dir` | JSONL 对话历史根目录 | `data/conversations_v2` |
| `storage.tokens_file` | 按玩家持久化的 JWT 文件 | `data/tokens.json` |
| `storage.broadcast_file` | AI 广播策略文件（原子写入，启动时加载一次） | `data/broadcast.json` |
| `auth.admins` | 管理员玩家名列表（大小写不敏感，`dev_mode` 下无需配置） | `[]` |
| `logging.*` | 级别、文件、原始日志开关 | `INFO`；raw log 默认 `false` |
| `logfire.*` | Logfire 上传与本地审计（`audit_db`）开关 | 启用；本地审计写 `data/audit.sqlite3` |
| `dev_mode` | 开发模式（跳过登录） | `false` |

旧配置中的 `agent.instructions` 与 `agent.prompt_dir` 不再接受；启动会报未知字段。
迁移时把旧提示词写入 `prompts/system.md`，并把 provider 的 `profile` 改为 `vendor`，
其余配置保持不变。

### `.env`

只保留敏感变量：`SECRET_KEY`、`WEBSOCKET_PASSWORD`、`DEEPSEEK_API_KEY`、
`OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`GOOGLE_API_KEY`、`LOGFIRE_TOKEN`。
不要提交 `.env`。

### 可观测性（Logfire）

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
详见 [本地审计平台](docs/audit-platform.md)。

### 代码中访问配置

```python
from config.settings import get_settings

settings = get_settings()
print(settings.default_provider)
for name in settings.providers.names():
    print(name, settings.providers.get(name).protocol)
```

## Addon

仓库内置产品 Addon，负责 MCBEWS/2 协商、DDUI 聊天面板和 `get_player_snapshot` 能力。
Addon 不内置线协议实现，直接引用同一 tag 的 `mcbe-ws-sdk/addon/scripts/**` 源码；编解码、
分片、重组与协商全部由 SDK 拥有。

```bash
python cli.py serve --dev

cd MCBE-AI-Agent-addon
pnpm install
pnpm test
pnpm build:production
pnpm mcaddon:production     # 打包 .mcaddon
pnpm local-deploy           # 部署到本地 Minecraft 开发目录
```

> **⚠️ 前置条件**：世界设置中必须开启 **实验性 API / Beta API**。未开启时行为包不会加载，
> 可信桥接玩家 `MCBEWS_BRIDGE` 也不会生成。

产品 Addon 的能力面包括宿主业务方法（`host.chat.submit`、`host.session.request`、
`host.events` 流）、SDK 默认的 `get_player_snapshot` / `get_inventory_snapshot`，以及产品
注册的 `run_world_command`、`get_look_block`、`find_entities`。命令策略由宿主决定：
`services/agent/command_policy.py` 在调用前检查 `agent.command_denylist`，命中时不会发送到
游戏。方块写入能力仍未注册。连接必须进入 `READY_V2` 后业务才执行，旧 MCBEWS/1 路由会被
拒绝且无业务副作用。

DDUI 以宿主为会话权威：打开面板时通过 `host.session.request` 的 `list` / `history` 同步
当前 active 会话与最近轮次；游戏内切换会话会发布 `session.changed`，面板收到后更新 active
并重新拉取历史。设置中的「清空本地显示记录」已改为「刷新显示」；保存/恢复/删除会话文件
的面板已移除，旧 `switch` 动作用 `resume` 代替，列表显示 `#数字编号`。

## 部署

### Termux（Android）

见 [docs/termux.md](docs/termux.md)。

### 其他平台

纯 Python 服务 + Minecraft Addon，支持 Windows / Linux / macOS：

1. `python cli.py init` 并填写 `.env` / `config.json`
2. `pip install -r requirements.txt`
3. `python cli.py serve`

生产环境建议使用反向代理 + HTTPS 接入 WebSocket。

## 故障排查

### 连接失败

```bash
ss -tulpn | grep 8080          # 确认端口在监听
python cli.py info             # 确认 host/port 与 provider 配置
```

确认游戏侧已启用 WebSocket、关闭加密，并使用 `ws://` 而不是 `wss://`。

### LLM 请求失败

```bash
python cli.py test-provider main
tail -f logs/app.log
```

### 配置加载失败

错误信息会指出缺失的 JSON 路径或环境变量名。常见原因：

- `config.json` 仍是旧版扁平 provider 格式 → 按本 README 改写为 `providers` 实例。
- `${VAR}` 引用的变量没有在 `.env` 或进程环境中设置。provider 的 `api_key` 缺值只警告、
  不阻塞启动；`auth` 等位置的 `${VAR}` 缺值仍会让启动失败。
- provider 实例列在 `python cli.py info` 里但带「缺少 API Key」→ 在 `.env` 填好对应变量
  后重启；不填则切到该实例会失败。

### 内存 / 并发过高

```json
{
  "agent": { "max_pending_per_player": 2 },
  "websocket": { "max_queue": 16 }
}
```

## 文档

- [开发文档](docs/dev/development.md)
- [Agent 工具迁移记录](docs/dev/agent-tools-migration.md)
- [本地审计平台](docs/audit-platform.md)
- [Termux 部署](docs/termux.md)
- [协作与 Git 规范](AGENTS.md)

## 许可证

本项目以 [GNU Affero 通用公共许可证 v3.0 或更新版本](https://www.gnu.org/licenses/agpl-3.0.html)
（SPDX：`AGPL-3.0-or-later`）授权，完整条款见 [LICENSE](LICENSE)。

AGPLv3 在 GPLv3 基础上增加了第 13 条（网络使用）：如果你**修改**了本项目并通过网络向他人
提供服务（例如自建服务器让玩家远程连接），必须向这些远程用户提供获取完整对应源码的机会。
仅运行未修改的官方版本不触发第 13 条，但 GPL 的分发义务仍然适用。

2.7.0 之前的版本仍按其发布时的 MIT 许可证授权，已分发的副本不受本次变更影响。
`mcbe-ws-sdk` 是独立仓库，继续按 MIT 授权。
