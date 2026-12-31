# 按一次模型调用核对上下文

[需求与验收](prd.md) · [实施清单](implement.md)

## 1. 阅读路径

参考 deepseek-harness 的 `packages/client/ui-trajectory`：短行表达顺序，右侧查看单条记录，按模型请求复核输入输出。保留现有会话栏、三条时间泳道、视图切换和键盘操作。以下示例用虚构会话说明交互。

```text
第 12 轮 · 继续确认玩家位置
玩家          继续
上下文注入    系统提醒 · 上一轮定位请求被中断，请重新查询
模型          请求 1 / 2                               2.1s
  工具        get_player_snapshot → 98, 74, -120
上下文注入    运行时反馈 · 上次脚本出现执行异常
上下文注入    预算提醒 · 请优先验证并收尾
模型          请求 2 / 2                               3.8s
回答          你现在的坐标是 98, 74, -120。
```

- 注入行在关联模型前，保留原片段顺序，不占新的时间泳道，不把即时注入画成有耗时的任务。角色列要放得下五个汉字。青蓝色标识来源，状态另用文字表达。脚本发生故障和模型收到故障反馈是两个事件，分别落在发生轮和消费轮。
- 点「运行时反馈」：详情展示已知的来源、数据/指令、作用范围、请求及正文；原始内容按记录查看。点「查看模型上下文」展开并短暂强调目标片段，优先于自动定位回答。返回「对话轨迹」恢复原选中项；「定位到对话轨迹」仍定位所选模型。窄屏进入上下文时收起抽屉。

```text
第 12 轮 ▾    模型请求 2 / 2 ▾     [完整上下文] [与上次对比]
▸ 系统指令 · 3                          展开后：
                                         ▸ Agent 基础指令    2076 字符
                                         ▸ 系统指令 2         333 字符
                                         ▸ 工作目录 · 动态    121 字符
▸ 工具定义 · 24
▸ 历史消息 · 16
本轮输入
  玩家          继续
  ▸ 工具调用    get_player_snapshot
  ▸ 工具结果    get_player_snapshot
  上下文注入    运行时反馈 · …
  上下文注入    预算提醒 · …
本次模型输出
  ▸ 思考
  回答          你现在的坐标是 98, 74, -120。
```

优先用现有样式变量、细分隔线和折叠控件。以角色与正文为主，消息/片段序号及原始 `role/type` 为辅；长工具参数、定义和历史按需展开。示例只表现结构，各次请求仅展示实际可见的内容，不把上次的 request 级提醒复制到下一次。

## 2. 证据从哪里来

```text
Agent 组装 → typed Part 或能力直接修改本次请求 → 适配器准备消息 → chat span
     ↓                ↓                                          ↓
   既有事件      最小来源信息                          实际可见输入、指令、输出
     └────────── 同一轮内核对来源与位置，按 chat span 隔离 ──────────┘
              ↙ 轨迹行          ↓ 上下文行          ↘ 详情
```

轮次由 `request_id` 标识，模型调用由轮次内的 `span_id` 标识；`message`、`part` 是该次原始数组中从 0 起的下标，界面从 1 显示。压缩模型调用单列。禁止按相邻时间、玩家名、相同正文或请求总数猜配。

### 2.1 分类与归属

依据仓库固定的 Pydantic AI 2.84.0 / Harness 1.0.0，参照上游 `docs/capabilities/custom.md` 的 typed part 约定。辨认能力记录用类型与可信来源；`capability_id` 只用于区分实例，可能缺失。渲染后的 `user`/`system` 是通道，不代表作者。应用侧保持原始权限，审计只读。

| 证据 | 展示决策 |
|---|---|
| `UserPromptPart`、`step.steered` | 玩家首句、补充。即便正文完整模仿标签也不提升身份。 |
| `ReminderPart`、`RunBudget.reminder` | 上下文注入 · 系统提醒或预算提醒。两者在同一块时保留一份原文，并标出可核实的类型。 |
| `GeneratedReminderPart`、`ScriptFaultPart` | 上下文注入 · 生成式提醒或运行时反馈，性质为数据。适配器附加的说明和数据需区分，不把说明重复当成一次反馈。 |
| 其他有结构化依据的指令或数据能力 | 用可核实的指令更新、环境信息或其他注入；不预造采集器。 |
| `gen_ai.system_instructions` | 常驻指令分段；不因 `dynamic` 为真就生成注入行。 |
| 工具返回、压缩、重试、历史中断标记 | 保留各自含义，不能吞进玩家或注入。 |

`services/agent/application.py:730` 的 `step.reminder` 是组装预览，不证明已进入模型输入。`EnqueuedMessagesEvent` 表示已进入运行历史，并非最终模型请求；`services/agent/agent_core.py:262` 的脚本反馈直接替换尾消息，不经过 enqueue。要覆盖这两条路径。复用现有审计回调与 `events`/span，优先在仍持有类型的边界捕获最小来源，在该请求准备后的可见片段上核对。只保存必要的标识、类型和位置，不在新事件复制正文、故障栈、密钥或 MCP URL。未送达、取消或无法唯一定位的事件不能升级为确认输入。审计失败不得改变运行结果。

`services/agent/audit_context.py` 在本地审计启用时为每轮创建一个 `AuditContext`。它在 `prepare_model_request` 保存带类型的消息引用，在 `wrap_model_request` 结束时核对适配后的消息。2.84.0 渲染时会沿用原件或所属请求的 `timestamp` 对象。只按同一对象关联，值相同或多个候选共用一个对象时不猜配。`record_id` 只在轮内区分重放和再次注入。升级框架时用 `tests/test_audit_context.py` 验证这条关联是否仍然成立。

`mcbe.context` 事件留在本次 `chat` span 中。`positions` 记录普通输入文本片段数、首个本轮片段及每组的起止位置、类型、范围和是否新增。不可见片段参与计数，不参与显示。`tools/audit/context_semantics.py` 按同一份实录还原消息与片段下标，数量不符或区间冲突时放弃标注。成功运行的根记录若混有多种作者，`mcbe.player_parts` 仅保留文本计数及玩家下标，用来排除重试等框架内容。事件不复制正文。

旧库不迁移。可靠的系统通道上下文和已有结构化事件继续可查；无法证实的 `user` 标签保留原角色，不依赖正则冒充注入。标签剥离仅作已确认内容的摘要。`visible:false` 只在请求实录标不可见。已确认的注入通过同一分类结果从玩家拼接路径排除；按本轮新增片段识别，不能全局按字符串去重。

### 2.2 跨层契约

保留 `GET /api/requests/{request_id}/context/{span_id}` 的 `values`、`missing`、`changes` 和 `previous`。原始 `value` 不改写。约定以下增量字段，未采集的可选信息不强填：

- `values.instructions[i].instruction?: {source?: {kind: string, id?: string} | null, name?: string | null, dynamic?: boolean}`。来自 `pydantic_ai.instructions`，数组长度及位置可靠才对齐。`agent` → Agent 基础指令，`capability/announce_working_directory` → 工作目录；具名来源优先，未具名不靠顺序推断技能目录。
- `values.messages[i].injection?: Injection` 标注已确认的注入。对已核实的压缩摘要、重试提示或框架说明，用 `semantic` 标明原意。另有顶层 `turn_start?: number`（可确认时的首条本轮消息下标）。无可靠分界则按原序展示输入，不武断折掉玩家消息。
- `Injection = {message: number, part: number, end_part?: number, label: string, source?: string, nature?: '指令' | '数据', scope?: string}`，`end_part` 是同一消息内的末片段下标（含尾）。例如脚本反馈的说明、开始标签、数据和结束标签共享同一标注，只呈现一条反馈，原始片段仍可核对。`label` 为中文子类型，`scope` 为可读范围。轨迹沿用 `kind: 'remind'` 及既有 ID 兼容深链，展示名统一为「上下文注入」，增加 `step.injection?: Injection`。按位置回跳；保留已有 `span_id`。
- `?format=inspector` 保持原始实录，附 `injections?: Injection[]`、`semantics?: {message: number, part: number, semantic: string}[]` 和 `instruction_meta?: (InstructionMeta | null)[]`（`InstructionMeta` 同 `instruction`），由后端提供与上下文一致的标注，避免详情再猜角色。
- `output?: ContextPart[]` 来自选中 span 的 `gen_ai.output.messages`，`missing.output` 表达缺失或截断。单独读取，绝不放入输入差异循环。输出按原顺序区分思考、工具调用、文本；不得以轮次总回答、下一次输入或原始工具回执代替。输出或输入单侧缺失不挡另一侧。

### 2.3 导航与实时更新

`App.tsx` 传递明确目标，`Evidence.tsx` 选择请求。优先级：显式目标 > 用户手选 > 最新一轮末次主请求。无主请求时单独表明压缩或尚未采集。对比仅限同轮相邻主请求，按原角色和内容比对，单独的标注变化不产生差异。变化区段只在类型、调用 ID 和语义来源匹配时配成替换，以免把移除提醒和新增玩家补充配成一对。切到不支持对比的请求暂时显示完整上下文。

每次选择绑定到轮次和 span，过期结果不覆盖新选择。终态或重连使当前记录失效时按需刷新；同一 span 的结束也要处理。仅在增量可靠关联时显示流式正文，否则显示生成状态。手动查看旧请求不跳走，完成后一次呈现输出。原始数据过大沿用现有截断和细节加载机制，全局 SSE 不广播注入正文。

## 3. 回退与约束

保留原表、原始 span 和 `?format=ledger` 的轻量语义，不改历史 JSONL。若新投影异常，可回退审计解析与配套前端单文件，原始记录仍可查。前后端一起发布，文档随同更新。最大风险是适配器渲染后丢失来源：先用离线模型核对真实位置和多次请求，再确定采集点；不能用放宽信任边界换取更多命中。
