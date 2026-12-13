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

<p align="center">
  <a href="docs/assets/promo.mp4"><img src="docs/assets/promo-cover.jpg" width="100%" alt="MCBE AI Agent 45 秒演示：查背包、辨认方块、一句话造出双人乒乓球小游戏"></a>
</p>

45 秒看完整流程：喊一句 `@ai` 查背包、辨认准星对着的方块，再用一句话让世界在你面前长出双人乒乓球小游戏。点封面播放。画面为玩法模拟，非实机录屏。

## 快速开始

你需要 **Minecraft 基岩版**、**Python 3.11+** 和一个模型服务的 API Key。
游戏里装 Addon，电脑上运行 Python 服务。下面以同一台电脑和默认的 DeepSeek 为例。

### 1. 准备配套的服务端和 Addon

- **使用正式版**：从[同一次发布](https://github.com/rice-awa/MCBE-AI-Agent/releases)下载 `-src.zip` 和 `.mcaddon`，解压源码。旧版功能和命令以压缩包内的 README 为准。
- **体验开发版功能**：下载 [dev 源码](https://github.com/rice-awa/MCBE-AI-Agent/archive/refs/heads/dev.zip)，解压后[构建对应的 Addon](docs/build-addon.md)。不要混用旧版安装包。

打开 `.mcaddon` 导入游戏。在世界设置中启用**行为包、资源包和测试版 API（Beta APIs）**。
在游戏设置中启用 WebSocket，关闭“需要加密的 WebSocket”。默认连接是明文的，请只在可信网络中使用。

### 2. 安装并初始化

在包含 `cli.py` 的目录打开终端，按系统选择一组命令：

**Windows PowerShell**

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

**Linux / macOS**

```bash
python3 -m venv .venv
source .venv/bin/activate
```

激活环境后，安装依赖并创建配置和数据目录：

```bash
python -m pip install -r requirements.txt
python cli.py init
python -c "from pathlib import Path; Path('data').mkdir(exist_ok=True)"
```

### 3. 配置模型并启动

打开 `.env`，保留自动生成的 `SECRET_KEY`，修改以下两项：

```dotenv
WEBSOCKET_PASSWORD=换成自己的登录密码
DEEPSEEK_API_KEY=填入你的密钥
```

其他模型的密钥可以留空。如果你用的是 DeepSeek，直接启动服务即可。使用其他服务时，先[切换模型](#切换模型)。

```bash
python cli.py serve
```

### 4. 回到游戏

保持终端开着，进入世界，逐行发送。看到连接成功提示后再登录，密码用上一步设置的值。

```text
/wsserver 127.0.0.1:8080
#登录 你的登录密码
@ai 我现在在哪个维度？
```

跨设备连接时，把 `127.0.0.1` 换成运行服务的电脑的局域网 IP。[连接或回复有问题？](docs/troubleshooting.md)

收到回复后，试着在聊天栏或游戏内面板连续问两个问题：

> @ai 我想用红、黄、蓝三种羊毛搭一座 9 格长、1 格宽的桥，每种颜色用 3 块。背包里的羊毛够吗？

> @ai 缺的颜色怎么染出来？

## 常用命令

| 想做什么 | 在聊天栏输入 |
| --- | --- |
| 向 AI 提问 | `AI 你好` 或 `@ai 你好` |
| 停止本次请求 | `#stop` |
| 新建对话 | `AI 对话 new` |
| 找回旧对话 | `AI 对话 list`，再用 `AI 对话 resume 2` 恢复编号 2 |
| 查看帮助 | `帮助` |

每位玩家单独登录。重连后默认开始新对话，历史仍可恢复。[全部命令与别名](docs/commands.md)

## 切换模型

在 `.env` 中填写对应密钥，将 `config.json` 的 `providers.default` 改为实例名并重启。游戏里用 `切换模型 list` 查看列表，`切换模型 anthropic` 只切换自己的模型。

| 服务 | 示例实例名 | 密钥变量 |
| --- | --- | --- |
| DeepSeek | `main` | `DEEPSEEK_API_KEY` |
| OpenAI Responses | `openai-responses` | `OPENAI_API_KEY` |
| Anthropic | `anthropic` | `ANTHROPIC_API_KEY` |
| Google Gemini | `gemini` | `GOOGLE_API_KEY` |

## 进阶玩法

刚才搭桥时，AI 帮你核对了材料。如果想让游戏在你**每放下一块羊毛时自动判断颜色、记录进度**，就可以用动态 JS。你在聊天里描述规则，AI 编写 JavaScript，交给当前世界的 Addon 运行。调整规则时不用重新打包。

**动态 JS 默认关闭，仅限管理员。** 脚本可以修改世界。先[在世界副本中启用动态 JS](docs/dynamic-js.md)，再准备一些红、黄、蓝三色羊毛，试试下面的彩虹桥挑战。

### 1. 先让游戏识别颜色

> @ai 给我添加一个叫 rainbow 的个人规则。每次我放下羊毛，就在屏幕上显示它的颜色。忽略其他方块。

放一块红羊毛，再放一块石头。你应该只看到一次“红色”提示。这样就知道游戏能识别你的搭桥动作了。

### 2. 把颜色提示变成计分挑战

> @ai 修改 rainbow：从红色开始，按红、黄、蓝循环铺羊毛。每放对一块就显示进度和下一个颜色。放错时进度归零，保留已经铺好的方块。连续放对 9 块就显示通关。

先放红色，预期看到“1/9，下一块：黄色”。故意放一块蓝色，检查进度是否归零。接着按红、黄、蓝的顺序铺三轮，看看第 9 块放下时能否通关。

玩完后发送 `@ai 取消我的 rainbow 订阅`。想让朋友也能参加，或下次打开世界时继续玩？参见[如何保存为世界规则](docs/dynamic-js.md#哪些规则会留下来)。

## 长程任务与断点续做

脚本超时后，回到原对话直接说下一步，例如「改用 fill，把两个角点之间的地面铺成石头」。可以换范围，也可以只问进度，无需先说「继续」。

### 预算

| 项目 | 新默认值 | 说明 |
| --- | --- | --- |
| 整轮时限 | 3600 秒 | 设为 `null` 可关闭，其余限制仍然生效 |
| 模型请求 / 工具调用 | 300 次 / 1000 次 | 分别计数，任一用到 80% 时模型收到收尾提醒 |
| 单次请求超时 | 300 秒 | 实例显式配置 `timeout` 时优先，否则用 `agent.request_timeout` |
| 空闲超时 | 300 秒 | 流式增量和工具进展会刷新，连接心跳不算 |

`python cli.py info` 会打印实际生效的整轮、空闲、请求、工具、重试预算（以及编译超时与写锁租约），并在每个 provider 行标注该实例的单次请求超时。

升级不会覆盖已有配置：`config.json` 里显式写过的值继续生效，例如仍写着 `"run_timeout": 180.0` 的旧配置会保持 180 秒。想用新默认值，把 `run_timeout` / `request_limit` / `tool_calls_limit` 从 `config.json` 删掉再重启。旧 provider 没写 `timeout` 时，单次请求超时会从旧的 60 秒默认值变为 `agent.request_timeout`。

### 中断后怎么接着做

断线或服务重启后，用 `AI 对话 list` 找到原对话，再用 `AI 对话 resume <数字>` 切回去。对话历史只保存成功轮次。AI 可以按需用 `todo` 查看计划、补充要求和操作回执。进度默认保存在 `data/conversations_v2/progress.sqlite3`，按世界、玩家和对话隔离；管理员权限变化后不能读取旧进度。

超时表示没收到确定结果，原操作可能已生效。宿主不会自动重发；AI 会根据最新要求和已有证据决定下一步。重复操作可能叠加效果。进度保存失败会单独提示，不改变工具实际返回的结果。

### 工作区与调度

开启 `agent.workspace.enabled` 后，管理员首次在某个世界对话时，服务会在 `<root_dir>/<world_id>/` 创建工程和入口目录。`root_dir` 默认是 `data/workspaces`。同一世界的管理员共享源码和写锁，重连后继续使用原工程。导出按 `<output_dir>/<server_id>/<world_id>/` 分别保留。若 Addon 无法提供世界 UUID，聊天仍可用，工作区工具暂不可用。

**升级旧工程**：先把配置中的 `root_dir` 从 `data/workspaces/default` 改为 `data/workspaces`。进入目标世界，让 Agent 调用 `workspace_status` 查看 `world_id`。停止服务后，将旧目录中的源码和项目配置复制到对应 UUID 目录，不要覆盖已有文件或复制 `build/`。服务不会自动迁移。若保留原配置，UUID 目录会建在 `default/` 下。复制存档可能保留相同 UUID，此时两个副本仍共享工程。

服务启动时统一准备 esbuild：先找 `agent.workspace.export.esbuild_path`（默认在 `PATH` 上查找），再用缓存 `~/.cache/mcbe-ai-agent/esbuild/0.27.7/`，都没有时用 npm 安装固定版本 0.27.7 并校验。安装发生在工作区之外的缓存目录，不执行工作区内的安装脚本。

断网且没有缓存时启动不会失败：`workspace_status` 返回 `compiler_available: false` 和原因，模型在写代码前就能看到；聊天、源码编辑和 `dev` 模式导出照常可用，`run_workspace` 与 `runtime` 导出返回 `ESBUILD_MISSING`。恢复网络，或把 `agent.workspace.export.esbuild_path` 指向本机已有的 esbuild，重启即可。

动态 JS 还能让游戏框架负责计时，模型只写单次逻辑：`ctx.every(key, ticks, step)` 按刻重复、`ctx.after(ticks, step)` 延后一次、`ctx.batch(key, items, step)` 分批推进、`ctx.stop(key)` 在脚本内停止。给 `execute_js` 传稳定的 `deployment_id`（如 `pong-main`）注册的是**正式部署**，本轮请求结束后继续运行，同玩家同 ID 再次成功注册会整体替换旧版；不传 ID 的是**临时作业**，本轮结束就清理。`list_js_subscriptions` 返回的 `schedules` 里，`scheduled` 只代表已排程，`last_success_tick`、`completed`、`total`、`error` 才是运行证据。

## 更多文档

[配置与兼容接口](docs/configuration.md) · [Android / Termux](docs/termux.md) · [本地审计](docs/audit-platform.md) · [旧版升级](docs/dev/migration-from-pre-refactor.md)

欢迎[反馈问题](https://github.com/rice-awa/MCBE-AI-Agent/issues)。参与开发请读[开发指南](docs/dev/development.md)和[贡献规范](AGENTS.md)，PR 提交到 `dev`。

## 致谢

本项目的设计和部分实现参考了下面这些开源项目，具体使用范围与许可全文见 [NOTICE](NOTICE)。

| 项目 | 用在哪里 | 许可证 |
| --- | --- | --- |
| [JaylyDev/interpreter](https://github.com/JaylyDev/interpreter) | Addon 动态 JS 执行器：`eval` 能力、错误栈映射、按刻调度 | [GPL-3.0](https://github.com/JaylyDev/interpreter/blob/main/LICENSE) |
| [JaylyDev/GametestDB](https://github.com/JaylyDev/GametestDB) 的 `timers.ts` | 按刻计时映射 | [MIT](https://github.com/JaylyDev/GametestDB/blob/main/LICENSE) |
| [deepseek-ai/deepseek-harness](https://github.com/deepseek-ai/deepseek-harness) | 审计前端轨迹界面（紧凑账本、时间概览条、右侧 inspector），参考 `packages/client/ui-trajectory` | [MIT](https://github.com/deepseek-ai/deepseek-harness/blob/master/LICENSE) |

GPL-3.0 与 AGPL-3.0-or-later 的组合同 GPLv3 第 13 条允许；本仓库新增代码仍按 AGPL-3.0-or-later 发布。

源自 [MCBE WebSocket GPT](https://github.com/rice-awa/MCBE_WebSocket_gpt)。自 v2.7.0 起采用 [AGPL-3.0-or-later](LICENSE)，此前版本沿用 MIT。
