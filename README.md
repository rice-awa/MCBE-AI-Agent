<p align="center">
  <img src="docs/assets/banner.svg" width="100%" alt="MCBE AI Agent">
</p>

<p align="center"><strong>你的 Minecraft 基岩版 AI 助手</strong></p>
<p align="center"><strong>简体中文</strong> · <a href="README_EN.md">English</a></p>

<p align="center">
  <img alt="Minecraft Bedrock" src="https://img.shields.io/badge/Minecraft-Bedrock-338555?style=flat-square">
  <a href="requirements.txt"><img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&amp;logo=python&amp;logoColor=white"></a>
  <img alt="Pydantic AI" src="https://img.shields.io/badge/Pydantic-AI-C02F65?style=flat-square&amp;logo=pydantic&amp;logoColor=white">
  <a href="LICENSE"><img alt="AGPL-3.0-or-later" src="https://img.shields.io/badge/License-AGPL--3.0%2B-436097?style=flat-square"></a>
  <a href="https://github.com/rice-awa/MCBE-AI-Agent/releases"><img alt="Latest release" src="https://img.shields.io/github/v/release/rice-awa/MCBE-AI-Agent?style=flat-square&amp;logo=github&amp;color=ae581d"></a>
</p>

<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="#常用命令">常用命令</a> ·
  <a href="#进阶玩法">进阶玩法</a> ·
  <a href="docs/configuration.md">配置</a> ·
  <a href="https://github.com/rice-awa/MCBE-AI-Agent/releases">下载</a>
</p>

在游戏聊天栏输入 `@ai` 就能提问。MCBE AI Agent 能查看你的背包、辨认准星对着的方块，还能查 Minecraft Wiki。比如：

> @ai 我想做个附魔台，看看背包里还缺哪些材料？

> @ai 我面前这块矿石用石镐能挖吗？

和朋友一起玩时，每个人都有自己的对话记录和模型选择。想给世界加点新规则？试试[用自然语言设计小游戏](#进阶玩法)。

## 演示视频

https://github.com/user-attachments/assets/894f823c-8a2e-43f8-8e96-95831ae956b0

45 秒看完整流程：喊一句 `@ai` 查背包、辨认准星对着的方块，再用一句话让世界在你面前长出双人乒乓球小游戏。画面为玩法模拟，非实机录屏。

## 快速开始

你需要 **Minecraft 基岩版**、**Python 3.11+** 和一个模型服务的 API Key。
游戏里装 Addon，电脑上运行 Python 服务。下面以同一台电脑和默认的 DeepSeek 为例。

> **从旧版升级？** 先[迁移命令配置](docs/configuration.md#迁移游戏内命令)，并更新自动化脚本。旧的 `AI 对话 list` 现在会把「对话 list」发给模型，查对话请用 `#list`。

### 1. 准备配套的服务端和 Addon

- **使用正式版**：从[同一次发布](https://github.com/rice-awa/MCBE-AI-Agent/releases)下载 `-src.zip` 和 `.mcaddon`，解压源码。旧版功能和命令以压缩包内的 README 为准。
- **体验开发版功能**：下载 [dev 源码](https://github.com/rice-awa/MCBE-AI-Agent/archive/refs/heads/dev.zip)，解压后[构建对应的 Addon](docs/build-addon.md)。不要混用旧版安装包。

打开 `.mcaddon` 导入游戏。在世界设置中启用**行为包、资源包和测试版 API（Beta APIs）**。
默认使用明文 WS，请只在可信网络中使用。按下文快速开始时，在游戏中启用 WebSocket，
关闭“需要加密的 WebSocket”。需要 TLS 时，见[启用 WSS](docs/configuration.md#启用游戏连接-wss)。

### 2. 运行启动脚本

在包含 `cli.py` 的目录打开终端，运行对应的命令。首次启动会创建 `.venv`、安装依赖、生成缺失的 `config.json` 和 `.env`，然后启动服务和[本机审计面板](http://127.0.0.1:8765)。以后用同一条命令启动即可。

| 系统 | 启动 | 临时改用端口 `25566` |
| --- | --- | --- |
| Windows PowerShell | `.\start.ps1` | `.\start.ps1 --port 25566` |
| Linux / macOS（Bash） | `bash start.sh` | `bash start.sh --port 25566` |

脚本读取 `config.json` 中的 `server.host` 和 `server.port`，示例配置为 `0.0.0.0:8080`。只在本机使用时可将 `server.host` 改为 `127.0.0.1`。临时传入 `--host` 或 `--port` 只对本次启动生效。

### 3. 填写模型密钥并重启

按 `Ctrl+C` 停止服务，打开 `.env`。新建的文件里有随机生成的 `SECRET_KEY` 和登录密码 `WEBSOCKET_PASSWORD`。保留签名密钥，记下登录密码，填入你的模型密钥。

```dotenv
DEEPSEEK_API_KEY=填入你的密钥
```

其他模型的密钥可以留空。使用其他服务时，先[切换模型](#切换模型)。保存文件后重新运行第 2 步的启动命令。

### 4. 回到游戏

保持终端开着，进入世界，逐行发送。看到连接成功提示后再登录，密码用上一步设置的值。

```text
/wsserver 127.0.0.1:8080
#login 你的登录密码
@ai 我现在在哪个维度？
```

如果换了端口，把 `8080` 改成实际端口。跨设备连接时，把 `127.0.0.1` 换成运行服务的电脑的局域网 IP。[连接或回复有问题？](docs/troubleshooting.md)

收到回复后，试着在聊天栏或游戏内面板连续问两个问题：

> @ai 我想用红、黄、蓝三种羊毛搭一座 9 格长、1 格宽的桥，每种颜色用 3 块。背包里的羊毛够吗？

> @ai 缺的颜色怎么染出来？

## 常用命令

| 想做什么 | 在聊天栏输入 |
| --- | --- |
| 向 AI 提问 | `AI 你好` 或 `@ai 你好` |
| 停止自己的当前和排队请求 | `#stop` |
| 新建对话，保留历史 | `#new`（`#session new`） |
| 列出自己的对话 | `#list`（`#session list`） |
| 恢复编号 2 的对话 | `#resume 2`（`#session resume 2`） |
| 查看模型实例 | `#models`（`#model list`） |
| 切换自己的模型 | `#use main`（`#model use main`） |
| 查看帮助 | `#help` 或 `#help session` |

每位玩家单独登录。重连后会尝试恢复登录，直接提问会开始新对话。普通玩家默认可聊天、查询和管理自己的对话。管理员可用 `#broadcast on` 在当前世界实时公开提问和 AI 回复，`#broadcast status` 查看设置。[全部命令](docs/commands.md)

## 给玩家授权

把管理员游戏名写入 `config.json` 的 `auth.admins`，重启后即可使用 `#perms`。例如，`#perms user Steve role builder` 让 Steve 能切换模型和执行游戏命令。要只在当前存档禁用命令，再输入 `#perms world user Steve set mcai.command false`。

**升级后普通玩家默认失去这两项能力。** 无需新建权限文件，首次成功修改才会保存差异。[四个预设与升级示例](docs/configuration.md#玩家权限与升级) · [管理命令](docs/commands.md#管理玩家权限)

## 切换模型

在 `.env` 中填写对应密钥，将 `config.json` 的 `providers.default` 改为实例名并重启。有 `mcai.model` 权限时，用 `#use anthropic` 只切换自己的模型，已受理的请求仍由原实例处理。

| 服务 | 示例实例名 | 密钥变量 |
| --- | --- | --- |
| DeepSeek | `main` | `DEEPSEEK_API_KEY` |
| OpenAI Responses | `openai-responses` | `OPENAI_API_KEY` |
| Anthropic | `anthropic` | `ANTHROPIC_API_KEY` |
| Google Gemini | `gemini` | `GOOGLE_API_KEY` |

**调整思考强度**：在 `config.json` 的 `agent` 下设置 `"thinking": "high"`，所有实例共用。
只想为某个模型关闭思考，就在对应实例下写 `"thinking": false`。运行 `python cli.py info` 查看各实例的设置和来源。[强度档位和思考显示](docs/configuration.md#调整思考强度)

## 进阶玩法

### 和朋友打一局乒乓球

和朋友找块空地，由管理员在聊天栏里说：

> @ai 在这儿用方块搭个双人乒乓球小游戏

让 AI 搭好球台、球网和球拍，按它说的方式试着接几球。觉得太难？直接接着说：

> @ai 球慢点，球拍加宽两格

打顺手了，再来一句 `@ai 谁先拿 5 分谁赢`。

开玩前先[在世界副本中启用动态 JS](docs/dynamic-js.md)。搭建会改动方块，停赛不会自动拆掉球台。[怎么停赛或排查问题？](docs/dynamic-js.md#乒乓球调试)

## 长程任务与断点续做

Host 不再按整轮或单次流式回复的累计时长中断对话。模型服务商仍可能有自己的时限。单个工具超时，模型会在同一轮收到错误，可以核对现场、调整方案或向你说明情况。想自己叫停，用 `#stop`。

### 预算

| 项目 | 默认值 | 说明 |
| --- | --- | --- |
| 模型请求 / 工具调用 | 300 次 / 1000 次 | 分别计数，任一用到 80% 时模型收到收尾提醒 |
| 首次输出与网络等待 | 300 秒 | 实例显式配置 `timeout` 时优先，否则用 `agent.request_timeout` |
| 模型流空闲 | 300 秒 | `agent.idle_timeout` 限制出流后等待后续内容的时间；工具执行不计入，连接心跳不续期 |
| 单次工具执行 | 120 秒 | 默认用 `agent.tool_timeout`。模型可用 `timeout_seconds` 单独调整本次等待时间；命令、脚本等工具自身较短的时限仍生效 |

**升级后重启 Host 即可。** 旧的 `agent.run_timeout` 已停用，即使写了 `180` 也不会截断对话，可删除该字段。原有的请求和工具次数上限仍有效。用 `python cli.py info` 查看实际预算和各实例的等待时限。

### 中断后怎么接着做

在原对话里直接说“继续”，也可以改要求，例如“改用 fill，把两个角点之间的地面铺成石头”。AI 能看到中断前的请求、已送达的补充和工具回执，优先按你的新要求处理。

断线或服务重启后，用 `#list` 找到原对话，再用 `#resume <数字>` 切回去。`#list` 的轮数包含已开始运行的中断轮次。没有回执的操作结果未知，续做前应先核对现场。AI 可以按需用 `todo` 查看计划、补充要求和操作回执。进度默认保存在 `data/conversations_v2/progress.sqlite3`，按世界、玩家和对话隔离；有效能力不等价或旧记录缺少能力信息时不能恢复，请新建对话。

已下发的写操作在回执超时后可能已经生效。宿主不会自动重发；重试前先核对现场，避免重复修改。进度保存失败会单独提示，不改变工具实际返回的结果。

### 工作区与调度

想以后继续改球速、加玩法，先开启工作区。可以先说“只试玩贪吃蛇，别重启乒乓球”，再说“把贪吃蛇接入整包”。独立试玩无需改主入口（默认 `src/main.ts`）。要分享时，[导出一个包含全部已接入玩法的 `.mcaddon`](docs/dynamic-js.md#把工作区交给别人)。

开启 `agent.workspace.enabled` 后，有工作区权限的玩家首次在某个世界对话时，服务会在 `<root_dir>/<world_id>/` 创建工程和入口目录。`root_dir` 默认是 `data/workspaces`。同一世界获授权的玩家能同时修改不同文件。修改同一文件发生冲突时，需重读合并，不能直接覆盖。重连后仍使用原工程。导出按 `<output_dir>/<server_id>/<world_id>/` 分别保留。若 Addon 无法提供世界 UUID，聊天仍可用，工作区工具暂不可用。

服务启动时统一准备 esbuild：先找 `agent.workspace.export.esbuild_path`（默认在 `PATH` 上查找），再用缓存 `~/.cache/mcbe-ai-agent/esbuild/0.27.7/`，都没有时用 npm 安装固定版本 0.27.7 并校验。安装发生在工作区之外的缓存目录，不执行工作区内的安装脚本。

断网且没有缓存时启动不会失败：`workspace_status` 返回 `compiler_available: false` 和原因，模型在写代码前就能看到；聊天、源码编辑和 `dev` 模式导出照常可用，`run_workspace` 与 `runtime` 导出返回 `ESBUILD_MISSING`。恢复网络，或把 `agent.workspace.export.esbuild_path` 指向本机已有的 esbuild，重启即可。

有持久部署权限并开启工作区和动态 JS 后，说“做一个能反复玩的乒乓球”，AI 会优先把 TypeScript 源码留在工作区，持久部署到世界。只想临时试试就说“重开世界后不用保留”。一次性搭场用 `execute_js`，避免每次重载重复施工。以后可以问“乒乓球现在运行的是我改过的版本吗？”见[运行与部署](docs/dynamic-js.md#哪些规则会留下来)。

## 更多文档

[配置与兼容接口](docs/configuration.md) · [Android / Termux](docs/termux.md) · [本地审计](docs/audit-platform.md) · [命令升级与回退](docs/configuration.md#迁移游戏内命令)

欢迎[反馈问题](https://github.com/rice-awa/MCBE-AI-Agent/issues)。参与开发请读[开发指南](.trellis/README.md)和[贡献规范](AGENTS.md)，PR 提交到 `dev`。

## 致谢

依赖与设计参考的使用范围见 [NOTICE](NOTICE)。

| 项目 | 用在哪里 | 许可证 |
| --- | --- | --- |
| [Pydantic AI](https://github.com/pydantic/pydantic-ai) | Agent 运行与模型接入 | [MIT](NOTICE) |
| [Pydantic AI Harness](https://github.com/pydantic/pydantic-ai/tree/main/pydantic_ai_harness) | 上下文压缩、系统提醒、技能加载与工作区文件工具 | [MIT](NOTICE) |
| [JaylyDev/interpreter](https://github.com/JaylyDev/interpreter) | Addon 动态 JS 执行器：`eval` 能力、错误栈映射、按刻调度 | [GPL-3.0](https://github.com/JaylyDev/interpreter/blob/main/LICENSE) |
| [JaylyDev/GametestDB](https://github.com/JaylyDev/GametestDB) 的 `timers.ts` | 按刻计时映射 | [MIT](https://github.com/JaylyDev/GametestDB/blob/main/LICENSE) |
| [deepseek-ai/deepseek-harness](https://github.com/deepseek-ai/deepseek-harness) | 审计前端轨迹界面（紧凑账本、时间概览条、右侧 inspector），参考 `packages/client/ui-trajectory` | [MIT](https://github.com/deepseek-ai/deepseek-harness/blob/master/LICENSE) |

GPL-3.0 与 AGPL-3.0-or-later 的组合同 GPLv3 第 13 条允许；本仓库新增代码仍按 AGPL-3.0-or-later 发布。

源自 [MCBE WebSocket GPT](https://github.com/rice-awa/MCBE_WebSocket_gpt)。自 v2.7.0 起采用 [AGPL-3.0-or-later](LICENSE)，此前版本沿用 MIT。
