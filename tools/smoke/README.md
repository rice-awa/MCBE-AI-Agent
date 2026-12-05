# MCBEWS/2 冒烟测试脚本

`tools/smoke/run_smoke.py` 把已人工验证过的 MCBE 实机操作固化为可重复执行的分阶段脚本。
机器可判定的项自动断言；纯视觉项输出 `MANUAL` 并附截图路径，由截图子代理或人工判读。

## 前置条件

- Linux 宿主机，已安装 `adb`、`emulator`、Node.js 20+/pnpm，Python 3.11+（使用仓库 `.venv` 更佳）。
- 一个已安装 Minecraft Bedrock、已登录/可离线进入世界的 Android 模拟器（推荐 API 36 AVD）。
- 仓库已完成一次初始化：`python cli.py init`，且 `.env` 中有 `WEBSOCKET_PASSWORD` 与至少一个可用 provider 的 key。
- 测试世界已启用 `MCBE AI Agent` 行为包与资源包（脚本不自动创建世界；可用 `--deploy-mode development` 部署开发包）。
- `config.json` 建议设置 `logging.enable_ws_raw_log = true`：脚本依赖 websocket 原始日志断言
  `command_line_bytes`、`text.done`、`text.failed`。未开启时相关检查会 `SKIP`，不会伪造 PASS。
- `minecraft.command_tree` 使用默认节点（根别名 `AI` / `Assistant`，聊天动作 `聊天` / `chat` /
  `聊`，会话动作 `对话` / `会话` / `conversation` / `conv`，子命令 `new` / `clear` / `resume` /
  `list` 及中文别名）；`minecraft.chat_mentions` 默认包含 `@ai` / `＠ai`。自定义别名时需同步
  调整脚本中的断言字符串。
- 用于 `flow.text_failed` 时，建议配置一个不可达 provider 实例（如 `broken`，`base_url` 指向
  `http://127.0.0.1:9`），脚本会切到它触发真实失败路径，再切回 `main`。
- 旧的 `AGENT *` 命令、保存/恢复/删除、连续模式和上下文开关已删除，脚本不再测试这些入口；
  它们也不会返回「已移除」提示，因为编译器根本不注册这些前缀。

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
| `--no-dev-mode` | — | 以真实认证模式启动 Host（默认 `--dev`；脚本会验证 `#登录`，重连后的 token 自动恢复需实机人工确认） |
| `--deploy-mode` | `SMOKE_DEPLOY_MODE` | `intent`（默认，VIEW 导入 mcaddon）/ `development`（写 development packs，需 adb root）/ `both` |
| `--chat-open` | `SMOKE_CHAT_OPEN` | 打开聊天框方式：`key:50` / `key:76` / `tap:x,y`；默认普通聊天 `key:50`、斜杠命令 `key:76` |

### 阶段

| 阶段 | 内容 | 机器断言 |
|------|------|----------|
| `env` | adb/AVD/Android/MCBE/ADBKeyboard/.env/reverse/raw log 自检 | 是 |
| `build` | `pnpm install` + `build:production` + `mcaddon:production`，推送并按模式部署 | 是；导入确认/包激活为 MANUAL |
| `serve` | 启动 `cli.py serve`，轮询端口与 `server_listening` | 是 |
| `connect` | `/wsserver` → READY_V2 → 错误/正确密码 → `AI 你好` 首条聊天 → 流式增量 | 是（登录截图刻意省略，避免密码入证据） |
| `commands` | 聊天触发（`AI` / `AI 聊天` / `@ai`）+ 会话数字 ID + 模型/帮助 | 是（逐条断言游戏内 tellraw 文本与 `text.done`） |
| `flow` | CJK+emoji、text.done/usage、461 字节分片、text.failed | 是；渲染效果为 MANUAL |
| `abnormal` | 断线、重连、快照往返、无 Addon、服务端重启 | 部分；破坏性 UI 步骤 MANUAL/SKIP |
| `report` | 写 `results.json` 与 `report-auto.md` | 是 |

### 命令与触发矩阵

`connect` 与 `commands` 阶段覆盖：

- 聊天触发：`AI 你好`、`AI 聊天 你好`、`@ai 你好`，均以 `text.done` 为成功条件。
- 会话命令：`AI 对话 new` 后解析 `#数字编号`；`AI 对话 list`、`Assistant conv list`；
  `AI 对话 resume <n>`、`AI 对话 切换 <n>`；`AI 对话 clear`。
- 其他：`切换模型 list` / `切换模型 main`、`帮助`。
- 未覆盖的负向行为（普通聊天不触发、`@ai` 优先于命令、重连自动恢复登录、失败轮次不写
  JSONL）需要实机人工确认或由 Python 离线测试覆盖；脚本不把它们伪造成 PASS。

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
- 会话数字 ID 从 `1` 开始且旧会话保留；脚本只断言当前连接的 `new/list/resume/clear` 流程，
  不删除或重排已有会话。
- 主脚本不读取 PNG；截图统一交给截图子代理判读。
- 密码从 `.env` 读取后只用于发送登录命令，不打印；登录步骤不保存截图证据。
