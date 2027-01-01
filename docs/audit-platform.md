# 本地审计平台

把每次 Agent 运行（`host.chat.submit` 或游戏内 `AI <内容>` / `AI 聊天 <内容>` /
`@ai <内容>` 触发的 `run_agent`）
的 trace、输入/输出消息、工具调用、token 用量、耗时与错误持久化到本地 SQLite，
并提供一个实时 Web UI。数据默认只留在本机，不需要 `LOGFIRE_TOKEN`，也不占用
产品端口 `8080`。

平台没有内置示例数据源：列表里的每一条记录都来自 Host 进程写入的真实请求。

## 快速开始

```bash
# 一条命令：Host + 审计前端，并自动打开浏览器
python cli.py serve --audit
```

`--audit` 会在 `127.0.0.1:8765` 启动审计前端并打开浏览器；端口被占用时用
`--audit-port` 换一个，仍失败则 Host 照常启动，只打印警告。也可以分开运行：

```bash
# 终端 1：启动 Host（默认把真实 trace 写入 data/audit.sqlite3）
python cli.py serve

# 终端 2：启动查看器
python tools/audit_viewer.py
```

打开 <http://127.0.0.1:8765>。在游戏里发一条 `AI 你好`（或 `AI 聊天 你好` /
`@ai 你好`），请求会在受理时
立即以 `running` 状态出现，结束后更新为 `ok` / `error`，SSE 会自动刷新。

常用参数：

```bash
python tools/audit_viewer.py \
  --host 127.0.0.1 \
  --port 8765 \
  --db data/audit.sqlite3
```

`--db` 必须与 Host 使用的数据库一致；默认两边都是 `data/audit.sqlite3`。

## 审计写入

审计是默认开启的，由 `config.json` 控制：

```json
"logfire": {
  "audit_db": "data/audit.sqlite3"
}
```

- `audit_db` 设为 `null` 可关闭本地审计；
- 环境变量 `MCBE_AUDIT_DB` 优先于配置，可临时切换数据库路径；设为空白可临时关闭；
- 即使 `logfire.enabled` 为 `false`，本地审计仍会工作（此时不会上传任何数据）。

接入后 `config/observability.py` 会向 Logfire 的
`additional_span_processors` 追加一个 `BatchSpanProcessor`（250ms 调度），
不会在 Agent 事件循环里同步写盘。Host 在受理请求时额外写一条 `running` 行，
因此长耗时请求不必等 span 结束才可见。

**隐私说明**

- 审计需要消息正文，因此开启审计时会自动启用 `include_content=True`。
  写入 SQLite 前会屏蔽登录口令、密钥字段和 Bearer 凭据（显示 `[REDACTED]`），保留作者和 token 用量。脚本、聊天和工具参数仍可能包含其他隐私，请限制数据库访问。
- **旧库升级**：先停止使用同一审计库的旧版 Host 和查看器，备份数据库，再启动新版。首次打开时在一个事务内清理旧记录并写入版本号，大库启动会慢一些。后续读取直接使用已脱敏的数据。
- 如果同时配置了 `LOGFIRE_TOKEN`，同一份 trace（含正文）也会上传到 Logfire。
  需要纯本地时设置 `logfire.send_to_logfire: "never"` 或移除 token。
- API 只监听 `127.0.0.1`（可用 `--host` 修改），没有远程鉴权，不要直接暴露到公网。

## 数据模型

SQLite 四张表（`tools/audit/store.py`）：

| 表 | 主键 | 内容 |
|----|------|------|
| `requests` | `id`（= `gen_ai.agent.call.id` / 宿主 `response_id`） | 玩家、会话、provider 实例、模型、状态、开始/结束时间、耗时、输入/输出 token、错误、输入预览、最终输出、完整消息 JSON、根 span 属性 |
| `spans` | `(trace_id, span_id)` | trace 树：parent、名称、kind、scope、operation、状态、纳秒起止、属性 JSON、事件 JSON |
| `events` | 自增 `seq` | 请求变更流；SSE 用它做增量推送与断线续传 |
| `ledgers` | `request_id` | 已结束轮次的精简轨迹和修订号 |

请求状态：

- `running`：Host 已受理（或已看到子 span），根 span 尚未结束；
- `ok`：运行成功并产生最终结果；
- `error`：运行失败或被取消（错误类型/消息写入 `error_code` / `error_message`）。例如模型返回后草稿提交遇到 `FILE_CHANGED`，迟到的成功根 span 只能补充观测数据，不能把宿主失败改为成功；
- `incomplete`：根 span 结束但没有最终结果（仅作为兜底，不会覆盖已写入的终态）。

其他约定：

- trace 归并依据 `gen_ai.agent.call.id`；无 call id 的 span（如 httpx）仍存档，
  但不单独生成请求。
- `scope` 以 `logfire` 开头的内部配置 span 会被忽略。
- 文本字段有截断上限（消息 200k 字符、span 属性 400k 字符），避免单条记录撑爆数据库。
- provider 优先显示 Host 传入的 provider 实例名（`main` / `gemini` 等）；
  缺失时退回 instrumentation 的 `gen_ai.provider.name`。

## 会话聚合

审计仍以「一轮 Agent run = 一条 `requests` 行 = 一个 trace」为粒度；会话视图只是在
查询层按 `(player, conversation)` 聚合同一玩家的多轮请求。

- 归并键为请求行的 `player` + `conversation`；`conversation` 为空或 `NULL` 时归入
  `(default)` 分组。没有 `player` 的请求（如异常数据）不参与会话聚合。
- 标题取该会话中**最早一条非空** `input_preview`；没有输入内容时回落到 conversation id。
- 汇总字段：轮次数、首次/最后活动时间、成功数、失败数、运行中数、输入/输出 token 合计。
- 排序：最后活动时间倒序；时间相同再用 `player`、`conversation` 升序，保证分页稳定。
- 会话内轮次按 `COALESCE(started_at, created_at)` 升序返回；每轮仍带自己的 request id、
  trace id、状态、错误码、耗时和 token。输出预览截断到 500 字符，完整正文用
  `/api/requests/{id}` 查看。
- 同一会话的多轮不会合并 trace；每轮仍是独立 trace，前端按 request id 去重展示。

## 核对模型看到了什么、回答了什么

**找最后一次回答**：选择会话，直接打开「模型上下文」。默认选中最新一轮的最后一次主模型请求，
「本次模型输出」展示这次调用的回答、思考或工具调用。即使玩家没有继续提问，也能看到末次回答。
如果已经选中过轨迹步骤，可以用轮次和模型请求下拉框切换到目标调用。

**查一条上下文注入**：在「对话轨迹」点击「上下文注入」，查看子类型、来源和正文，
再点「查看模型上下文」核对目标片段。例如，上一轮中断后，玩家可能只说了「继续」，
而系统补充了中断原因。系统提醒是注入的一种，脚本运行时反馈也是注入，但属于数据，不能当作玩家指令。
点「对话轨迹」返回原步骤；点「定位到对话轨迹」则跳到当前模型请求。

要确认模型这轮能用哪些技能、在哪个目录工作，在账本搜索「技能目录」或「工作目录」。
同一会话中，技能名和路径首次出现时列出，后续轮次只列出新增、变化或重新出现的指令。
预算提醒、脚本运行时反馈等独立事件即使内容相同，也会分别显示。
点击行可读完整指令，再点「查看模型上下文」会自动展开对应请求的那段系统指令。
固定的 Agent 基础指令和无法核实来源的旧记录仍在「系统指令」中查看。

在「完整上下文」里：

- 展开「系统指令」查看每段指令。框架记录了来源时，可以区分 Agent 基础指令和工作目录等动态指令；
  来源不明时按原顺序编号。常驻指令不会在每次调用前重复占一行。
- 展开「历史消息」或「工具定义」核对更早的对话和当时可用的能力。`user` 通道可能同时承载玩家输入和应用补充的数据，
  因此按片段区分来源。旧记录不能确认来源时保留原始角色，玩家引用提醒标签不会因此变成系统指令。
- 「与上次对比」只比较同轮相邻主模型请求的**输入**。输出单列，不计入变化。重试按各自的 span 展示，
  按原角色、内容、类型和调用 ID 对齐，压缩请求单列。未采集或已截断的区段不推断为删除。

页面显示框架在 `chat` span 中记录的内容，不是 HTTP 原文，也不证明服务端已读取。
没有记录输出时，不拿整轮回复代替某次调用的结果。

## 对照模型输入与执行回执

在「对话轨迹」点工具行。概览依次显示调用参数、首次在后续请求中观测到的结果和折叠的内部执行详情。
点「查看模型上下文」进入对应输入；多次出现时可选不同请求。若没有后续输入，不把内部回执当作已发送。

在**内部事件**展开失败调用，核对原始回执、诊断、取消、冲突和各阶段耗时。`typecheck_ms` 是静态检查耗时（内联脚本计完整的 `check_js` 调用），`compile_ms` 是工作区编译耗时，`lock_wait` 是本轮操作串行等待。`round_trip_ms` 计桥调用；旧记录的这项还包含预检，传输估算也受影响。排队、执行、往返、传输估算与工具总耗时有重叠，不可相加。0 ms 是有效观测值。

`step.bridge_ready` 只提供 MCBEWS 传输版本和协商特性。Addon 构建、Guard 版本和脚本能力无法据此判断。远端返回旧版循环拒绝时，按[规则不一致排查步骤](build-addon.md#排查脚本规则不一致)核对世界实际加载的双包。

排查模型网关超时时，查看 `/api/requests/{id}/events` 中的 `step.model_retry`。
每次实际重发记录实例 `provider`、重试序号 `retry_count`、上次 HTTP 状态 `status_code` 和时间 `t0`。
等待期间被取消不计为重发。SDK 在同一次模型调用内重试，不会新增一轮对话。

## 轨迹（Step）

导出器在每批 span 写完后保存已结束轮次的精简轨迹。切换会话时直接读取，完整模型输入在打开详情时按需读取。旧轮次首次查看时补建轨迹；迟到的记录或脚本反馈只让相关轮次重新生成。运行中的轮次按当前记录展示。

`tools/audit/trajectory.py` 从请求、span、消息和事件生成有序步骤：

| kind | 来源 | 说明 |
|------|------|------|
| `user` | 本轮 user 文本 part | 玩家消息 |
| `remind` | 请求中可核实的上下文注入 | `injection` 描述子类型、来源和位置。系统指令使用 `instruction_index`，消息使用 `message` 和 `part`，下标从 0 开始 |
| `think` | `thinking` part | 没有 block 级时钟：`t1 == t0`，不伪造耗时 |
| `model` | `chat` span | TTFT、token、费用、finish、response id、决定调用的工具，以及真实请求/响应属性 |
| `tool` | 按调用 ID 关联 `tool_call`、`execute_tool` 和 `step.tool_*` 事件 | 以结果里的 `ok` 布尔为准；缺失 span 时用事件补全，轮次已结束但没有返回的调用标为中断（`error`） |
| `sub` | `opentelemetry.instrumentation.httpx` span | 挂到最近的工具或模型祖先；仅对 MCP 请求匹配唯一的 MCP 调用窗口（容差 20ms）。父调用尚未入库或归属不明确时保留 HTTP 明细 |
| `answer` | 每次含正文的 assistant 响应 | 同次响应的文本合并为一行，工具调用前的说明与最终回答分开展示 |
| `compact` | 该请求的 `step.compaction_*` 事件 | 摘要式上下文压缩：`text` 为摘要正文，`status` 取 `ok` / `error` / `running`，失败带 `code` / `message` |
| `error` | 终态为 error | `code` / `message`，`stack` 取根 span 的异常堆栈 |

- 步骤 id 在会话内稳定唯一：`${request_id}:user:0` · `:remind:${index}` · `:answer:${index}` · `:think:${index}` ·
  `:tool:${call_id}` · `:sub:${span_id}` · `:sub:setup:${host}` · `:model:${span_id}` ·
  `:compact:0` · `:error:0`。前端按 id 合并 SSE 增量，所以后端必须用同一方案。
- 时间戳一律由后端给（epoch 秒）。运行中的步骤 `t1` 为 `null`，界面不得为它伪造递增耗时；
  需要「此刻」时用响应里的 `server_time` 或 SSE 帧的 `created_at`，不用浏览器时钟。
- `tool.result` 保留原有执行回执语义，`model_source` 区分 `chat` / `pending` / `missing` / `ambiguous`；仅明确关联时附 `model_result` 与 `model_spans`。同轮重复调用 ID 的步骤键追加 span ID，不共用执行事件或计时。有 `step.bridge_ready` 时附 `bridge_ready`。历史不会重新套用当前精简规则。
- 默认 API 的 model 步骤额外带 `tools` / `request_params` / `input_messages` / `output_messages` /
  `system_instructions`（对应 span 属性，缺失即省略）。限长按**字段**做：字符串 >4000 字符
  变成 `{"__truncated__", "size", "preview"}`，数组 >50 项保留前 50 项并追加
  `{"__truncated__", "omitted"}`；不切序列化后的 JSON，保证仍可解析。
- 工具成败判定：结果 dict 里的 `ok` 是布尔时以它为准（`execute_js` 成功返回
  `{"ok": true, "status": "executed"}`，`status` 是工具自定义状态字，不是成功判据）；
  没有 `ok` 的结果（MCP 文本、旧数据）才回落到 `status` 与 span 状态。
- 账本里 `sub` 行按 `parent_span_id` 缩进挂在父行下，默认折叠，父行显示子调用数；
  首次模型调用前的独立 `/mcp` 握手请求按 host 汇总为「MCP 会话」，单条明细仍在
  `/api/requests/{id}/spans`。
- 排序：`t0` → kind 优先级（`user < remind < think < model < tool < sub < answer < error <
  compact`）→ 产生顺序。

## HTTP API

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/` | 单页前端 |
| GET | `/api/health` | 健康检查 |
| GET | `/api/meta` | 数据库路径、facets（玩家/provider/模型）、统计 |
| GET | `/api/usage` | 全库用量、趋势、模型与玩家排名、用量前十会话和筛选选项。可选 `start` / `end`（Unix 秒，含首不含尾）、`bucket=hour` 或 `day`（默认 day）、`offset_minutes`（UTC 偏移，东正）、`player`、`model` |
| GET | `/api/stats` | 总数、成功/失败/运行中/未完成、平均与 P95 耗时、token 合计 |
| GET | `/api/sessions` | 会话聚合列表；参数 `limit` `offset` `player` `q`（匹配玩家/会话/标题/任意一轮内容），返回 `{items,total,limit,offset}` |
| GET | `/api/sessions/{player}/{conversation}` | 会话概要 + 轮次列表 + `server_time`；路径参数需 URL 编码，无匹配时返回 404 |
| GET | `/api/requests` | 精简请求行分页列表；参数 `limit` `offset` `player` `status` `provider` `q` `conversation` `min_duration_ms` `max_duration_ms` `since` `until` |
| GET | `/api/requests/{id}` | 详情：`request` + `spans` + `events` + `messages` + `tools` + `chats` |
| GET | `/api/requests/{id}/trajectory` | 有序步骤 `{steps, turn_count, has_new_message_index, server_time}`；前端用 `?format=ledger` 略去重复的模型输入与参数 |
| GET | `/api/requests/{id}/context/{span_id}` | 单次输入 `values`、输出 `output` 和缺失说明 `missing`；有前序时另带 `previous`、`previous_missing` 和输入差异 `changes`。`?format=inspector` 按需取限长实录和来源标注 |
| GET | `/api/requests/{id}/spans` | 单独取 trace span |
| GET | `/api/requests/{id}/events` | 请求的变更事件 |
| GET | `/api/traces/{trace_id}` | 按 trace 查询请求与 span |
| GET | `/api/events` | SSE 增量流；支持 `Last-Event-ID` 头或 `last_seq` 参数续传 |

SSE 每 150ms 轮询 `events` 表，心跳 10 秒；事件帧带自增 `id`，浏览器断线重连时
自动携带 `Last-Event-ID`，不会丢事件。跨进程同样有效，因为事件流存在 SQLite 里。

帧固定为 `{seq, event, created_at, request, span, step, delta}`：

| 事件 | 负载 |
|------|------|
| `request.started` / `request.finished` / `request.failed` | 精简请求行（不含 `input_messages_json` / `attributes_json` / `system_prompt`，单帧可达数百 KB） |
| `request.updated` | 精简请求行 + span 增量（`scope` / `call_id` 用于把 span 并回已有步骤） |
| `step.bridge_ready` | `{request_id, version, features}`，传输层协商信息 |
| `step.tool_started` / `step.tool_finished` / `step.error` | `{request_id, t0, t1?, tool?, call_id?, channel?, args?, outcome?, call_outcome?, business_status?, duration_ms?, timings_ms?, result?, code?, message?}` |
| `step.compaction_started` / `step.compaction_finished` / `step.compaction_failed` | `{request_id, t0, t1?, threshold?, keep_tokens?, kept_turns?, from_turns?, kept_messages?, covered_turns?, provider?, model?, duration_ms?, summary_chars?, usage?, ok?, skipped?, code?, message?, fallback?}`；`started` 报阈值口径 `threshold` / `keep_tokens`，`finished` 带 `kept_turns` / `kept_messages`（`skipped` 表示没有可折叠内容）；失败紧急裁剪时 `fallback: "emergency_trim"` |
| `step.text` | 思考/正文增量 `{request_id, kind, index, delta, seq}`，后端按 ~150ms 合并 |

`step.*` 事件经 `config/observability.py` 的 `record_step_event` 写入：工具调用与正文增量
由 `services/agent/agent_core.py` 的 `run_stream_events` 循环直接发出，`step.compaction_*`
由 `AgentApplication._run` 在压缩前后发出，因此它们在 span 结束前就可见；审计关闭时
recorder 为 `None`，事件循环直接跳过。

在轨迹中点开 `run_command`，查看「命令耗时」。`timings_ms` 按实际经过的阶段记录毫秒数，包括调度、等待写锁、记录意图、网关调用和记录回执。网关调用包含 SDK 发送与等待响应，不等于网络 RTT。命令总耗时达到 1 秒或回执未知时，应用日志也会记录 `agent_tool_timing`。

`call_outcome` 表示工具函数是否正常返回，`outcome` 表示是否确认成功。即使函数正常返回，`ok: false` 也会记为 `failed`。若 `business_status` 为 `unknown`，世界操作可能已生效，应先核实再决定是否重试。旧记录没有分段计时。

## 前端

### 架构与构建

审计前端是 React 19 + TypeScript 的单页应用，源码在 `tools/audit/web/`，由
Vite + `vite-plugin-singlefile` 构建成**一个** `tools/audit/static/index.html`：

- 构建产物内联全部 JS/CSS，不引用 CDN 或外部 asset；运行时不需要 Node，也不需要给
  stdlib `server.py` 增加静态资源路由。
- `tools/audit/server.py` 仍然只返回 `static/index.html`，`/api/*` 与 SSE 路径不变。
- 提交的 `static/index.html` 是构建产物，不要手改；修改 UI 请改 `tools/audit/web/src/**`
  后重新构建。CI（`.github/workflows/ci-audit-web.yml`）会跑 `pnpm typecheck` + `pnpm build`
  并校验产物与源码一致、且不含外链资源。
- 深色/浅色选择写入 `localStorage`，首次访问跟随 `prefers-color-scheme`。

开发与构建（Node.js 22+、pnpm 11+）：

```bash
cd tools/audit/web
pnpm install
pnpm dev          # http://127.0.0.1:5174，/api 代理到 127.0.0.1:8765
pnpm typecheck    # tsc --noEmit
pnpm build        # 类型检查 + 生成 ../static/index.html
pnpm harness --   # 只构建 dev/*.html 组件脚手架到 /tmp，不碰 static/
```

开发时先启动 `python tools/audit_viewer.py`（或 `python cli.py serve --audit`）提供 API，
再开 `pnpm dev`。`pnpm build` 的输出会覆盖 `tools/audit/static/index.html`，提交前确认
`pnpm typecheck` 与 `pnpm build` 都通过。

### 排查中断后的下一次请求

1. 在会话头点「轮次失败」定位到整轮错误，或点「工具失败」检查单次调用。重复点击会按时间顺序循环定位；窄屏上先关掉详情再点。即使轮次最终为 `OK`，其中被拒绝的工具仍会计入工具失败。HTTP 子调用不另计。
2. 定位会展开对应轮次和父步骤，清除时间区间；搜索挡住目标时才清空搜索。定位后暂停跟随，点「跟随尾部」回到最新记录。
3. 在错误步骤的「概览」点「查看下一轮首次模型请求」。这里只查紧邻的下一轮；没有下一轮或找不到模型请求时，概览会说明原因。
4. 在「请求」页核对玩家原文和上下文注入。展开「历史消息」可核对更早的内容。标有「本次模型不可见」的片段（`visible: false`）只保留在实录中，不算本次模型输入。输入未记录或已截断时，以提示和 Raw JSON 为准；界面不会拿轮次标题或旧消息补全。

### 信息架构

一条主轴：**会话 → 轮次 → 步骤**。三栏布局。

- **顶栏**：会话 / 全部请求 / 用量统计切换、SSE 连接状态与运行中数量、主题切换。会话与请求页按 `/` 聚焦搜索。
- **左栏**：会话卡片（状态点、玩家、会话 id、相对时间、标题）。切换会话后先显示各轮问答预览，轨迹载入后自动展开详细步骤。搜索走后端 `/api/sessions?q=`。≤860px 收进 Drawer。
- **中栏**：会话头（轮数、失败或运行状态、本会话用量、跟随尾部、折叠全部、刷新）→ 时间概览条 → 账本。
  - **视图切换**：对话轨迹 / 模型上下文 / 内部事件。
  - **账本**：轮次头固定显示提问、耗时和状态。工具行从实际参数与回执生成摘要。点击模型或工具行的子步骤数可折叠；仅按明确的调用 ID 或 span 关联分组。思考行点击展开正文。
  - **时间概览条**：三条泳道（玩家 / 模型 / 工具）+ 三种投影（等宽 / 按耗时 / 实际时间）。
    轮内超过 1s 的空档压成固定宽度并画斜纹带，否则一个 120s 超时轮会把轮内 1.7s 的活动
    压成几个像素。运行中的步骤只画起始标记 + 虚线渐隐，不画假进度。单击色块会取消框选、展开父级、定位到对应步骤并打开详情；再次单击可重新居中。目标被搜索隐藏时清空搜索。反过来点击账本行也会高亮对应色块。
    水平拖动至少 3px 可过滤区间，右键或点击空白清除。
  - **跟随尾部**：新内容到达时滚到底；定位步骤或向上滚动会暂停，滚回底部自动恢复。
- **右栏 inspector**：按 kind 给不同 tab（概览 / 参数 / 结果 / 请求 / 响应 / 正文 / 堆栈 /
  Raw JSON）。模型请求分开展示输入、历史、系统指令和工具定义；响应区分思考、回答与工具调用。宽屏与账本并排，≤1180px 变成覆盖层（遮罩 + 滑入）。
- **全部请求**：切回时立即按当前搜索条件刷新，重连时同步请求、会话和顶栏。顶栏是全局运行数，左栏圆点表示该会话是否在运行，高亮只表示选中。加载失败可单独重试。点击请求定位到对应玩家的那一轮；没有 `player` 的请求只能在这里查看。
- **用量统计**（`?view=usage`）：默认近 7 天，可选今天、近 30 天或全部时间。按浏览器当前 UTC 偏移划分小时或日期，按玩家和请求模型筛选。固定时间范围补齐空桶，全部时间只展示有记录的时段。模型、玩家榜各显示前五和对应的命中率，点击高消耗会话进入轨迹。
- **趋势对照**：上图看 Token，下图看同一时段的缓存命中率。点击折线图图例可单独查看输入、输出或缓存读写，纵轴随可见数据调整；堆叠柱状图只叠加输入和输出。概览中的两条小趋势线各自缩放。悬停、触摸或聚焦图表后用方向键查看精确值。
- **最近一次主模型输入**：会话头显示一次请求的完整输入（含缓存）、调用编号、模型和回执时间。运行中还没收到新回执时标注「上次已报告」。打开「模型上下文」可查看同一提供方和模型的单次峰值，点选历史调用不改变会话头。曲线标出压缩和模型切换，不含辅助摘要调用；缺失输入留空，没有当时的窗口上限就不估算占比。
- **本会话用量**（`?view=session-usage&p=玩家&c=会话`）：从会话头进入，查看所有轮次的合计，不受搜索或时间轴框选影响。切到「按调用」可逐笔核对，包括辅助调用。例如 `#4.30` 是第 4 轮第 30 次模型调用，悬停看这一次的输入、输出、缓存和已报告费用，点击或按 Enter 定位到第 4 轮。切换粒度不改变累计账目。若单轮轨迹缺失，累计输入和输出仍包含该轮，调用次数、缓存和费用只能汇总可用明细。
- **缓存命中率** = 缓存读取 Token 总数 ÷ 全部输入 Token 总数。累计视图把未报告的缓存读写按 0 计算；单次调用缺少缓存读取时不推算未命中输入。有输入但未报告缓存时显示 `0%`；没有输入或运行中读取数暂时超过输入时显示 `—`，趋势线在此断开。未命中输入为输入减去缓存读取。`/api/usage` 和模型调用的 `tokens` 仍以 `null` 表示缺失的 `cache_read_tokens` 或 `cache_write_tokens`。
  总量只加请求输入和输出，缓存已包含在输入中，推理不另加。推理和费用仅汇总已报告的模型调用，未报告费用不等于免费。旧审计库首次打开会自动为 chat 记录建立索引。
- 键盘：`↑` / `↓` 切换步骤，`Esc` 先关闭 inspector、再清除框选，`/` 聚焦搜索。
- 深链：`?view=&p=&c=&step=&q=&mode=`，用 `history.replaceState` 写入，不堆历史栈。
- 动效只留给低频动作：inspector 滑入、tooltip 出现、跟随尾部药丸、新行进入高亮。
  hover / 选中 / 键盘 / 折叠 / tab 切换都不做动画；只动 `transform` 与 `opacity`；
  曲线只用 `tokens.css` 里的 `--ease-out` / `--ease-in-out` / `--ease-drawer`；
  `prefers-reduced-motion` 下保留透明度、去掉位移。
- 所有动态文本都通过 React children 渲染（默认转义），不使用
  `dangerouslySetInnerHTML`，也不把用户数据拼进 HTML 字符串。

## 测试

```bash
pytest
```

覆盖：

- `tests/test_audit_store.py`：持久化、筛选分页、统计、事件游标、span 归属、终态保护，
  以及会话分组、标题选择、轮次顺序、`(default)` 分组、CJK、分页边界、`running_count`；
- `tests/test_audit_exporter.py`：用真实 SDK `ReadableSpan` 验证成功/失败映射、
  消息与 token、工具计数、幂等、忽略 logfire span、span 增量；
- `tests/test_audit_api.py`：JSON API、静态页、404、SSE `Last-Event-ID` 续传，
  以及 `/api/sessions` 列表/筛选/分页、会话详情、URL 编码、trajectory 端点；
- `tests/test_audit_trajectory.py`：步骤拼装——kind 映射、tool ↔ span 关联、id 方案、
  排序、model 真实属性与按字段限长、`compact` 步骤；
- `tests/test_compaction.py`：摘要式压缩的触发边界、尾部轮数、摘要超限截断、增量摘要、
  失败 / 超时 / 取消降级、存储往返与审计事件（全部 `FunctionModel`）；
- `tests/test_audit_integration.py`：产品启动配置下真实 span 落库，
  `AgentApplication` 受理即写 `running`、结束写终态，以及运行期间的 step 事件；
- `tests/test_observability.py`：审计默认开启、环境变量覆盖、关闭开关、失败降级、step 事件限长；
- `tests/test_stop_command.py`：游戏内 `#stop` 的命令匹配、认证、取消语义与审计 `CANCELLED`。

涉及前端源码时额外运行：

```bash
cd tools/audit/web
pnpm typecheck
node --experimental-strip-types --test dev/*.test.mjs
pnpm build
```

提交的 `static/index.html` 必须与源码构建结果一致；构建产物应保持单文件，不出现外部
`<script src>` 或 `<link rel="stylesheet">` URL。

## 文件

| 文件 | 作用 |
|------|------|
| `tools/audit_viewer.py` | 启动入口 |
| `tools/audit/store.py` | SQLite schema 与读写、会话聚合 |
| `tools/audit/span_mapping.py` | `ReadableSpan` -> 请求/span 记录 |
| `tools/audit/exporter.py` | `SpanExporter` + `BatchSpanProcessor` 工厂 |
| `tools/audit/ledger.py` | 生成和读取已保存的精简轨迹 |
| `tools/audit/trajectory.py` | 纯函数：请求 + span + 消息 → 有序步骤 |
| `tools/audit/server.py` | stdlib HTTP API + SSE |
| `tools/audit/static/index.html` | 构建后的单文件前端（提交，勿手改） |
| `tools/audit/web/` | React + TypeScript 前端源码、Vite 配置与 pnpm 锁文件 |
| `tools/audit/web/src/types.ts` | 前后端唯一契约（Step / 精简请求行 / SSE 帧 / 步骤 id 方案） |
| `tools/audit/web/src/store.ts` | reducer + SSE 增量合并（按 step id，结构共享） |
| `tools/audit/web/src/components/` | `ledger/` · `strip/` · `inspector/` · `atoms/` 与外壳组件 |
| `tools/audit/web/dev/` | 组件级 harness（`pnpm harness` 构建到 /tmp） |
| `config/observability.py` | 审计默认接入、请求开始/结束记录、step 事件 recorder |
| `services/agent/agent_core.py` | `run_stream_events` 循环里发 step 事件 |

## 限制

- 仅本地单机使用，无登录/鉴权。
- 不做自动清理/保留策略；长期运行请自行归档或删除 `data/audit.sqlite3`。
  step 事件使一次轮次的事件量约增加「2 × 工具数 + 若干文本增量」。
- 单轮 trajectory 响应可能很大：带上 model 的真实请求/响应属性后，真实库里最大的一轮
  （53 步 / 31 工具）约 400KB（此前约 53KB）。这是一次性 HTTP 拉取、不进 SSE；嫌大可调低
  `trajectory.py` 里的 4000 字符 / 50 项两个阈值。
- 账本未做虚拟滚动。已在 220 行的真实会话快照中验证定位与折叠，更大规模的性能未验证。
- 概览条使用 Pointer Events，键盘可用上下键逐行选择，区间框选仍需指针。
- 真实 MCBE 客户端流量下的 step 事件时序与界面实时表现**未实机验证**：数据通路已用离线
  `FunctionModel` 与 `tests/test_audit_integration.py` 验证，真实浏览器 `EventSource` 只验证过
  连接与帧格式，没有在真实 Agent 运行期间观察过增量合并。
- 摘要式压缩在真实 MCBE 客户端下的时长、`#stop` 打断与断线取消行为**未实机验证**；审计
  `compact` 步骤仅由离线 `FunctionModel` 与单元测试覆盖。
