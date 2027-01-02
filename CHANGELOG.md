# Changelog

本文件手工维护版本历史。GitHub 发布页会完整展示对应版本的内容，并附上安装包和版本对比链接。

## [Unreleased]

### Agent

- 普通玩家也可使用启用的 `read_skill`，读取通用和自定义 Skill；动态 JS、工作区及导出指南和执行权限仍受管理员限制。

### 世界部署

- 类型检查器缺失、超时或繁忙时，动态 JS 和工作区仍可运行。明确的类型错误、编译错误和安全规则违规仍会阻止下发。
- 动态 JS 首次运行不再发送聊天提醒，旧配置中的 `notify_risk` 可删除。脚本诊断不再逐条报告 `any`。
- 生成工作区和动态 JS 玩法时，默认让同世界玩家都能使用，个人进度互不干扰。明确只给本人或指定玩家使用时，按要求限制。
- 工作区编译产物和动态 JS 单段代码的默认上限从 16 KiB 提高到 32 KiB，最高可配到 48 KiB。已有配置保留原值，调高前请同步更新 Addon。
- 发布空间不足时说明整表所需容量、缺口和入口是否已执行。停用仍保留记录；持久化结果未知时先核查存档。
- 分片存储候选版（未实机验证，暂不发布）：单片最多 24 KiB，世界逻辑预算 256 KiB。升级前备份世界，首次成功写入后旧版无法直接读取，回退须恢复迁移前备份和配套版本。

### 审计

- 账本在模型调用前列出技能目录、工作目录等额外指令，同一会话内内容不变时只显示一次。点击可核对原文并跳到对应的系统指令。
- 切换会话时先显示问答预览，已结束轮次直接读取保存的轨迹。审计记录在写入时脱敏；升级前请停止旧版 Host 和查看器并备份审计库，首次启动会一次性清理旧记录。
- 切回「全部请求」或断线重连时自动更新多人运行状态。换搜索词后不再显示旧结果，加载失败可以重试。
- 会话头显示最近一次主模型输入；「模型上下文」标记压缩与切模，「本会话用量」可在每轮合计与单次调用之间切换，点击图表定位到原轮次。
- 对话轨迹用「上下文注入」区分系统提醒、预算提醒和脚本运行时反馈，点开可核对对应的模型输入。
- 「模型上下文」显示系统指令来源，默认打开最后一次主模型请求，分开展示输入与输出。无需再发一条消息就能查看最终回答。

## [2.11.0] - 2027-01-01

### 升级必读

- 请将 Host 和 Addon 一起升级到 2.11.0，以便核对部署版本、查看剩余容量，并使用新的脚本回调规则。
- **广播改为按世界保存，默认关闭，不继承旧全局开关和名单。** 管理员请在需要公开问答的世界执行 `#broadcast on`，或用 `#broadcast player "Alex Wu" on` 逐人恢复名单。
- 启动脚本不再读取 `HOST`、`PORT` 环境变量。请将监听地址和端口写入 `config.json` 的 `server.host` 和 `server.port`，或用 `--host`、`--port` 临时覆盖。
- 自定义工具名单请移除 `workspace_lock` 和 `workspace_unlock`。`agent.workspace.lock_lease_seconds` 已失效，可删除。见[多人工作区与旧配置迁移](https://github.com/rice-awa/MCBE-AI-Agent/blob/v2.11.0/docs/configuration.md#多人工作区与旧配置迁移)。

### 版本亮点

- 开启广播后，同一世界的玩家能实时看到聊天栏和面板里的提问、AI 中间回复和最终回复。提问者只收一份，工具提示仍为私聊。
- 启用动态 JS 和工作区后，AI 优先用 TypeScript 编写新玩法并保存到世界。重进世界后玩法自动恢复，还能核对运行中的版本是否与源码一致。
- 同一世界的管理员可以同时编辑不同文件，单独试玩或导出自己的玩法，无需修改共享入口。
- Windows 可用 `.\start.ps1` 启动。它和 `bash start.sh` 都会在首次运行时安装依赖、补齐配置并生成密钥。
- 审计页可以逐次对比同一轮的模型输入，查看关联工具的执行详情，也能对照 Token 用量和缓存命中率趋势。

### 广播与对话

- `#broadcast status` 查看当前世界的设置。`#broadcast off` 只关闭全员广播，名单内玩家的问答仍会公开；`#broadcast reset` 关闭广播并清空名单。重连后设置保留。
- 已受理的提问沿用提交时的可见范围。切换广播后，可见范围不同的补充消息会单独排队。世界身份尚未就绪时仅私聊。
- 长回复只在开头显示一次 `AI → 玩家名`，续行保留原有缩进。工具调用后的新回复会重新标明玩家。
- 上轮中断原因只在下一轮首次请求中提醒模型一次，不再混入玩家输入。游戏内减少了重复通知。

### 工作区与动态 JS

- 一次性操作仍使用内联脚本。新部署的玩法可在运行列表查看入口、版本和容量。需要临时试玩时，直接告诉 AI 重开世界后不用保留。
- 已有文件被他人修改时，写入会返回 `FILE_CHANGED` 和文件路径。重新读取后再合并；中断时未提交的草稿可[手动恢复](https://github.com/rice-awa/MCBE-AI-Agent/blob/v2.11.0/docs/configuration.md#多人工作区与旧配置迁移)。
- `run_workspace` 和 `export_workspace` 可用 `entry` 指定独立入口。省略时沿用配置的主入口，默认导出的 `.mcaddon` 包含已接入主入口的所有玩法。
- 内联 JS 在顶层直接注册的 `ctx.every`、`ctx.after` 回调支持有界 `for` 循环。入口和每个符合规则的回调分别计算，循环体累计最多执行 256 次。见[循环示例与诊断](https://github.com/rice-awa/MCBE-AI-Agent/blob/v2.11.0/docs/dynamic-js.md#计数循环在哪里能用)。

### 启动、模型请求与审计

- 启动脚本自动生成缺失的 `SECRET_KEY`，新建 `.env` 时还会随机生成登录密码 `WEBSOCKET_PASSWORD`。
- OpenAI 兼容网关返回 502、503、504 时，在首次输出时限内短暂退避，最多重试两次。已开始输出的请求不会重放。
- 审计账本单独显示仅在模型请求中出现的「提醒」。模型收到的工具回执保留诊断和执行状态，省去重复的核验指令。
- 用量页可按模型、玩家、会话和轮次查看明细。计算缓存命中率时，未报告的缓存用量按 0 计。

## [2.10.1] - 2026-12-27

### 版本亮点

- `agent.thinking` 可显式设为 `null`，让上游决定思考强度。默认值仍为 `true`。
- `python cli.py info` 现在会区分「不指定强度」「默认强度」和「关闭」，方便核对每个模型实例的实际配置。
- `gpt-6.3-astra` 通过配置了 `base_url` 的 Responses 网关调用时，发送固定的 `prompt_cache_key`，改善连续请求的前缀缓存命中率。

## [2.10.0] - 2026-12-27

### 升级必读

- **先备份 `config.json`，再删除 `minecraft` 下的 `command_tree`、`chat_mentions` 和 `commands`（如有）。** 即使值为空，保留这些字段也会导致 Host 无法启动。
- 同步升级 Host 和 Addon 到 2.10.0，按 `requirements.txt` 更新依赖（Pydantic AI 2.84.0、Pydantic AI Harness 1.0.0）。
- [更新脚本和欢迎语](https://github.com/rice-awa/MCBE-AI-Agent/blob/v2.10.0/docs/configuration.md#迁移游戏内命令)。旧别名和文字命令 `clear` 已移除。请用 `#list` 查看会话，旧写法 `AI 对话 list` 会发给模型，可能产生费用。
- 下行命令的默认预算从 461 B 降至 400 B，减少长 `#help` 或脚本事件导致的断线。已有配置请将 `flow_control.command_line_byte_budget` 改为 `400` 或删除该字段后重启 Host。
- 重启后 `agent.run_timeout` 不再生效，可删除。模型无响应时限和每轮用量限制仍然有效。

### 版本亮点

- 用 `#login` 登录，`#help` 查看可用命令。新建、列出和恢复会话可直接用 `#new`、`#list`、`#resume 2`，查看和切换模型可用 `#models`、`#use main`。
- 长对话不再因累计耗时而中断。单个工具超时后，模型可以在同一轮处理错误。
- 停止、断线或请求失败后，用 `#resume` 切回原会话即可接着做。没有回执的操作会标为结果未知，不自动重放。
- 审计页可按模型、会话和轮次查看缓存读写用量，也能从失败的工具调用跳到错误详情。
- 动态 JS 支持有界 `for` 计数循环，每段脚本各层循环体累计最多进入 256 次。

### 游戏命令与对话

- 所有已登录玩家都可以切换模型。广播仅管理员可用，必须明确写 `#broadcast global …`。
- 默认欢迎语和游戏面板会提示如何登录。帮助优先展示简写，并提醒新建或切换对话会取消未完成的请求。全服广播开启时，移出名单也会提示该玩家的问答仍会广播。
- 原会话保留中断前的请求、已送达的补充和工具回执。`#list` 的轮数包含已运行的中断轮次。
- 中途改口后，面板最终答复与历史一致。
- 切换模型后，新问题交给新实例，先前未送达的补充由原实例先处理。`#stop` 可取消续跑，停止后立即发出的新问题不会随旧轮丢失。下一轮不再接手已完成的计划。
- 单个工具超时后，模型可在同一轮处理错误。`agent.tool_timeout` 默认 120 秒，模型可用 `timeout_seconds` 覆盖单次调用的等待时间。工具自身更短的时限仍有效。已下发命令的回执超时标为结果未知，不自动重发。
- 摘要生成期间若会话有新消息，丢弃过期摘要并重读历史，计入提醒后按整轮裁剪请求副本。
- 并发聊天时，一轮提前结束或取消不再导致另一轮的 MCP 查询工具消失。

### 动态 JS 与工作区

- 动态 JS 明确提示计数循环的花括号和嵌套要求。确认未执行且只是循环格式有误时，模型可按诊断修正后继续。
- AI 停用或删除脚本时必须指明是个人调度还是世界部署，避免误停同名玩法。任务进度也会区分两者，保留订阅键和调度名中的连续空格。
- 普通玩家的 AI 不再收到管理员专用的动态 JS 工具。世界部署 ID 不合法、持久工程缺少 ID 或未启用持久化时，编译前就会提示原因。
- 关闭动态 JS 或命令权限后，宿主也会拒绝脚本发来的命令请求。
- 动态 JS 只在本次确实留下活动任务或监听器时确认登记。中英文指南区分入口时限与网关等待时间，说明如何核对监听器及停用个人调度。
- 脚本回执保留截断提示和预检警告，工作区分别标明诊断和运行结果是否截断。
- 退订后若引擎解绑失败，原发布者可在原对话中看到旧实例的清理错误和尝试次数。通知丢失时，宿主最多补查两次。

### 审计与模型请求

- 审计会话页分别标出失败轮次和失败的工具调用。点击可定位异常，从错误详情可直接查看下一轮首次模型请求中的玩家消息和提醒。
- 缓存用量未报告时与明确返回 0 分开显示，缓存不重复计入总量。
- `gpt-6.3-astra` 使用 Responses 协议时，固定系统指令和技能目录放在输入开头，可随对话前缀一起命中缓存。
- 模型收到更短的命令、世界查询和脚本回执。命令仍显示通道与原文，完整对象和数组可直接读取。

### 构建与连接诊断

- Addon 构建支持用 `.env.local` 覆盖本机部署路径，无需修改仓库中的 `.env`。
- WebSocket 压测工具新增 `probe`，可固定 JSON 包长，逐字节测试原生 `tellraw` 与 `scriptevent` 的完整命令长度。

## [2.9.0] - 2026-12-20

### 升级必读

- 请将 Host 和游戏内 Addon 一起升级到 2.9.0，并按 `requirements.txt` 更新依赖（`mcbe-ws-sdk==0.4.4`）。
- 本地 `.env` 的非空值现在优先于系统环境变量。若部署时由系统注入密钥，请移除或留空 `.env` 中的同名项。
- 已启用动态 JS 的管理员请注意：脚本故障可能触发额外的模型诊断请求。将 `agent.dynamic_js.fault_feedback.enabled` 设为 `false` 可关闭主动诊断，保留同轮故障提醒。

### 版本亮点

- 工作区脚本可保存到世界。世界重载后，即使 Host 离线，周期任务和事件监听也能自动恢复。
- 脚本在对话结束后报错，发布者也能收到故障位置、已停止的任务和排查建议。
- 工作区可直接导出 `.mcaddon` 安装包，也可保留源码继续开发。
- 审计页新增 Token 用量趋势和排名，可从高消耗会话定位到具体轮次和工具调用。
- Host 支持在原端口启用 WSS 加密连接，默认仍使用 WS。

### 工作区与导出

- 使用 `run_workspace(lifecycle="persistent", deployment_id="…")` 显式保存编译产物。省略生命周期不会保存部署。回执分别说明是否已保存、是否安排重载恢复。
- 工作区 `runtime` 导出同时生成可直接导入的 `.mcaddon`，保留解包后的行为包和资源包，并返回安装包路径。
- 工作区预检成功时直接说明已检查、尚未执行，保留需要处理的告警。相同产物和规则只在 Host 扫描一次，游戏端仍独立检查。
- 修复同名 JS 与 TS 并存时工作区运行和导出选错文件的问题。源码工程按入口收集依赖，其他工程的无关声明不再阻止构建。每次导出重新编译，保留但不再使用旧 `build/` 目录。
- 工作区源码工程支持带 `.ts` 扩展名的导入。导出完成后若临时快照清理失败，会保留产物路径并单独提示，不必重复导出。
- 工作区写锁按请求校验并覆盖导出全程。修复修改 JS 或 JSON 后仍导出旧脚本、源码缺依赖和同秒连续导出误删新包的问题。
- 修复工作区脚本停用成功后仍可能被较早发起的发布或启用操作重新启动的问题。

### 脚本订阅与故障处理

- 支持 `world.beforeEvents.*` 订阅，对允许取消的事件，可同步设置 `__ev.cancel = true` 阻止其发生。修改世界需通过 `system.run` 延后执行。
- 主动诊断只发给原对话的发布者，不调用工具、不修改世界、不写入对话历史。默认冷却时间为 30 秒。
- 个人订阅按实际触发者过滤，可直接按 key 取消。列表会标明截断，精简工具白名单下也能读取对应指南。
- 个人订阅现在能收到本人的拾取后和丢弃后事件。
- 修复调度 ID 首尾空白导致状态未知的问题。下一轮对话仍能看到调度总数和列表截断标记。
- 世界部署预留停用空间；旧停用或删除回执不会再让新版故障漏报。修复计时器清理异常后无法再次执行的问题。
- 旧存档空间不足导致停用失败时，明确提示原任务仍在运行。重复取消不存在的订阅时，进度标为失败，而非未发送。
- 修复脚本取消尚未返回、SDK 又超时时重复发送取消请求的问题。脚本业务失败或回执无法关联时，审计不再误报成功。
- 修复取消对话请求、脚本重载和并发查询时可能漏报故障的问题。部署与订阅列表中的私有错误详情不再随工具历史回放。
- 动态脚本请求被游戏端明确拒绝时，任务进度显示执行失败，而非未发送。

### 审计与用量统计

- 审计前端新增「用量统计」：按时间、玩家、模型查看 Token 趋势和排名，从高消耗会话跳转到轨迹。会话页精简重复指标，点「本会话用量」可逐轮查看并定位。
- 审计时间轴可单击定位步骤、展开折叠的父级并打开详情，拖动仍可筛选范围。轨迹按模型调用分组，工具行显示执行摘要，宽屏详情不再遮挡时间轴。
- 审计轨迹按模型响应分开展示工具调用前的说明和最终回答，实时查看与历史回放均生效。
- 系统提醒和同次请求的预算警告统一使用一个 `<system-reminder>` 块。历史审计也按单层标签展示，Raw JSON 保留原文。

### 连接、模型与上下文

- 通过 `server.tls` 启用 WSS 并配置 PEM 证书链及私钥，仍使用 MCBEWS/2。
- 四种模型协议统一用 `thinking` 调整思考强度。可在实例中覆盖 `agent.thinking`，用 `python cli.py info` 查看设置和来源。标准 DeepSeek 模型 ID 无需再填 `vendor`。
- 减少工具调用中不必要的提示词缓存失效：技能目录在同一轮内保持稳定，公开的脚本部署和订阅列表在历史回放时沿用首次展示格式。
- `agent.reminder_max_tokens` 默认值从 1500 提高到 2048，显式配置不变。

## [2.8.0] - 2026-12-15

### 升级必读

Host 和游戏内 Add-On 需一起更新到对应版本。

### 版本亮点

- 长程任务有了进度检查点，断线或重启后可在原对话说「继续」。
- 工作区支持多文件 TypeScript 编译和预检，检查通过才下发到世界。
- 动态 JS 和导出的工作区可按游戏刻调度，支持周期执行、延时和分批施工。

### MCBEWS/2 双向传输

- 升级到 `mcbe-ws-sdk==0.4.3`，上下行都在分片前转义尖括号，避免脚本、返回值和错误消息中的比较符被当作命令语法。
  开启元数据诊断后，可按同一连接的 `wire_request_id` 关联分片编号与原生命令状态码。
- **需要更新游戏内 Addon**。若 `tell` 拒绝发送回执，Addon 尝试用原请求 ID 回传命令错误，不重跑脚本。
  动态 JS 回执超过 4096 字节时优先保留错误码和消息，避免超长错误只剩通用失败提示。
- 新增可选的传输元数据诊断：`logging.enable_ws_diagnostics` 与 `logging.files.websocket_diagnostics`，只记录帧阶段、类型、请求 ID 和字节数，不记录正文。

### 🧭 长程任务与进度续做

- 新增 `todo` 工具：模型在对话内维护目标与步骤，宿主独立记录每次写操作的意图与回执，
  计划不再只存在于模型上下文里。
- 新增按世界、玩家与对话隔离的进度检查点（`<storage.conversations_dir>/progress.sqlite3`）。
  断线、`#stop` 或服务重启后，玩家在原对话说「继续」即可续做：Agent 先读回计划，再只读
  核实文件版本、场地和同一部署的最近成功刻，只补缺口；已确认生效的写入不重放，结果未知
  的写入先核实。查询进度与闲聊不会触发施工。
- 权限标记（管理员 / 非管理员）变化后，旧任务不再可读、可覆盖或借道写入；跨世界、跨对话、
  跨玩家都看不到彼此的任务。
- `todo` 的调用参数与返回在写入成功历史前被替换为占位内容，只保留 tool-call / tool-return
  配对，任务详情不会经历史泄露到其他作用域。
- 回合中途消息语义（`steer` / `queue`）随长轮工作生效：`steer` 把玩家补充注入当前 run 的
  下一次请求，不新建任务、不递增 generation。

### 🛠 工作区与执行证据

- 启用 `agent.workspace` 时启动即准备工作区：创建根目录与入口父目录（保留已有文件），
  按「`PATH` → `~/.cache/mcbe-ai-agent/esbuild/0.27.7/` → npm 安装固定版本」准备编译器，
  安装在工作区之外、不执行工作区内脚本。离线且无缓存不影响启动，`workspace_status` 返回
  `compiler_available: false` 与原因，`run_workspace` 与 `runtime` 导出返回 `ESBUILD_MISSING`。
- `run_workspace` 支持真实多文件 TypeScript 编译与预检：预检产出与运行使用同一份稳定源码，
  编译或准入失败不下发世界请求。
- 工具结果、审计与玩家回复统一区分「已保存 / 编译通过 / 已发出 / 已注册 / 已生效」，
  传输耗时按往返减去排队与执行估算，不再把注册回执当成效果验证。

### 🎮 Addon 调度

- 动态 JS 与工作区导出包支持游戏刻调度：`ctx.every`（周期）、`ctx.after`（一次延迟）、
  `ctx.batch`（分批施工）与 `ctx.stop` / `ctx.status`，分别映射 `system.runInterval` /
  `runTimeout` / `runJob`，不使用浏览器或 Node 定时器。
- 区分临时作业与正式部署：未传 `deployment_id` 的作业在本轮结束清理；传了 ID 的部署在请求
  结束后继续运行，同玩家同 ID 再次注册整体替换旧版，`disable_js_deployment` 停整个部署。
- `list_js_subscriptions` 的 `schedules` 中 `scheduled` 只表示已排程，
  `last_success_tick` / `completed` / `total` / `error` 才是运行证据。

### ⚙️ 配置（长程预算）

- 默认预算放宽：整轮 `3600` 秒、模型请求 `300` 次、工具调用 `1000` 次，新增
  `agent.idle_timeout`（默认 `300`，只有流式增量与工具事件刷新），`agent_retries` 默认
  从 `3` 提到 `5`。任一有限预算用到 80% 时向模型追加收尾提醒。
- 单次请求超时改为 `provider.timeout` 显式优先，否则取 `agent.request_timeout`（默认
  `300`）；`providers.<name>.timeout` 默认从 `60` 改为 `null`（继承），
  `config.example.json` 同步移除显式值。
- `context_output_reserve_tokens` 默认 `1024` → `16384`，实际取
  `min(该值, context_window // 4)`；`agent.reminder_max_tokens` 默认 `400` → `1500`。
- 压缩默认值随长程调整：`trigger_ratio` 未配置时取 `0.75`，`keep_ratio` 默认 `0.6`。
- 工作区导出 `compile_timeout_seconds` 默认 `30` → `60`。
- 升级保留显式值：`config.json` 里写死的 `run_timeout` / `request_limit` /
  `tool_calls_limit` 等继续生效，只有缺失字段才用新默认；`python cli.py info` 的
  「单轮预算」行打印实际生效值。


### 🧠 上下文压缩

- 上下文收敛改为**只有 LLM 摘要压缩一层**：删除确定性的整轮裁剪作为常规路径，
  `services/agent/context.py` 的 `trim_history` 只在压缩失败时作为内存内的紧急兜底。
- `agent.compaction` 新增 `trigger_tokens`（绝对 token）与 `trigger_ratio`（占模型窗口
  比例）两个互斥的触发阈值，以及 `keep_ratio`（压缩后保留的逐字尾部占阈值的比例，默认
  `0.6`，必须 `< 1`）。阈值始终与真实预算取 `min`，只允许提前压缩。
- 压缩策略收敛为 `SummarizingCompaction(keep_tokens=...)`：删除
  `SlidingWindowCompaction` 兜底与 `FallbackCompaction` 包装；策略没有可折叠内容时记为
  `skipped`，不提示也不审计为失败。
- 摘要失败 / 超时时本轮在内存内按硬预算（含提醒文本）做一次紧急裁剪，不写 JSONL；
  审计 `step.compaction_failed` 的 `fallback` 改为 `"emergency_trim"`。
- **破坏性配置变更**：删除 `agent.max_history_turns`；旧 `config.json` 残留该字段会在
  启动校验阶段失败（`extra="forbid"`），需要删除或改用 `trigger_ratio` / `keep_ratio`。

### ⚙️ 配置

- provider 的 `api_key` 引用到空值（`.env` 变量缺失或为空）时不再阻塞启动：该实例的
  `api_key` 置为 `None` 并记录到 `providers.missing_api_keys()`，`serve` 启动时打印
  `⚠️ 以下 provider 实例缺少 API Key`，`python cli.py info` 在实例行标注缺失变量，
  `test-provider <实例>` 直接提示需要填写的环境变量名。按示例配置初始化后，只需填好
  一个 provider 的 Key 即可启动。
- `auth` 等其他位置的 `${VAR}` 缺失或为空仍是启动错误，继续显示 JSON 路径与变量名。
- 配置加载失败的提示改为先展示真实错误，再给出 provider 形状与 `command_tree` 提示，
  不再把与错因无关的长文案放在前面。

### 🧩 动态 JS 执行

- 新增管理员动态 JS 工具 `execute_js`、`subscribe_js`、`unsubscribe_js`、`list_js_subscriptions` 与部署管理
  `put_js_deployment` / `list_js_deployments` / `disable_js_deployment` / `delete_js_deployment`；
  `agent.dynamic_js.enabled` 默认关闭，非管理员在 Host 侧直接拒绝，不产生 bridge 请求。
- 脚本准入由 guards 规则与命令 denylist 控制：脚本内 `ctx.cmd` 经 `host.command.request` 复用
  `agent.command_denylist`；执行记录写入 `data/dynamic_js_audit.jsonl`，不含完整代码。
  单段代码上限 16 KiB、执行超时 3 秒、订阅上限 32，均可配置。
- Addon 提供 `eval` 执行与事件订阅（`world.afterEvents.*` / `system.afterEvents.*`），订阅按 owner
  隔离并支持精确取消；区分本轮临时订阅与世界部署的生命周期，执行结果与错误回传 Host。
- 动态 JS 执行环境注入 `@minecraft/server-ui`；`list_js_subscriptions` 的 `schedules` 返回排程与
  实际运行证据，区分已排程、最近成功刻、完成进度与错误。

### 🗂 工作区文件与导出

- 新增管理员工作区文件工具（Harness `FileSystem`）与世界级写锁 `workspace_lock` /
  `workspace_unlock` / `workspace_status`；按持久世界 UUID 隔离（`<root_dir>/<world_id>/`，
  `root_dir` 默认 `data/workspaces`），同世界管理员共享，身份缺失时不挂载，写类工具未持锁时失败。
- 新增 `export_workspace`（`agent.workspace.export.enabled`，需同时开启工作区）：`runtime` 产出可
  直接放入 `behavior_packs` 与 `resource_packs` 的双包（互相声明依赖），`dev` 产出可继续开发的
  ts-starter 工程；支持 `name` / `description` 展示字段、`@minecraft/server-ui`、离线模板与编译缓存，
  全程持写锁、失败不留半成品。
- 导出配置新增 `agent.workspace.export`（产物根目录、模板目录、体积上限、保留份数、包名前缀等），
  导出与运行时共享编译缓存，审计记录路径、体积与编译哈希。

### 🧪 脚本预检与运行错误

- 新增真实 SAPI 预检：工作区编译与动态 JS 执行前按目标版本检查 TS / JS 的事件类型与生命周期规则，
  并在 Host 保存对应版本的源码映射，运行异常可定位回源码。
- 启用脚本工具后，`serve` 启动前自动准备并校验静态检查器（缺失或损坏时按锁文件安装，支持离线
  `prepare.py --offline`）；安装失败时普通聊天仍可用，未通过检查的脚本不会下发。
- Addon 统一管理脚本订阅与部署生命周期（owner 隔离、取消、上限、错误回传）；运行异常经 MCBEWS/2
  与 Host 送达 Agent 与审计，不再只留在游戏日志中。

### 🔌 MCP 与 Agent Skill

- 接入只读 MCP 查询能力：`services/agent/mcp.py` 用 pydantic-ai `MCPToolset` 逐 server 构造
  （HTTP streamable 或 stdio），启动探测失败只跳过该 server 并记 warning；运行期连接失败降级为本轮
  无 MCP 工具，聊天不受影响。MCP 工具统一加 `mcp_` 前缀，`agent.mcp.enabled=false` 时不构造 client。
- 发布 `skills/dynamic-js/SKILL.md`，由 harness `Skills` 在启动期解析，模型通过 `read_skill` 工具
  按需读取正文（替代框架保留名 `load_capability`）；Skill 解析失败在 `serve` 监听前退出。

### 🔭 审计与可观测性

- 审计工具成败统一以结果 `ok` 判定，失败工具行可见；HTTP 子调用按父行归位，无归属握手合成汇总行；
  SSE 实时状态与历史回放保持一致。
- steer 玩家消息按注入时间独立展示并还原历史记录；系统提醒画成独立 `remind` 行；思考行显示实时
  递增耗时；会话面板增加总计与单轮工具 / token 统计。

### 🔐 安全

- 首次启动生成随机 JWT 密钥，配置仍使用不安全默认值时给出提示。

### 构建与文档

- CI 和发布构建从 `requirements.txt` 读取 SDK 标签，wheel 检查复用同一版本。Addon 构建按 `_version.py` 校验包版本与清单。
- 合并仓库协作说明到 [AGENTS.md](AGENTS.md)，在 [NOTICE](NOTICE) 补充 Pydantic AI 与 Harness 的 MIT 许可。
- 中英文 README 改用双人乒乓球演示跨轮调度，配套说明如何检查运行状态和中途停赛。
- 中英文 README 的演示视频改用 GitHub 附件，移除仓库内的视频与封面文件。

## [2.7.0] - 2026-12-10

### 🔐 登录与认证

- 已登录（本连接已认证，或缓存 token 仍有效）时再次发送 `#登录`，改为提示
  「你已登录，无需重复登录」，不再重复校验密码或签发新 token。
- 玩家在线期间，连接钩子的后台任务会按 `jwt_expiration` 自适应周期检查持久化 token，
  剩余寿命不足一半（至少 30 秒）时自动换发，避免长时间在线后断线重连被要求重新登录。

### 💬 回合中途消息

- 新增 `agent.mid_turn`（默认 `{"mode": "steer", "notify_in_game": true}`）：玩家在
  Agent 执行途中再发一条消息时，`steer` 把它注入当前 run 的下一次 model request
  （通常是下一次工具调用之后；最后一条回复流式期间到达会再发起一次请求），`queue`
  保留原行为，作为独立的一轮排在当前轮之后。
- steer 不创建新 task、不改变 `response_id`、不递增 generation；消息随本轮
  `new_messages()` 写入 JSONL `turn`，不额外落盘。容量复用
  `agent.max_pending_per_player`，超限返回 `BUSY`，受理时返回
  `accepted=True, reason="STEERED"`。`#stop` / 断线丢弃未送达消息；正常完成或失败后
  残留消息在 `TextDelivery.reset()` 后重排为下一轮。
- 审计新增 `step.steered`；`python cli.py info` 打印 `mid_turn` 模式；系统提示词说明
  执行途中的用户消息是修正 / 补充。

### 📢 AI 消息广播

- 新增服务器级 AI 消息广播：`#广播 全服 on|off` 让所有已认证玩家的问答以 `@a` 广播，
  `#广播 玩家 <名字> on|off` 只广播名单内玩家；`#广播 状态` / `列表` / `重置` 查看与管理。
  默认两者都关闭，玩家与 AI 的对话仍只有请求者可见。
- 广播只在成功轮次（JSONL 已提交）后发送，内容为提问与回答两条 tellraw，并标注提问者；
  失败、超时、取消、思考与工具状态不广播。发送 best-effort，失败只记日志，不影响请求者的
  回答、历史与终态。
- 新增 `auth.admins`（管理员名单，`dev_mode` 除外）与 `storage.broadcast_file`
  （默认 `data/broadcast.json`，临时文件 + `os.replace` 原子写入）；启动时加载一次，
  文件损坏回落默认关闭。
- 新增 `#广播` / `#broadcast` 命令节点（`type="broadcast"`，带 `#` 前缀避免吞掉聊天）；
  `python cli.py info` 打印管理员名单、广播状态文件与当前状态。

### 🧠 Agent 上下文

- 新增摘要式上下文自动压缩（`agent.compaction`，默认开启）：载入历史超出 prompt 预算时，
  用 `pydantic-ai-harness` 的 `compact_now` 把最旧的整轮折叠成一条摘要、保留最近
  `max_history_turns` 轮原文，替代原来「直接丢弃旧轮次」的确定性裁剪。未超预算时零额外
  LLM 调用，行为与旧版一致。摘要失败 / 超时 / 返回空时降级为确定性裁剪，本轮照常运行，
  不会变成 `LLM_ERROR` / `TIMEOUT`；`#stop` 或断线取消会中断压缩，不写摘要行、不改历史。
- 摘要以 `{"kind":"summary",...}` 行追加到同一 JSONL，**不改写、不删除**已有 `turn` 行；
  `load()` 以绝对边界 `covered_messages` 重建历史（摘要前缀 + 未被覆盖的尾部原文），
  追加轮次后不会静默丢尾。`AI 对话 list` 轮次计数不变。`resume <数字>` 与重启复用已落盘
  摘要做增量摘要。
- 新增依赖 `pydantic-ai-harness==0.77.0`（与 `pydantic-ai==2.77.0` 严格同版本配对）。
- `agent.max_history_turns` 语义改为「压缩时保留原文的尾部轮数」，不再作为未超预算时的硬截断。
- `agent.compaction.notify_in_game=true` 时，压缩开始与失败降级各发一条灰色 tellraw
  （不进入答案流）。审计新增 `step.compaction_started` / `step.compaction_finished` /
  `step.compaction_failed` 事件与轨迹 `compact` 步骤。
- `python cli.py info` 增加压缩开关与生效 provider 输出。

### 📦 依赖

- 升级 `mcbe-ws-sdk` 到 `0.4.1`。SDK 修掉了观察事件 lane 的溢出：没有订阅者的事件不再
  提交，`event_queue_maxsize` 默认从 256 提到 1024。宿主的命令配对不受影响（tracked
  response 在事件发出前就已 resolve）。本次是纯 Python 修复，SDK Addon 与 pack 版本
  `1.1.2` 未变，已安装的部署不需要重新导入包。

### 🎮 游戏内命令

- 新增 `#stop` / `#停止`：取消本玩家正在运行或排队的请求。走 `AgentApplication.request_stop`，
  不递增 generation、不清 active 会话、不等待任务结束，被取消的轮次仍向自己的 sink 发终态；
  审计记为 `error_code=CANCELLED`。别名带 `#` 前缀，避免裸 `stop` 吞掉正常聊天。
  已有 `config.json` 不会自动合并默认命令树：升级后需要在 `minecraft.command_tree`
  手动补 `stop` 节点，或重新运行 `python cli.py init`，然后重启 `serve`。

### 🤖 Agent 工具

- 新增 `run_command`（`executor="server"` 走原生命令通道，`"addon"` 走
  `run_world_command`）、`get_look_block`、`get_inventory_snapshot`、`find_entities`。
- 新增 Wiki 工具 `wiki_search` / `wiki_get_page`，页面内容按 `offset` 分页读取。
- 命令策略移到宿主：`agent.command_denylist` 由 `command_policy.py` 检查，SDK 与 Addon
  不再内置命令过滤。
- 升级 `mcbe-ws-sdk` 到 `0.4.0`（破坏性变更：`run_world_command` 移除 allowlist/denylist）。
- 工具定义集中到 `services/agent/tools/` 包，新增 `ToolManager` / `TOOL_REGISTRY` 作为工具
  注册与启用/禁用的唯一入口；`build_agent` 从管理器取得工具列表，不再维护硬编码列表。
  不保留指向旧顶层工具模块的转发层。
- 新增配置期工具开关 `agent.enabled_tools` / `agent.disabled_tools`：默认全部启用，
  `enabled_tools` 存在时以它为准，未知工具名在启动阶段失败并指出字段与工具名；被禁用的
  工具会向系统提示词追加一行"本次未启用"说明，该字符串仍同时用于 Agent 构造与上下文预算。
- `python cli.py info` 增加启用 / 未启用工具输出。

### 🔭 可观测性

- 接入 Pydantic Logfire：Agent 运行、工具调用与 LLM 请求自动形成 trace，并关联
  `response_id` / `conversation_id` / 玩家名。
- 新增 `config/observability.py` 与 `config.json` 的 `logfire` 配置段；`LOGFIRE_TOKEN`
  从 `.env` 读取，没有 token 时服务正常启动且不上传遥测。
- 默认不采集对话内容、工具参数与 HTTP 正文；`websocket.raw` / `llm.raw` 原始日志
  被过滤，不会进入 Logfire。

### 🛠 审计平台

- 新增 `tools/audit/trajectory.py`：纯函数把「一条请求 + 它的 span + 它的消息」拼成有序轨迹
  步骤（`user` / `model` / `think` / `tool` / `sub` / `answer` / `error`），步骤 id 为
  `${request_id}:${kind}:${key}`；超长字段按值截断为 `{__truncated__, ...}`，不丢步骤。
- 新增步骤级审计事件（`step.tool_started` / `step.tool_finished` / `step.text` / `step.error`，
  由 `config/observability.py` 的 `record_step_event` 写入），工具调用与正文增量在 span 结束前
  即可出现在前端；SSE 轮询间隔从 350ms 降到 150ms。
- 新增 `GET /api/requests/{id}/trajectory`；`/api/sessions` 增加 `q` 筛选与 `running_count`；
  会话详情与轨迹响应带 `server_time`，运行中步骤的右端不再用浏览器时钟推算。
- 审计前端重做为轨迹界面：三区布局（会话列表 / 账本 / 详情抽屉），时间概览条支持
  等宽、按时长、真实三种投影，详情为可拖拽宽度的抽屉，支持键盘 ↑↓ 选择、Esc 关闭与
  deep link 恢复；颜色 token、动效曲线与 `prefers-reduced-motion` 统一收敛到 `tokens.css`。
- Store 修正：非终态轮次不再用权威快照覆盖本地运行中步骤，SSE 增量按步骤 id 与
  `call_id` 合并，轮次状态以 `ok` / `error` / `incomplete` 为终态。

### 🧪 CI

- 新增 `.github/workflows/ci-python.yml`：Python 3.11 下安装依赖、`ruff check
  config services tools tests cli.py` 与 `pytest -q`。
- 新增 `.github/workflows/ci-audit-web.yml`：pnpm 冻结安装、`pnpm typecheck`、`pnpm build`，
  并校验提交的 `tools/audit/static/index.html` 与源码构建结果一致、产物不含外链
  `<script src>` / `<link rel="stylesheet">`。

### 🧭 规划

- 以下三项已拆成 Trellis 任务（`.trellis/tasks/12-06-system-remind-channel`、
  `12-06-agent-error-feedback`、`12-06-baseline-feature-diff`），本轮只完成规划与归档，
  **尚未实现**：统一的 `<system_remind>` 上下文注入通道；让 Agent 看见错误反馈；
  与重构前基线比对功能差异。

### 📚 文档

- 开发文档迁到 `docs/dev/`（开发指南、工具迁移、评审记录、冒烟提示词）；
  `docs/` 保留面向使用者的部署与使用指南。
- README / `CLAUDE.md` / 开发指南改为描述当前工具集与 `services/agent/tools/` 包，新增工具
  的指引指向包内模块与 `TOOL_REGISTRY`；修正指向已移动文件的路径。
- 新增 [`.trellis/archive/migrations/migration-from-pre-refactor.md`](.trellis/archive/migrations/migration-from-pre-refactor.md)：
  对照重构前基线（`c8a4300`）逐项记录命令 / 会话 / 工具 / 认证 / 审计 / 配置六维的
  保留 / 行为变化 / 删除与升级须知。

### ⚖️ 许可证

- 项目许可证由 MIT 切换为 `AGPL-3.0-or-later`（GNU Affero 通用公共许可证 v3.0 或更新
  版本）：`LICENSE` 替换为官方全文，README 新增许可证章节并说明第 13 条的网络使用义务，
  addon 与审计前端的 `package.json` 增加 `license` 字段。
- 2.7.0 之前的版本仍按其发布时的 MIT 许可证授权，已分发的副本和对应历史提交不受影响；
  `mcbe-ws-sdk` 为独立仓库，继续按 MIT 授权。

## [2.6.0] - 2026-12-02

### 🔌 MCBEWS/2 单一协议

- Host 与产品 Addon 切换到 `mcbe-ws-sdk==0.3.1` 的 MCBEWS/2（`mcbews:negotiate_v2` /
  `mcbews:packet_v2` / `stream/1`），移除 MCBEWS/1 双栈、V1 fallback 与旧 Addon 兼容。
- 新增 `HostGatewayServer` / `HostConnectionHook` / `HostBusiness` / `TextDelivery`，业务通过
  `server.v2` 与 SDK delivery 完成；出站分片继续使用 SDK `McbeOutboundDelivery`。

### 🤖 最小 Agent 重构

- Agent 重写为 Pydantic AI 2.77：`run_stream_events`、每玩家串行队列、取消与超时、
  整轮上下文裁剪、一个只读工具 `get_player_snapshot`。
- Provider 改为 `config.json` 中的命名实例，显式四协议：
  `openai-chat-completions` / `openai-responses` / `anthropic-messages` /
  `google-generate-content`；第三方通过 `base_url` 接入。
- 删除 Runtime Harness、工具审批、写世界工具、模板/变量、MCP、Wiki、Trace、AI 广播、
  `运行命令` 与原生 Ollama，以及相关配置和文档。
- 删除旧对话历史读取/迁移逻辑；升级用户需重写 `config.json`，旧 `data/` 历史不再读取。

### 🧩 Addon

- 产品 Addon 直接引用同 tag SDK TS 源（`registerCapability` / `getV2Endpoint` /
  `registerV2Stream` / `startAddon`），删除 V1 bridge、方块能力与协议资产。
- 仅保留宿主业务方法与 `get_player_snapshot`；写世界/背包能力显式拒绝。

## [2.5.0] - 2026-08-04

### 🎯 版本体系统一

- **全仓库单一版本号**：`_version.py` 为唯一真源（single source of truth），addon 与 Python 服务端同步演进
- **Addon 首次以 2.x 打版**：`package.json` 从 `0.2.0` 跳至 `2.5.0`，两个 manifest 的 `header.version` / `modules[*].version` 及 resource pack 依赖版本同步为 `[2, 5, 0]`（不再沿用旧的 `[1, 0, 0]`）
- 新增 `scripts/sync-version.sh` 一键同步脚本：支持全量同步、`--addon-only <ver>`（addon 单独热修）、`--check`（一致性校验），写入保持文件原格式
- Release workflow 更新：版本自动读取 `_version.py`（手动输入保留为覆盖）、release 名称统一为 `MCBE AI Agent v{version}`、changelog 统计全仓库提交、release 资产附带 Python 服务端源码 zip

### 📝 文档与配置

- README 全面重构（v2.5.0 标题、补全 16 个游戏内命令、修正模型名与协议名、修正配置默认值、精简结构）
- 更新日志从 README 迁移至本文件
- `config.example.json` 补入 `AGENT 连续模式` 命令，避免 `cli.py init` 后丢失
- `system_prompt` 代码默认值与 `config.example.json` 措辞统一
- addon README 替换为实际项目说明（不再使用 Microsoft 示例模板）

## [2.4.0] - 2026-06-19

- ✨ **AI 聊天广播控制**: 新增 `AGENT 广播` 命令，支持全服广播或指定玩家广播 AI 回复
- 🔧 **会话隔离增强**: 引入对话失效 epoch 机制，避免对话切换期间的竞态条件
- ⚡ **流控与发送加固**: 统一流控中间件支持 sentence mode 语义分句，WebSocket 命令投递和响应发送更加健壮
- 🛡️ **MCP 工具热重载**: 支持运行时通过命令重载 MCP 工具集，自动跳过不健康的服务器

## [2.3.1] - 2026-05-02

- 修复多人共享同一 `/wsserver` 连接时的玩家识别、上下文历史和 UI 响应串扰问题
- 将对话历史、会话锁、上下文开关、模型、模板和变量升级为 `(connection_id, player_name)` 维度隔离
- Agent Worker 改为同玩家串行、跨玩家并行处理请求
- UI 聊天路径和聊天框命令统一使用当前消息的真实 `sender`

## [2.3.0] - 2026-02-16

- ✨ **开发模式**: 新增开发模式功能，支持跳过身份验证用于本地开发调试
- 🔧 支持通过 `--dev` 命令行参数或 `config.json` 的 `dev_mode` 启用
- ⚠️ 开发模式下会显示明确的安全警告

## [2.2.1] - 2026-02-15

- 🔧 **日志控制优化**: 新增 WebSocket 和 LLM 原始日志开关配置，支持按需启用
- ⚙️ **环境变量支持**: 添加 `ENABLE_WS_RAW_LOG` 和 `ENABLE_LLM_RAW_LOG` 环境变量

## [2.2.0] - 2026-02-13

- ✨ **WebSocket run_command 响应回传**: Agent 执行命令后自动回传 commandResponse，提升工具调用体验
- 🔧 **断线时队列处理优化**: 断线时自动完成队列中的 run_command futures，避免请求卡死
- ⚡ **流式响应处理优化**: 优化增量事件内容缓存和处理逻辑，提升流式输出稳定性
- 🔄 **响应处理逻辑重构**: 重构流式与非流式响应处理流程，移除手动工具链回退逻辑
- 📝 **配置外部化**: Minecraft 命令配置和消息模板迁移至配置文件，便于定制
- 🔧 **CLI 入口统一**: 重构应用入口至 cli.py，统一命令行工具
- 🧪 **测试完善**: 完善基于 agent.iter() 的流式输出模式测试

## [2.1.0] - 2026-02-08

- ✨ 新增 MCWiki 搜索工具，支持查询 Minecraft Wiki
- 🔧 Agent 工具定义重构，独立 `tools.py` 模块
- ⚡ 启动时预热 LLM 模型，提高首次响应速度
- 📝 流式输出优化，按完整句子发送
- 📡 支持通过 ScriptEvent 方式发送聊天消息
- 🔊 优化日志输出与响应记录

## [2.0.0] - 2026-02-06

- 🎉 初始版本发布
- 🚀 现代化异步架构重构
- 🤖 PydanticAI Agent 框架集成
- 🔌 多 LLM 提供商支持
- 🎮 完整的游戏内命令系统
