# 设计：审计前端流式轨迹界面

本文只讲边界、契约、数据流与取舍。需求与验收见 `prd.md`，执行顺序见 `implement.md`。

## 1. 现状（已核实的关键事实）

| 事实 | 证据 |
|------|------|
| span 只在**结束后**导出 | `config/observability.py:80-90` 挂 `BatchSpanProcessor(250ms)`；`tools/audit/exporter.py:35-69` 在 `export()` 里处理 `ReadableSpan` |
| 流式增量只发往游戏，审计零写入 | `services/agent/agent_core.py:189-268` 的 `TextDelta` / `ThinkingDelta` / `ToolStatus` 只进 `sink` |
| SSE 帧只有 request 行，没有 span | `tools/audit/server.py:319-348`，payload `{seq, event, request}` |
| `events` 表 payload 已有 `span_id` / `operation` / `root` | `tools/audit/exporter.py:56-66` |
| 一次成功 turn 产生**两条** `request.finished` | Host 终态 `config/observability.py:219-223` + 根 span 导出各一条 |
| `input_messages_json` / `started_at` 是 last-writer-wins | `tools/audit/span_mapping.py:227-254`，任何带 call id 的 span 都会写 |
| 截断会破坏 JSON 合法性，API 静默返回 `messages: null` | `tools/audit/store.py:218-223` + `815-827`（`MAX_ATTRIBUTES_CHARS=400k`，当前最大 72k） |
| 关联键已存在 | message part 的 `tool_call.id` == `execute_tool` span 的 `gen_ai.tool.call.id`（实测一致） |
| `new_message_index` 未暴露且 14/42 缺失 | 只在根 span attributes 里 |
| `_chat_view` 丢掉 TTFT / cost / reasoning / finish_reason | `tools/audit/server.py:97-111` |
| 会话搜索只搜已加载的 50 条 | `tools/audit/web/src/components/SessionList.tsx:31-34`，`/api/sessions` 无 `q` |
| 无 player 的请求不进会话视图 | `tools/audit/store.py:138`，实测 1 条 |
| 写事务粒度 | 每条 span 4–5 个独立事务（`exporter.py:49-66`），31 次工具的一轮 ≈ 200 次 |

## 2. 边界

**改动**：新增 `tools/audit/trajectory.py`（纯函数）；扩展 `tools/audit/server.py`、
`tools/audit/store.py`、`tools/audit/span_mapping.py`、`tools/audit/exporter.py`；
在 `services/agent/agent_core.py` 事件循环与 `config/observability.py` 增加审计写入钩子；
重写 `tools/audit/web/src/**`；重构建 `tools/audit/static/index.html`；
新增前端 CI job；更新 `docs/audit-platform.md`。

**不改**：SDK（独立仓库）；`cli.py --audit` / `--audit-port` 语义；`tools/audit_viewer.py`
参数；端口与监听地址；三张表的 schema（不加列、不加 migration）；游戏内命令树；
JSONL 会话存储。

## 3. 数据模型：Step（轨迹步骤）

`build_trajectory(request, spans, messages) -> list[Step]` 是纯函数，不碰数据库。

```jsonc
{
  "n": 6,                      // 会话内连续序号
  "kind": "tool",              // user|remind|model|think|tool|sub|answer|error|compact|script
  "t0": 1796.123, "t1": 1796.141,   // epoch 秒；运行中 t1 为 null
  "status": "ok",              // ok|error|running
  "turn": 2,                   // 所属轮次（从 1 起）
  "text": null,                // user/remind/answer/think 正文
  "injection": null,           // remind 可带 {message,part,end_part?,label,source?,nature?,scope?}，原始位置从 0 起，含尾
  "tool": "get_player_snapshot",
  "channel": "server",         // server|addon|http
  "call_id": "call_00_...",
  "args": {}, "result": null,
  "call_outcome": "success", "business_status": "ok", "timings_ms": null, // 可选；阶段耗时单位为毫秒
  "model": null, "provider": null, "ttft": null,
  "tokens": {"in": 0, "out": 0, "reasoning": 0},
  "cost": null, "finish": null, "response_id": null,
  "code": null, "message": null, "stack": null,   // error 专用
  "span_id": "…", "parent_span_id": "…"
}
```

**步骤 id（前端按它合并 SSE 增量，必须稳定可预测）**：

| kind | id |
|------|-----|
| user | `${request_id}:user:0` |
| remind | `${request_id}:remind:${index}`（上下文注入，按位置查看所属模型请求） |
| answer | `${request_id}:answer:${index}`（同一次响应的 text part 拼接） |
| think | `${request_id}:think:${index}`（本轮内 thinking part 的 0 基序号） |
| tool | `${request_id}:tool:${call_id}` |
| sub | `${request_id}:sub:${span_id}` |
| model | `${request_id}:model:${span_id}` |
| error | `${request_id}:error:0` |

单请求 trajectory 里 `turn` 恒为 1、`n` 为请求内 1..k；前端按会话重新编号。

**拼装规则**（顺序敏感，按此执行）：

1. 从根 span attributes 读 `pydantic_ai.new_message_index`；缺失时把 `messages` 全部视为本轮。
2. 本轮 messages 展开成 part 序列：`assistant` 的 `text` → `answer`，已核实的上下文注入 → `remind`，
   `thinking` → `think`，`tool_call` → `tool`，`tool_call_response` → **并入对应 `tool`**
   （按 `tool_call.id`），不单独成行。
3. `chat` span（`operation == "chat"`）→ `model` 行；按 `start_ns` 排序。
4. `execute_tool` span → `tool` 行；其子 span 中 scope 为
   `opentelemetry.instrumentation.httpx` 的 → `sub` 行，parent 为该 tool。
5. 关联：message 的 `tool_call.id` ↔ `execute_tool` span 的 `gen_ai.tool.call.id`。
   有 span 用 span 的 `start_ns`/`end_ns`（纳秒精度）；没有 span 的 part 用所在轮次的
   `started_at` 兜底，`t1 = t0`。
6. `error` 行：请求终态 `status == "error"` 时追加，`code` / `message` 取
   `error_code` / `error_message`，`stack` 取根 span `events_json` 里的 `exception`。
7. 排序：`t0` 升序，`t0` 相同用 kind 优先级 `user < think < model < tool < sub < answer < error`。

**时间来源**：span 用 `start_ns` / `end_ns`（纳秒 → 秒，除以 1e9）；无 span 的行用轮次
`started_at`。**message 级没有时间戳**，这是硬事实，所以 part ↔ span 的对齐只能靠
`tool_call.id`，不靠时间。

## 4. API 契约（全部是加法）

| 端点 | 变化 |
|------|------|
| `GET /api/requests/{id}/context/{span_id}` | `values` 为输入，`output` 为本次模型输出，`changes` 仅比较输入。`?format=inspector` 的实录另附指令来源与注入位置 |
| `GET /api/requests/{id}/trajectory` | **新增**：`{steps: Step[], turn_count, has_new_message_index}` |
| `GET /api/events` | `request.updated` 帧增加 `span` 字段（该 span 的行）；`request` 字段改为**精简行**（不含 `input_messages_json` / `attributes_json` / `system_prompt`）。新增 `step.*` 事件类型帧（见 §5） |
| `GET /api/requests` | 新增 `conversation` 过滤参数 |
| `GET /api/sessions` | 新增 `q`（匹配 player / conversation / 标题 / 该会话内任意轮次的 `input_preview` / `output_text`） |
| `GET /api/requests/{id}` | `chats[]` 增加 `ttft_ms` / `cost` / `reasoning_tokens` / `finish_reasons` / `response_id`；`tools[]` 增加 `channel` |
| `_SSE_POLL_SECONDS` | 350 → 150 |

**SSE 帧形状**：

```
id: 512
data: {"seq":512,"event":"request.updated","request":{…精简行…},"span":{"span_id":"…","operation":"execute_tool","parent_id":"…","name":"…","status":"OK","start_ns":…,"end_ns":…}}
```

`request.started` / `request.finished` / `request.failed` 保持现有形状。精简行是为了解决
当前「单帧可达数百 KB」的问题；前端需要完整行时走 `/api/requests/{id}`。

## 5. 步骤级实时事件

新增事件类型，写入既有 `events` 表（`store.record_event(request_id, type, payload)`）：

| type | payload | 产生点 |
|------|---------|--------|
| `step.tool_started` | `{request_id, tool, call_id, channel, args, t0}` | `FunctionToolCallEvent` |
| `step.tool_finished` | `{request_id, tool, call_id, outcome, call_outcome?, business_status?, timings_ms?, duration_ms, t0, t1}` | `FunctionToolResultEvent` |
| `step.text` | `{request_id, kind: "text"\|"thinking", index, delta, seq}` | `PartStartEvent` / `PartDeltaEvent`，按 ~150ms 合并 |
| `step.error` | `{request_id, code, message, t0}` | 终态 |

时间戳一律由后端给（epoch 秒，浮点），前端不猜时间。`index` 与步骤 id 的 index 一致
（text 恒为 0；thinking 是本轮内 think part 的 0 基序号）。SSE 帧增加 `created_at`
（events 行的时间）。运行中的 step：`t1` 为 null、`status` 为 `running`；span 结束后的
`request.updated` 只更新 `span_id` 匹配行的 `t1` / `status`，不得为同一个 tool 新建重复行。

**接入点**：`services/agent/agent_core.py` 的 `async for event in events` 循环是所有流事件
的唯一汇集点，在这里加一个可选的 `audit` 回调（`Callable[[str, Mapping], None]`，同步、
不 await、不抛异常）。`AgentApplication` 从 `config/observability.py` 注入
`record_step_event`；`audit_db` 为 `null` 时传 `None`，循环里 `if audit:` 直接跳过。

**为什么不用 span**：pydantic-ai 的 `execute_tool` span 在工具**结束后**才结束，运行时拿不到
「进行中」的 span；用事件表反而更简单，也不需要 OTel 自定义 span。

**失败语义**：回调整体包在 `try/except Exception` 里静默吞掉并记 debug 日志——审计不能
让 Agent 轮次失败。事件 payload 走既有 `MAX_EVENT_PAYLOAD_CHARS=20k` 截断。

## 6. 前端结构

```
tools/audit/web/src/
  main.tsx                 主题 Root（保留）
  App.tsx                  只做布局与路由同步（目标 < 200 行）
  api.ts                   类型 + fetch（保留并扩 Step / 精简行类型）
  store.ts                 useReducer + hooks：会话 / 轨迹 / SSE / 选择
  url.ts                   深链读写（history.replaceState + URLSearchParams）
  theme.ts                 antd token（保留）+ 动效 token
  styles.css               CSS 变量 + 账本 / 概览条 / inspector 样式
  components/
    KindTag.tsx  StatusDot.tsx  Duration.tsx  JsonBlock.tsx  CopyButton.tsx   ← 共享原子
    SessionList.tsx  SessionCard.tsx  RequestTable.tsx
    TimelineStrip.tsx     三泳道 + 投影 + 拖选
    Ledger.tsx  TurnHeader.tsx  LedgerRow.tsx  ThinkBlock.tsx
    Inspector.tsx         + InspectorTabs.tsx
    FollowPill.tsx  TopBar.tsx  EmptyState.tsx
```

**状态**：单个 `useReducer` 存 `{view, sessionKey, steps, selectedStepId, collapsed,
query, range, follow, tab, live}`；SSE 回调只 `dispatch`，渲染在 `requestAnimationFrame`
里合并（每帧最多一次）。弃用现有 `App.tsx` 的 20+ `useState` + 15 `useRef` + 三个乐观计数集合。

**流式合并**：SSE 的 `step.*` 事件按 `call_id` / `kind` 增量合并进 `steps`；`request.updated`
带 span 时按 `span_id` 更新对应行的 `t1` / `status`；**不再**「事件触发 → 重取整份 detail」。
只在首次选中会话 / 断线重连 / 手动刷新时整取。

**保留的 antd 部件**：Select、Drawer、Tooltip、Input、ConfigProvider（主题 + zhCN）。
内容层（账本 / 概览条 / inspector）全部自绘，不用 antd `Layout` / `Table` / `Tabs`
——现有 `styles.css` 里成片的 `!important` 就是为了盖 `Layout` 背景。

## 7. 动效规范

门槛先行：这个界面是**高频数据工具**，多数交互不做动画。

| 交互 | 频率 | 决定 |
|------|------|------|
| hover / 选行 / 键盘 ↑↓ / 折叠展开 / tab 切换 | 每天几十到上百次 | **不做动画**，瞬时状态切换 |
| 新行进入账本 | 偶发（每个轮次几次） | 做：透明度 + 4px 上移 |
| 运行中的行 | 持续状态指示 | 做：脉动圆点 + kind 标签呼吸 |
| Inspector 开合（宽屏） | 偶发 | 不做位移；只做内容淡入 |
| Inspector / Drawer 覆盖层（窄屏） | 偶发 | 做：滑入 + 遮罩淡入 |
| 概览条 hover 指示线 / 拖选选区 | 高频 | 不做动画 |
| 「跟随尾部」按钮出现 | 偶发 | 做：淡入 + 6px 上移 |
| 新请求高亮 | 偶发 | 做：背景色淡出 |

**Token**（写进 `styles.css` 的 `:root`，不另起一套）：

```css
--ease-out: cubic-bezier(0.23, 1, 0.32, 1);
--ease-in-out: cubic-bezier(0.77, 0, 0.175, 1);
--ease-drawer: cubic-bezier(0.32, 0.72, 0, 1);
--dur-fast: 120ms;   /* 状态变化、淡入 */
--dur-base: 200ms;   /* 抽屉、浮层 */
```

**规则**：
- 只动 `transform` 与 `opacity`；accordion 的 `height` 例外。
- 绝不用 `scale(0)`；进入从 `translateY(4px)` + `opacity: 0` 起。
- 进入 / 退出用 `--ease-out`；屏幕内移动用 `--ease-in-out`；抽屉用 `--ease-drawer`。
- 不用内置 `ease` / `ease-in`；不用 `transition: all`，逐属性写。
- 持续状态（脉动）用 CSS `@keyframes`（脱离主线程，流式负载下不掉帧）；
  可能被快速重复触发的（跟随按钮、toast）用 `transition` 而不是 keyframes。
- **运行中的行绝不动画耗时数字**——只画起点脉动标记。
- `prefers-reduced-motion: reduce`：保留 `opacity` / `color` 过渡，去掉 `transform`
  位移与脉动。
- 触屏 hover 用 `@media (hover: hover) and (pointer: fine)` 门控。

## 8. 取舍

| 取舍 | 选择 | 理由 |
|------|------|------|
| 轨迹拼装放哪 | 后端纯函数 + `/trajectory` 端点 | 可单测；前端不再自己 join 三个平行数组；未来别的前端（CLI / 导出）能复用 |
| 步骤级实时用什么 | 事件表 + SSE | 不引入 WebSocket（stdlib server 只有 `do_GET`）；不新增 OTel span |
| 投影默认 | 等宽 | 「按耗时 / 实际时间」会被一个 120s 超时轮支配，等宽下每轮都能看清 |
| 轮内空闲 | 压缩 + 斜纹标记 | 保留「等了很久」这个信息，又不让它吃掉整条宽度 |
| 思考行耗时 | 不显示 | 没有 block 级时钟；画 `—` 是噪音 |
| 是否保留 antd | 保留做控件层 | 深色 / 中文 / 无障碍现成；全去掉要手写 Select / Drawer / Tooltip，收益不抵风险 |
| 会话级轨迹 | 客户端按轮次聚合 | 后端只给单轮 trajectory；N+1 次请求在本地 SQLite 上可接受，且分页友好 |
| 全部请求视图 | 保留为次级 | 无 player 的请求不进会话聚合 |

## 9. 与 `stop` 命令的接口预留

游戏内 `stop` 命令由独立任务实现。轨迹界面只依赖两点，二者都已在现有契约内：

1. 取消后的请求终态是 `status = "error"` + `error_code = "CANCELLED"`
   （`services/agent/application.py:230-236, 313-321, 365-372, 402-408`）。
2. 失败轮次保留部分输出 `output_text`（`config/observability.py` 的
   `record_request_finished`）。

前端把 `CANCELLED` 与 `TIMEOUT` / `LLM_ERROR` / `USAGE_LIMIT` / `NO_RESULT` 一样渲染为
ERROR 行；**不新增** `cancelled` 状态（`store.py:190, 299-304` 的终态保护语义不变）。
如果 stop 命令希望区分「用户主动停止」与「异常失败」，应作为 `error_code` 的取值而不是
新 status——这样不需要改 `_TERMINAL_STATUSES`。

## 10. 兼容与回滚

- **兼容**：所有后端改动是加法。`/api/requests/{id}` 的键集合与顺序不变（`test_audit_api.py`
  断言）；SSE 帧保留 `seq` / `event` / `request` 三个键，只增 `span` 并把 `request` 精简。
- **回滚**：后端改动集中在 5 个文件 + 1 个新文件，`git revert` 即可；
  前端产物 `tools/audit/static/index.html` 与源码同提交，回滚是原子的。
  旧前端在新后端上仍可用（它只读 `request` 行的字段，精简后仍齐全）；
  新前端在旧后端上不可用（没有 `/trajectory`），所以**后端先合、前端后合**。
- **风险**：步骤级事件增加了事件表写入量（一次轮次约 +2×工具数 + 若干文本增量）。
  事件表无保留策略（`docs/audit-platform.md:230`），长期运行需要人工归档——本任务不引入
  自动清理，但要在文档里写清增长速度。

## 11. 未实机验证

- 真实 MCBE 客户端流量下的步骤级事件时序与 UI 实时表现。
- `time_to_first_chunk` 在非 DeepSeek provider 上是否稳定存在。
- 大轮次（46 spans / 31 工具）下的浏览器端渲染性能。

## 12. 实现后的契约修订（以代码为准）

实现过程中与子代理核对真实数据后，对 §3/§4 做了以下修订；`types.ts` 与后端已同步。

- **`server_time`**：`/api/sessions/{p}/{c}` 与 `/api/requests/{id}/trajectory` 都带服务端
  `time.time()`。运行中步骤在 `actual` 投影下的真实右端、轮内空档是否算空闲等待，都靠它；
  前端不用浏览器时钟。SSE 帧的 `created_at` 继续推进它（只前进）。
- **model 步骤带真实请求/响应属性**：`tools` ← `gen_ai.tool.definitions`、
  `request_params` ← `model_request_parameters`、`input_messages` ← `gen_ai.input.messages`、
  `output_messages` ← `gen_ai.output.messages`、`system_instructions` ←
  `gen_ai.system_instructions`；属性缺失即省略。限长按字段（字符串 >4000 字符、数组 >50 项），
  不切序列化 JSON。**动机**：inspector 原本只能显示硬编码的 `tool_choice: "auto"` /
  `stream: true` / `arguments: "{}"`，那是编造数据。
- **`SpanDelta` 增加 `scope` 与 `call_id`**：httpx span 的 `operation` 为 `null`，前端靠
  `scope` 判定 `sub` 行；`call_id` 是把 span 增量并回 `step.tool_started` 产生的运行中行的
  唯一连接键（那些行还没有 `span_id`）。
- **`SessionSummary.running_count`**：会话聚合增加运行中轮次数（顶栏运行中数量与卡片徽标）。
- **`sub` 行挂在最近的 tool 或 model 祖先上**（§3 只写了 tool）：真实库里 96 条 httpx span
  有 83 条父级是 `chat` span，按字面实现会丢掉它们。
- **think / answer 的时钟**：assistant 消息数与 `chat` span 数相等时按序对齐，think 取 span
  起点、answer 取末个 `chat` span 终点，`t1 = t0` 不伪造耗时；对不齐才回落到轮次
  `started_at`。因此 think 的 `t1` 只有「本轮仍在运行」时才是 `null`。
- **`turn_count` 恒为 1**（单请求 trajectory），前端按会话重新编号。
- **无 span 的 tool part**：请求 `running` 时 `status = "running"`、`t1 = null`。
- **排队中从未开始就被取消的轮次**：`AgentApplication._forget_task` 补记 `CANCELLED` 终态。
  协程体一行都没跑时 `_run` 的 `except` / `finally` 都进不去，审计会永远停在 `running`；
  所有取消路径（`stop` / `cancel_player` / `cancel_connection` / shutdown）都经过这里。
- **事件表 `record_event` 仍对整个 payload 截断到 20k**（未改）：step 事件已在
  `observability._step_payload` 按字段限长规避，但通用隐患仍在，属后续任务。

## 13. 质量检查后的修正（trellis-check）

- **span 不得覆盖宿主的语义错误码**（`store.upsert_request`）：终态行上已有 `error_code` 时，
  `error_code` / `error_message` 不再被后到的根 span 改写。判定只看**已落库**的那一行，
  否则同一次 upsert 里先写 `status=error` 会把自己后面的 `error_message` 挡掉。
  `span_mapping._semantic_error_code` 把 `CancelledError` / `TimeoutError` /
  `UsageLimitExceeded` 映射到 `CANCELLED` / `TIMEOUT` / `USAGE_LIMIT`，让「只有 span 报错」
  的情况与宿主用同一套词汇。
- **终态登记改成「已记录」语义**（`application.py`）：`_finished_runs` + `_run` 内的
  `finish()` 包装，`_forget_task` 在没有终态时补 `CANCELLED`。覆盖「从未开始就被取消」与
  「取消处理里再被取消」两种情况（旧方案按「是否开始过」判定，漏了后者）。
- **终态事件标记放在 emit 之后**：stop 落在「审计已 ok、事件还没发」的窗口时，取消处理仍会
  补终态，玩家不会被晾在没有收尾的流里。
- **前端合并**：`applySpan` 对 `chat` span 优先命中 `model` 行（think 与 model 共用
  `span_id`）；`mergeAuthoritativeSteps` 在轮次非终态时保留所有本地行、终态才按后端裁剪，
  `turns/loaded` 按轮次合并而不是整份替换（刷新 / 重连不再丢运行中轮次的本地行）；
  `sortSteps` 同 `t0` 同 kind 时按后端 `n` 排序。
- **`LedgerRow` / `TurnHeader` 加 `React.memo`**：store 的结构共享此前没有兑现点。
- **概览条 equal 投影**：`gap = min(EQUAL_GAP, 0.5 / n)`，≥51 轮不再出现零宽 / 负宽。
- **inspector 响应 tab**：span 没有 `gen_ai.output.messages` 时不再顶着这个标题编一份，
  改为标注「该 span 没有这个属性」并把推断内容标为推断；文本兜底只取本次调用窗口内的 answer。
- **顶栏运行中数量**改用 `/api/stats`（全局），不再累加当前页会话。
- **`_span_delta` 旧事件回查**补 `scope` / `call_id`，重连重放旧帧时形状与新帧一致。
