# MCBEWS/2 冒烟测试脚本

`tools/smoke/run_smoke.py` 把已人工验证过的 MCBE 实机操作固化为可重复执行的分阶段脚本。
机器可判定的项自动断言；纯视觉项输出 `MANUAL` 并附截图路径，由截图子代理或人工判读。

## 前置条件

- Linux 宿主机，已安装 `adb`、`emulator`、Node.js 20+/pnpm，Python 3.11+（使用仓库 `.venv` 更佳）。
- 一个已安装 Minecraft Bedrock、已登录/可离线进入世界的 Android 模拟器（推荐 API 36 AVD）。
- 仓库已完成一次初始化：`python cli.py init`，且 `.env` 中有 `WEBSOCKET_PASSWORD` 与至少一个可用 provider 的 key。
- 测试世界已启用 `MCBE AI Agent` 行为包与资源包（脚本不自动创建世界；可用 `--deploy-mode development` 部署开发包）。
- 在隔离测试环境启用 `logging.enable_ws_raw_log = true`，否则无法自动核验命令和聊天回执。
  日志可能含玩家消息，只用于本地核查，不上传。每次测试只让一名玩家在该连接发言。
- 使用默认欢迎语、颜色和前缀；配置名为 `main` 的可用模型实例。升级时按[迁移说明](../../docs/commands.md)
  删除旧入口配置并更换自动化命令，旧的会话前缀会变成聊天正文，可能触发计费。
- 测试 `flow.text_failed` 还需一个名为 `broken` 的不可达实例（例如 `base_url` 指向
  `http://127.0.0.1:9`）。脚本切到它后发送一次聊天，再用 `#model use main` 恢复。
- 真认证测试使用无缓存令牌的隔离玩家和临时口令。测试世界的聊天记录可能显示口令，禁止旁观或录屏。

## 用法

```bash
python tools/smoke/run_smoke.py --help
python tools/smoke/run_smoke.py --dry-run

# 全流程（构建 + 启动 Host + 连接 + 命令 + 流控 + 异常）
python tools/smoke/run_smoke.py --serial emulator-5554 --avd Pixel_7_API_36

# 跳过构建，复用当前设备上的 Addon
python tools/smoke/run_smoke.py --skip-build --phase env,serve,connect,commands

# 只做环境自检
python tools/smoke/run_smoke.py --phase env

# 调试时保留 Host 进程
python tools/smoke/run_smoke.py --keep-server --phase serve,connect
```

### 参数

| 参数 | 环境变量 | 说明 |
|------|----------|------|
| `--serial` | `SMOKE_SERIAL` / `ANDROID_SERIAL` | adb serial；默认第一个在线模拟器 |
| `--avd` | `SMOKE_AVD` | 期望的 AVD 名称，默认 `Pixel_7_API_36` |
| `--evidence-dir` | `SMOKE_EVIDENCE_DIR` | 证据目录，默认 `smoke-evidence/<YYYYMMDD-HHMM>` |
| `--phase` | `SMOKE_PHASE` | 逗号分隔阶段，默认全部 |
| `--port` | `SMOKE_PORT` | Host 端口，默认 8080 |
| `--timeout` | `SMOKE_TIMEOUT` | 单次 LLM 回复最长等待，默认 120 秒 |
| `--skip-build` | `SMOKE_SKIP_BUILD=1` | 跳过 Addon 构建/部署 |
| `--keep-server` | `SMOKE_KEEP_SERVER=1` | 结束后保留 Host 进程 |
| `--dry-run` | — | 只打印计划 |
| `--no-dev-mode` | — | 以真实认证模式启动 Host（默认 `--dev`；仅此模式验证 `#login`，重连后的 token 自动恢复需实机人工确认） |
| `--deploy-mode` | `SMOKE_DEPLOY_MODE` | `intent`（默认，VIEW 导入 mcaddon）/ `development`（写 development packs，需 adb root）/ `both` |
| `--chat-open` | `SMOKE_CHAT_OPEN` | 打开聊天框方式：`key:50` / `key:76` / `tap:x,y`；默认普通聊天 `key:50`、斜杠命令 `key:76` |

### 阶段

| 阶段 | 内容 | 机器断言 |
|------|------|----------|
| `env` | adb/AVD/Android/MCBE/ADBKeyboard/.env/reverse/raw log 自检 | 是 |
| `build` | `pnpm install` + `build:production` + `mcaddon:production`，推送并按模式部署 | 是；导入确认/包激活为 MANUAL |
| `serve` | 启动 `cli.py serve`，轮询端口与 `server_listening` | 是 |
| `connect` | `/wsserver` → READY_V2 → 按模式核对错误/正确密码 → `AI 你好` 首条聊天 → 流式增量 | 登录自动断言；聊天内容和流式事件 MANUAL |
| `commands` | 聊天触发、会话、模型、帮助、空闲停止 | 命令逐条核验专属 tellraw 回执；聊天终态 MANUAL |
| `flow` | CJK+emoji、text.done/usage、400 字节分片、text.failed | 出站字节自动断言；渲染与 DDUI 终态 MANUAL |
| `abnormal` | 断线、重连、快照往返、无 Addon、服务端重启 | 部分；破坏性 UI 步骤 MANUAL/SKIP |
| `report` | 写 `results.json` 与 `report-auto.md` | 是 |

### 命令与触发矩阵

`connect` 与 `commands` 阶段覆盖：

- 默认 `--dev` 自动认证，不发口令。`--no-dev-mode` 先用带 `@ai` 的假口令核对拒绝回执，再用
  `#login <password>` 验证成功。若已自动恢复登录，改用没有缓存令牌的玩家重新验收密码。
- 聊天：`AI 你好`、`@ai 你好`。等待本连接出现回答颜色的 tellraw，连续 2.5 秒无新增后继续。
  这不能证明完整回答已送达。SDK 的原始日志不提供可直接判定的 DDUI 流事件；请在实机核对
  `text.delta`、唯一的 `text.done` 及 usage、失败时的 `text.failed`。
- 会话：`#session new` 和 `#new` 必须产生不同编号；用 `#session resume <id>` 和
  `#resume <id>` 分别恢复，并用 `#session list` 和 `#list` 核对当前标记。
- 模型：`#model use main`、`#use main`，再分别用 `#model list`、`#models` 核对当前项。
- 其他：`#help`、`#help session`、空闲时的 `#stop`。命令只匹配本连接的
  `command_reply` / `command_reply_chunked` 定向回执，核对颜色、前缀和正文。即使模型给出
  完全相同的回答，来源仍为 `agent`，不能算命令成功。
- `abnormal` 拉起游戏后，请在 `--timeout` 内进入世界并重新执行 `/wsserver`。脚本只在看到
  新连接的 `admission_ready` 后检查快照；否则将重连和快照标为 MANUAL。
- 双玩家隔离、重连首条消息恢复登录、运行中停止、DDUI 切换与授权广播仍需人工验证。
  测试 `#broadcast global` 前记下原开关和名单，结束后恢复。

## 输出与退出码

- 控制台逐项打印 `[PASS] / [FAIL] / [MANUAL] / [SKIP]`。
- 证据目录：
  - `server.log`：Host 进程 stdout（JSON 行）
  - `<phase>/<check>.png`：截图
  - `results.json`：每项 `id/status/detail/evidence/error`
  - `report-auto.md`：自动摘要表
- 退出码：`0` 无 FAIL（仍有 MANUAL 待判读）；`1` 存在 FAIL；`2` 环境阻塞。

## 已知边界

- 脚本不自动创建/删除世界，不重置账号；需要切换世界、禁用 Addon 等破坏性 UI 操作时标记 `MANUAL`。
- 双玩家场景需要第二台已安装 MCBE 的客户端；脚本不自动准备第二个账号。
- 会话数字 ID 从 `1` 开始且旧会话保留；脚本只断言当前连接的 `new/list/resume` 流程，
  不删除或重排已有会话。
- 主脚本不读取 PNG；截图统一交给截图子代理判读。
- 密码从 `.env` 读取后只用于发送登录命令，不打印；发出真实口令后本次运行不再截图。

---

## 真机 development-pack 冒烟（`device_smoke.py`）

`device_smoke.py` 面向 **真机 + 内部存储 development 包**，把“改完 Addon 直接重跑 →
重新部署 → 进世界 → 发文本 → 测首字延迟”固化成一条命令。它和 `run_smoke.py` 的分工：

- `run_smoke.py`：模拟器上的完整命令 / 流控 / 异常矩阵。
- `device_smoke.py`：真机热部署、世界实验开关、自动进入世界、单轮聊天延迟。

### 前置条件

- `adb` 可连（无线 5555 或 USB），设备有 **Magisk/root `su`**。
- Minecraft 已登录 Xbox。Android 版进入世界必须登录；未登录时世界列表可浏览但点卡片
  不会进入，脚本会以 `BLOCKED`（退出码 2）结束。
- 世界已存在；默认取唯一世界，或用 `--world-name` 按 `levelname.txt` 选择。
- 仓库已 `python cli.py init`，`.env` 中有可用 provider key。
- `config.json` 建议开启 `logging.enable_ws_raw_log = true`，脚本据此计算首字延迟。

### 用法

```bash
# 完整循环：构建 -> 部署 development 包 -> 开实验/作弊 -> 启动游戏 -> 进世界 -> 聊天
python tools/smoke/device_smoke.py --adb-connect 192.168.41.119:5555 --enter-world

# 人已经在世界里：只连 Host 并发文本（不 force-stop、不点击、默认不部署）
python tools/smoke/device_smoke.py --serial 192.168.41.119:5555 --in-world

# 只重新构建/部署，不启动 Host 和游戏
python tools/smoke/device_smoke.py --serial 192.168.41.119:5555 --deploy-only

# 复用用户已经开着的 8080 Host
python tools/smoke/device_smoke.py --serial 192.168.41.119:5555 --in-world \
    --no-start-host --port 8080
```

默认 Host 端口是 **8081**，避免和常见的 8080 冲突；`--port` / `--no-start-host` 可覆盖。

### 参数

| 参数 | 说明 |
|------|------|
| `--serial` | adb serial；无线调试时通常是 `IP:5555` |
| `--adb-connect IP:5555` | 先执行 `adb connect`，未给 `--serial` 时直接使用该地址 |
| `--host-ip` | 设备访问宿主机的 IP；默认先试 `adb reverse`，失败再用 LAN IP |
| `--port` | Host 端口，默认 `8081` |
| `--no-start-host` | 复用已有 Host；真实认证模式下需要先在聊天框发送 `#login <password>` |
| `--keep-host` | 结束后保留脚本启动的 Host |
| `--world-name` / `--world-dir` | 多世界时按 `levelname.txt` 或绝对路径选择 |
| `--in-world` | 跳过启动/导航与部署（避免写运行中的世界）；更新包先跑 `--deploy-only` |
| `--deploy-only` | 只构建/部署/开实验，不启动 Host 和游戏 |
| `--skip-build` / `--skip-deploy` | 复用现有构建产物 / 跳过包部署 |
| `--message` | 自定义聊天内容，可重复；会写入报告，禁止传登录命令。默认 `AI 你好`、`@ai 你好` |
| `--play-button` / `--world-card` | 主菜单「游戏」与世界卡片坐标，默认 `959,464` / `860,563` |
| `--launch-wait` / `--screen-wait` / `--world-wait` | 主菜单 / 世界列表 / 世界加载等待秒数 |
| `--enter-timeout` / `--reply-timeout` | `/wsserver` 连接与单条回复的超时 |
| `--dry-run` | 只打印计划 |

### 它做了什么

1. `pnpm mcaddon:production` 构建 BP/RP（`--deploy-only` 或默认的 `--enter-world`）。
2. 把两个 mcpack 解包，经 `adb push` + `su` 写入
   `/data/user/0/com.mojang.minecraftpe/games/com.mojang/development_{behavior,resource}_packs/`，
   修正 owner / SELinux context。
3. 幂等修改世界 `level.dat`：`experiments.gametest=1`（1.21.120+ 的 Beta APIs 键）、
   两个实验标记置 1、`commandsEnabled=1`（`/wsserver` 需要作弊）。
4. 把自己的 pack UUID 合并进世界的 `world_*_packs.json`，原文件备份到证据目录。
5. 启动 Host、点「游戏」→ 世界卡片、发 `/wsserver <host>:<port>`；用设备
   `/proc/net/tcp` 的 ESTABLISHED 连接判断已连上，不靠截图。
6. 发送 `AI 你好` / `@ai 你好`，从 `logs/websocket.log` 的 tellraw 时间戳计算首字与总耗时。
   首字从「回车键按下」起算。请使用配套 Host，同一连接只让测试玩家发言。脚本按
   `connection_id` 过滤，只计入 `agent` 回答正文及其分片，排除工具提示、思考、广播和欢迎语。
   收到 `agent_error` 或要求登录的命令回执时判 FAIL，即使此前已收到部分正文。

### 热重启

改完 `MCBE-AI-Agent-addon/scripts` 或 `mcbe-ws-sdk/addon/scripts` 后跑默认的
`--enter-world` 即可：重新部署 development 包 + 重启世界/游戏，不需要重新安装
`.mcaddon`。也可以先 `--deploy-only`，手动重进世界，再用 `--in-world` 只做连接和聊天。

### 首字延迟与截图

发送文本到第一条 tellraw 之间**不截图、不做 OCR**；脚本只用 Host 日志和设备 TCP 表。
视觉确认（世界是否加载、弹窗）交给截图子代理或人工，避免干扰首字延迟测量。

### 已知阻塞

- 未登录 Xbox / 许可证校验失败（logcat `MinecraftLicenseCheckerCallback: denied reason:
  RETRY`）时，世界卡片点击不会进入世界；脚本会阻塞退出，并提示先完成登录。
- `/wsserver` 需要作弊；脚本会修改测试世界的 `commandsEnabled`，会禁用该世界成就。
- `--deploy-only` 不会关游戏；执行前先退出世界，或直接用默认的 `--enter-world`（会先
  force-stop 再部署）。`--in-world` 默认跳过部署，避免写正在运行的世界。
- 设备上的 `adb reverse` 在 USB+TCP 双传输时可能报 “more than one device/emulator”；
  脚本会自动退回宿主机 LAN IP 连接。

### 退出码

`0` 全部 PASS；`1` 有 FAIL；`2` 环境阻塞（无 su / 无世界 / 未登录 / 端口占用）。
