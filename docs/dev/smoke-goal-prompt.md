# 目标：在 Android API 36 模拟器上自主完成 MCBEWS/2 全量真实 MCBE 冒烟测试

## 提示词正文

你现在的唯一目标是：在 API 36 安卓模拟器上亲自启动服务、进入 Minecraft、连接并逐项完成下方全部冒烟测试，留下可核查的证据，最后交付报告，并把过程中验证过的操作沉淀成可重复执行的自动化冒烟脚本，方便后续继续测试。不要只给测试计划，不要用自动化测试结果冒充实机结果。持续自主执行，直到满足「完成定义」或触发「停止条件」。

测试范围以 `CLAUDE.md` 的「MCBEWS/2 发布与 smoke gate」和 `MCBE-AI-Agent-addon/README.md` 的发布前 smoke 清单为准。

### 完成定义（DoD）

1. 下方每一项都有明确结论：`PASS` / `FAIL` / `NOT VERIFIED（附原因）`。
2. 每个 PASS 至少有一份证据：服务端日志片段、模拟器截图路径、或游戏内可复现命令。
3. 产出 `smoke-evidence/<YYYYMMDD-HHMM>/report.md`，包含：
   - 环境信息：commit SHA、`_version.py`、`mcbe-ws-sdk` 版本、Android build、MCBE 版本、AVD 名称、adb serial；
   - 逐项测试矩阵与结论；
   - FAIL 项的最小复现步骤与日志/截图索引；
   - NOT VERIFIED 项的具体原因。
4. 产出可复用的自动化冒烟脚本（见 Phase 6），并在本次真实环境中用它完整跑通主体流程，结果与手工结论一致。
5. 收尾：停止 Host、关闭模拟器、清理临时脚本。不要 git commit / push。

### 环境事实（先自检，缺失就报告，不要猜）

- 工作目录：`/home/riceawa/Desktop/code/MCBE-AI-Agent`
- 模拟器：用 `adb devices` 找在线设备，用 `emulator -list-avds` 找 API 36 AVD。优先复用已安装 MCBE 且已登录的实例，不要重装、不要清除用户数据。
- 网络：优先 `adb reverse tcp:8080 tcp:8080`，游戏内 `/wsserver 127.0.0.1:8080`；不行再用 `10.0.2.2:8080`。
- 服务：`python cli.py serve --dev`（端口 8080）。登录密码取 `.env` 的 `WEBSOCKET_PASSWORD`，不得出现在截图或报告中。
- 模拟器性能可能较慢：所有等待用轮询（日志/画面）而不是固定短 sleep；单次 LLM 回复最多等 120 秒。

### 铁律

- 主代理绝不直接 `Read` 截图 PNG。所有截图取证交给子代理，见「截图子代理协议」。
- 不修改 `mcbe-ws-sdk`；不改产品代码或测试来让结果变绿。发现真实 bug 只记录最小复现与证据；只有当它阻塞后续测试时才做最小修复，并单独说明改了哪些文件。
- 不删除、不重置用户世界和账号数据；改世界设置前先截图留档。
- 中文/emoji 输入：`adb shell input text` 不支持非 ASCII，使用 ADBKeyboard 广播（`com.android.adbkeyboard`）或剪贴板粘贴。两者都不可用时，该项标记 `NOT VERIFIED`，不得用 ASCII 冒充。
- 不伪造结果。模拟器跑不动、账号需要人工登录/验证码、密钥缺失时，暂停并说明。
- 自动化脚本必须参数化：设备 serial、AVD、证据目录、超时、端口都从参数或环境读取，不写死本次环境；不得修改产品代码或测试标准来让脚本变绿。

### 执行阶段

#### Phase 0 环境与基线

1. adb/emulator 自检，记录 serial、Android 版本、分辨率。
2. 确认 MCBE 已安装并能进入主菜单（由截图子代理确认）。
3. 构建 Addon：`cd MCBE-AI-Agent-addon && pnpm install && pnpm build:production && pnpm mcaddon:production`。
4. 检查测试世界是否已启用 Addon/资源包；未启用才部署：`adb push` `.mcaddon` 到 `/sdcard/Download/`，用 VIEW intent 触发导入，再由截图子代理完成世界设置里的启用步骤。API 36 分区存储下不要直接写 `Android/data`。
5. 启动 `python cli.py serve --dev`，观察日志直到监听就绪。

#### Phase 1 单玩家基线

自主完成：`/wsserver` → `#登录 <密码>` → `AI 你好`。再分别用 `AI 聊天 你好`、`@ai 你好`（以及 `你好 @ai`）确认三种触发方式都能得到流式回复；确认错误密码有明确提示、日志中 `READY_V2` 出现在任何业务执行之前。

#### Phase 2 命令矩阵（单玩家）

逐条执行并记录：

- `#登录` 正确/错误密码
- 聊天触发：`AI <内容>`、`AI 聊天 <内容>`、`@ai <内容>`、`<内容> @ai`，都应提交同一段聊天并流式回复
- `AI 对话 new` / `clear` / `resume <数字>` / `list`；确认别名 `AI 会话 列表`、`AI 对话 切换 <数字>` 也可用
- 普通聊天（既无 `AI` / `AI 聊天` 前缀也无 `@ai`）不触发 AI；`@ai AI 对话 list` 按聊天内容 `对话 list` 处理，不执行会话命令
- `切换模型 list`，再切回 `main`
- `帮助`
- 旧 `AGENT 聊天`、`AGENT 对话`、`AGENT 保存`、连续模式、上下文开关以及 save/restore/delete 已删除、不再注册；输入后不应执行任何 AI 请求或产生副作用（不再是「返回已移除提示」）

每步都用截图子代理确认游戏内文本，而不是只看服务端日志。

#### Phase 3 双玩家 × 双会话

目标：两名玩家共享同一连接，各自两个 conversation，互不串线。

- 第二个客户端：优先第二个 AVD，或同一 AVD 用 `-read-only -port 5556` 启动第二个实例，并准备第二个账号。同账号无法双开时，如实标记该项 `NOT VERIFIED`。
- 按玩家认证：A 执行 `#登录` 后 B 仍应要求登录；同一连接下两人各自持有 token。
- 交叉验证：A 的回复只到 A，B 的回复只到 B；A 切换 conversation 不影响 B；历史、锁、上下文按 `(connection_id, player_name, conversation_id)` 分桶。
- 记录 `event.sender`、ScriptEvent source 与桥身份是否一致。

#### Phase 4 文本与流控

- CJK + emoji：发送含中文和 emoji 的长消息，确认完整渲染、无乱码、emoji 不被截断。
- 461 字节预算：让模型输出长文本，确认分片不触发 MCBE 拒绝、顺序正确、无重复/丢失；从日志或工具记录实际 `commandLine` 字节数。
- `text.done` 只出现一次并携带 usage；异常路径产生 `text.failed`。
- 长会话：多轮对话后再请求长回复，确认单帧完成或返回结构化超限错误，不出现半截静默失败。

#### Phase 5 异常与生命周期

- 断线：游戏中退出/切后台/断网，确认 pending 请求被清理、任务被取消；重连重新绑定，不重放旧消息。
- `get_player_snapshot` 往返：聊天触发快照工具，确认返回玩家名、维度、坐标等且与游戏内一致。
- 旧 Addon / 无 Addon：禁用或移除 Addon 后连接，确认被明确拒绝（游戏内提示 + 服务端日志），恢复后重新可用。
- 服务端重启：客户端重连后的行为符合预期。

#### Phase 6 沉淀自动化冒烟脚本（必做）

把本次手工验证过的稳定操作固化成脚本，目标是「下次一条命令跑完主体流程，只把视觉判读留给子代理/人工」。

**交付物**

- `tools/smoke/run_smoke.py`：Python 3.11+，只用标准库和仓库已有依赖，不引入新依赖。
- `tools/smoke/README.md`：前置条件、AVD/账号准备、各阶段说明、参数、退出码、典型用法。
- 可选 `tools/smoke/checks/`：按阶段拆分检查项，便于后续增删。

**脚本必须支持**

- 分阶段执行，至少包含：`env`（adb/AVD/MCBE 自检）、`build`（构建并按需部署 Addon）、`serve`（启停 Host 并等待就绪）、`connect`（`/wsserver` + `#登录`）、`commands`（Phase 2 命令矩阵）、`flow`（CJK/emoji/长文本/461 字节）、`abnormal`（断线、快照往返、旧 Addon/无 Addon）、`report`（汇总）。
- 参数：`--serial`、`--avd`、`--evidence-dir`、`--phase`、`--skip-build`、`--dry-run`、`--keep-server`、`--timeout`、`--port`；也可用环境变量覆盖。
- 所有等待使用轮询（端口、日志关键字、adb 状态、画面变化），禁止裸 `sleep` 猜时间；超时输出明确原因。
- 截图按稳定路径命名（`<evidence-dir>/<phase>/<check>.png`），供截图子代理或人工判读。
- 机器可判定的项（进程、端口、日志关键字、adb 状态、命令回显）自动断言；纯视觉项输出 `MANUAL` 并附截图路径，不假装自动通过。
- 结果输出：控制台摘要 + `<evidence-dir>/results.json`（每项 id、status、evidence、error）+ 退出码约定（`0` 全 PASS，`1` 存在 FAIL，`2` 环境阻塞）。
- 安全与幂等：密码从 `.env` 读取且不打印；`try/finally` 清理 Host 进程、`adb reverse`、临时文件；失败也保留现场证据；不重置世界和账号；重复执行不残留。

**验收**

1. `python tools/smoke/run_smoke.py --help` 与 `--dry-run` 正常。
2. 在本次环境中用脚本实际跑一遍主体流程（至少 `env` → `serve` → `connect` → `commands`），结论与手工测试一致；视觉项由截图子代理按脚本产出的路径复核。
3. `report.md` 写明脚本用法、本次覆盖的阶段，以及仍需人工/子代理判读的检查项。
4. 如果脚本结果与真实画面/日志冲突，以真实证据为准并修复脚本，不得修改判定标准。

#### Phase 7 收尾

写 `report.md`（矩阵 + 证据 + 复现 + 未验证原因 + 脚本用法），停止 serve，关闭模拟器，清理临时文件。

### 截图子代理协议（降低主会话请求时长）

需要看画面时，不要自己 `Read` 图片。一次子代理调用完成“操作 + 截图 + 判读”，只让它返回短文本结论。

- 子代理类型：`general-purpose`；提示词第一行固定为 `Active task: <python3 ./.trellis/scripts/task.py current 的输出>`。
- 一次调用覆盖一整段 UI 流程（输入命令、等待、截图、必要时重试），不要一截图一调用。
- 子代理职责：
  1. `adb -s <serial> exec-out screencap -p > smoke-evidence/<run>/<step>.png`
  2. 用 `Read` 打开 PNG 判读；画面仍在加载则等 5–10 秒重截，最多 3 次。
  3. 只返回不超过 15 行：屏幕关键文本逐字摘录、UI 状态、红字/报错、结论（PASS/FAIL/不确定）、截图路径。
- 主代理只在结论矛盾或需要精确文本时，再派子代理复查指定区域，不要索取整张图的描述。
- 子代理提示词模板（括号内替换）：

  你只做模拟器取证，不做产品决策。
  设备：<serial>；证据目录：<dir>。
  任务：<具体步骤，例如“在聊天框输入 你好😀 并发送，等待 30 秒”>。
  完成后按约定格式回报：关键文本 / UI 状态 / 报错 / 结论 / 截图路径。不要贴大段日志。

### 停止条件

- 全部 DoD 项都有结论 → 交付 `report.md` 并结束。
- 环境性阻塞（无 API 36 设备、MCBE 无法启动、账号需人工登录、缺少付费密钥）→ 停止并说明已完成与未完成项，不得降级成假测试。

## 追加目标（2026-12-04）：完善 Logfire 审计追踪平台与前端

在冒烟测试之外，继续优化仓库现有的 Pydantic AI + Logfire 审计追踪平台：

1. 以 `tools/audit_viewer.py`、`config/observability.py` 和真实运行数据为基础，形成可长期使用的本地审计平台，而不只是离线演示页。
2. 前端清晰易用，支持实时查看每一个请求：请求列表、筛选、trace 树/瀑布图、请求详情（消息、工具调用与结果、token usage、耗时、错误）、实时增量更新。
3. 可参考 Langfuse / LangSmith / Jaeger / Honeycomb 等成熟产品的信息架构，但不照搬品牌与视觉。
4. 该目标由独立子代理并行完成，产出实现、测试与使用说明；不得影响正在进行的 MCBE 冒烟测试环境，不得 git commit / push。
5. 主代理在最终报告中汇总该子目标的完成状态与验证方式。
