# 上下文自动压缩（摘要式 compaction）

## Goal

让长会话不再"悄悄丢历史"：当历史超出 prompt 预算时，优先用 LLM 把最旧的整轮**摘要**成一条
紧凑记录保留在上下文里，而不是像现在这样直接丢弃；摘要失败时降级为现有确定性裁剪，并在
游戏内提示玩家。行为对齐 Claude Code 等主流 harness 的 auto-compact：接近窗口上限时触发、
保留最近若干轮原文、更早的内容折叠成摘要，且摘要落盘可复用。

玩家侧价值：长对话里 AI 仍记得早期定下的规则、坐标、结论，而不是在第 21 轮之后突然失忆；
同时不增加失败率——压缩失败不影响本轮回答。

## Background（已核实事实）

| 事实 | 证据 |
|------|------|
| 当前只有确定性整轮裁剪，**没有摘要** | `services/agent/context.py:158-175`（`trim_history`）、`:178-191`（`bound_turns`）、`:221-268`（`trim_history_with_model`）；`services/agent/application.py:10-11` 明写"不做自动摘要" |
| 每轮执行顺序：载入全量 → `bound_turns(max_history_turns)` → `trim_history_with_model(预算)` → `run_agent` | `services/agent/application.py:258-282` |
| 预算 = `context_window - context_output_reserve_tokens - estimate(instructions)` | `services/agent/context.py:87-92`；默认值 `config/settings.py:294-295`、`config.example.json:53-54`（20 轮 / 1024 token） |
| token 先按字符估算（ASCII 4 字符/token，非 ASCII 1 字符/token），模型实现 `count_tokens` 时再校准一次，失败静默退回估算 | `services/agent/context.py:31-52`、`:199-268` |
| 裁剪保证整轮边界、工具调用/结果不拆散、不以孤立 `ToolReturnPart` 开头、预算不足也保留最新一轮 | `services/agent/context.py:100-155` |
| **最新一轮自身超预算时不拆轮**，请求原样发出由 provider 报错——当前唯一无兜底的溢出路径 | `services/agent/context.py:138-155` |
| JSONL 只追加成功轮次；失败/超时/取消不写历史 | `services/agent/history.py:208-255`（`append_turn`）、`services/agent/application.py:10` |
| JSONL 格式版本固定为 1；`load()` 逐行校验 `kind=="turn"` 且 `messages` 是 list，损坏行跳过 | `services/agent/history.py:41`、`:306-339` |
| `list()` / `recent_turns()` 都以"行里有 `messages` 数组"为计数/筛选条件 | `services/agent/history.py:359-362`、`:415-421` |
| `remove_turn(run_id)` 用于回滚"已写盘但被取消"的轮次，只删最后一条匹配行 | `services/agent/history.py:257-304` |
| 运行在每玩家锁内串行执行；取消有 generation token 与 `#stop` 两条路径 | `services/agent/application.py:244-252`、`services/agent/agent_core.py:428-432` |
| 压缩点在 `run_agent` **之前**，拿不到 `run_agent` 的 `audit` 回调；但 `response_id` 已在 `submit` 时建好请求行 | `services/agent/application.py:177-184`、`:258-282` |
| 审计步骤事件通道：`record_step_event` / `step_event_recorder`；`event_frame` 对非 `step.text` 一律走 `frame["step"]` | `config/observability.py:279-311`；`tools/audit/server.py:215-250` |
| 轨迹 `StepKind` 是封闭 union，`format.ts` 用 `Record<StepKind, string>` 做标签表 | `tools/audit/web/src/types.ts:9`、`tools/audit/trajectory.py:42-51`、`tools/audit/web/src/format.ts:71` |
| 游戏内事件是封闭 union `TextDelta | ThinkingDelta | ToolStatus | RunCompleted | RunFailed`，由 `TextDelivery.handle` 分发 | `services/agent/events.py:45`、`services/gateway/delivery.py:127-140` |
| pydantic-ai 2.77 内置 `CompactionPart`（应用写的摘要放在 `ModelRequest` 里，各 provider 以 `<pyai:conversation_summary>` 用户口吻发送），`Model.request` 是 async、默认纯文本无工具 | `pydantic_ai/messages.py:4241`、`pydantic_ai/models/__init__.py:1632` |
| `pydantic-ai-harness` 未被安装，`requirements.txt` 明确写"Core only; the Harness is intentionally not installed"；兼容版本为 `0.77.0`（pin `pydantic-ai-slim==2.77.0`） | `requirements.txt:7-8`；PyPI 元数据 |

## Requirements

### R1 触发与保留
- 压缩开关 `agent.compaction.enabled`（默认 `true`）。
- 触发是**惰性**的：仅当载入的历史（含已有摘要）估算 token 超过预算时触发；未超预算时零额外
  LLM 调用，行为与现状一致。
- 压缩时保留最近 `agent.max_history_turns` 轮**原文**，更早的整轮进入摘要。
- 摘要在尾部轮次之前；若摘要 + 尾部轮次仍超预算，继续丢弃尾部最旧的整轮（至少保留最新一轮）。
- 复用 `context.py` 的三条保证：整轮边界、工具配对不拆散、不以孤立 `ToolReturnPart` 开头。

### R2 摘要内容
- 摘要覆盖被替换轮次的：玩家明确要求与约束、已确认事实/坐标/数值、已执行命令与结果、
  未完成事项；不得编造未出现的内容。
- 增量摘要：已有摘要 + 本次新折叠的轮次 → 新摘要；摘要长度上限
  `agent.compaction.summary_max_tokens`（按现有 `_estimate_text` 估算），超限截断。
- 摘要载体使用 core 的 `CompactionPart`，放在 `ModelRequest` 里传给
  `agent.run_stream_events(message_history=...)`；不新增自定义消息类型。

### R3 失败、取消与降级
- 摘要调用失败 / 超时 / 返回空 → 本轮**降级为现有确定性裁剪**（`trim_history_with_model`），
  本轮照常运行；压缩不得让一轮变成 `LLM_ERROR` / `TIMEOUT`。
- 压缩在每玩家锁内执行，`#stop` 与断线取消必须能中断压缩；被取消时不写摘要行、不改变历史。
- 游戏内通知（`agent.compaction.notify_in_game`，默认 `true`）：
  - 开始压缩：`会话已自动开始压缩`
  - 失败降级：`会话压缩失败，本轮已回退为普通裁剪`
  - 提示走新的 `Notice` 事件 → `TextDelivery` 灰色 tellraw，**不得**混入答案流。

### R4 存储与 resume
- 压缩**不得改写或删除** JSONL 里已有的 `turn` 行；磁盘始终是完整记录。
- 压缩结果以新行类型追加到同一会话文件：
  `{"kind":"summary","version":1,"run_id","timestamp","messages":[…],"kept_messages":K,
  "covered_turns":N,"provider","model","usage"}`。
  `messages` 是压缩后历史的前缀（摘要消息，含 harness 的 `CompactionPart` 元数据），
  `kept_messages` 是摘要之后保留的原文消息条数，`covered_turns` 是累计被摘要覆盖的轮次数。
- `load()` 应用**最后一条** summary 行：`messages + 全部 turn 消息的末 K 条`（K =
  `kept_messages`，不足则全取），并剥掉前导孤立的 `ToolReturnPart`。turn 行本身不删不改。
- 只存摘要前缀 + K 条保留数，不复制保留的原文消息，避免 JSONL 随压缩次数线性膨胀。
- `list()` / `recent_turns()` 的轮次计数不变（摘要行没有 `messages` 数组，天然不计入）。
- 落盘后 `resume <数字>` 与进程重启复用已有摘要，不重复为同一批轮次付费摘要。
- 摘要行只在成功后写入；失败 / 超时 / 被取消不写任何行。

### R5 审计（用户明确要求：审计里也要包含）
- 产生点：`AgentApplication._run` 直接调用 `record_step_event(response_id, type, payload)`。
- 事件：
  - `step.compaction_started`：`{request_id, t0, from_turn, to_turn, kept_turns, provider, model}`
  - `step.compaction_finished`：`{..., t1, duration_ms, summary_chars, usage, ok: true}`
  - `step.compaction_failed`：`{..., code, message, fallback: "trim"}`
- 轨迹后端新增 `compact` 步骤（`KIND_PRIORITY` 内序号 7，id `${request_id}:compact:0`），由
  `build_trajectory` 读取该请求的 `step.compaction_*` 事件生成；`status` 取 `ok|error|running`。
- 前端只做**类型与标签**加法：`StepKind` 加 `"compact"`、`format.ts` 的 `STEP_LABEL` 加标签；
  账本行的具体渲染留给进行中的 `12-06-audit-trajectory-ui`（D8 已定）。
- 审计关闭（`audit_db: null`）时一律 no-op。

### R6 配置
```jsonc
"compaction": {
  "enabled": true,
  "notify_in_game": true,
  "summary_max_tokens": 1200,
  "timeout_seconds": 30.0,
  "provider": null          // null = 本轮使用的 provider 实例；可填任意实例名
}
```
- `max_history_turns` 语义改为"压缩时保留原文的尾部轮数"（D5），不再作为未超预算时的硬截断。
- 配置校验：未知字段失败并指出 JSON 路径；`provider` 指向不存在的实例时启动失败；
  `python cli.py info` 打印压缩开关与生效的 provider。
- `agent.compaction` 缺省时使用上述默认值（`enabled: true`）。

### R7 兼容
- 现有 Python 测试契约不破：`tests/test_agent_minimal.py` 的裁剪断言继续通过；`compaction.enabled=false`
  时行为与现状逐字节一致。
- 离线测试一律 `FunctionModel`，不请求真实付费 API。
- 分支 `feature/context-auto-compaction`，Conventional Commits，PR 目标 `dev`；本仓库不自动
  push / tag / 开 PR。

## Decisions

| ID | 决策 | 结论 |
|----|------|------|
| D1 | 触发时机 | **惰性**：仅当估算超预算、裁剪将丢弃整轮时触发；未触发零额外调用 |
| D2 | 摘要落盘 | **落盘**为 `kind:"summary"` 行（R4） |
| D3 | 摘要模型 | **默认本轮主模型**；`agent.compaction.provider` 可覆盖为任意实例 |
| D4 | 单轮自身超预算 | **不纳入**本任务，另开任务 |
| D5 | `max_history_turns` | 改为"压缩时保留原文的尾部轮数"，不再硬截断未超预算的历史 |
| D6 | 游戏内提示 | **要**：开始与失败降级各一句（R3） |
| D7 | 默认开关 | **默认开启** |
| D8 | 审计深度 | 后端事件 + 轨迹 `compact` 步骤行；前端渲染留给 `12-06-audit-trajectory-ui` |
| D9 | 实现路线 | **引入 `pydantic-ai-harness==0.77.0`**：`compact_now` 驱动 `FallbackCompaction([SummarizingCompaction, SlidingWindowCompaction])`；预压缩在 `run_agent` 之前完成 |

## Out of Scope

- 单轮自身超预算（最新一轮 + 摘要仍放不下）的兜底，例如截断超长工具结果（D4）。
- 跨会话记忆 / 长期知识库（压缩只作用于单个会话的 prompt）。
- 玩家手动触发压缩的游戏内命令（如 `AI 对话 compact`）。
- 账本行 `compact` 的视觉渲染（由 `12-06-audit-trajectory-ui` 负责；本任务只保证类型与标签可编译）。

## Acceptance Criteria

- [ ] AC1 构造超预算历史：送入模型的 prompt = 摘要 + 最近 `max_history_turns` 轮原文，工具调用/结果配对完整。
- [ ] AC2 未超预算时零额外 LLM 调用，`trim_history` 结果与现状逐字节一致。
- [ ] AC3 摘要失败 / 超时 / 被取消：本轮终态与现状一致（降级裁剪），不产生 `LLM_ERROR` / `TIMEOUT`；游戏内收到失败提示。
- [ ] AC4 压缩前后 JSONL 已有 `turn` 行逐字节不变；`AI 对话 list` 轮次计数不变；`load()` 正确跳过被摘要覆盖的轮次并插入摘要。
- [ ] AC5 第二次超预算时复用落盘摘要做增量摘要，不为同一批轮次重复调用。
- [ ] AC6 压缩开始/成功/失败在审计中可见（`step.compaction_*` + `compact` 轨迹行）；审计关闭时无副作用。
- [ ] AC7 `pytest` 全绿，含新增单测：触发边界、尾部轮数、摘要超限截断、增量摘要、取消、存储往返。
- [ ] AC8 `CLAUDE.md` / `README.md` / `docs/dev/development.md` 中"不做自动摘要"的表述同步更新。
- [ ] AC9 `pnpm typecheck` 通过（`compact` kind 的标签已补）。
- [ ] AC10 真实 MCBE 客户端未验证项如实标注「未实机验证」。

## Open Questions

无。全部决策已收敛（D1–D9 见上表），实现细节见 `design.md`，执行顺序见 `implement.md`。
