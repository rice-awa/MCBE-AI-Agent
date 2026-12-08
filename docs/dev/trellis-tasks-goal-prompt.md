# 目标：按固定顺序完成当前全部 Trellis 待办任务

## 提示词正文

你现在的唯一目标是：按下方固定顺序实现 `.trellis/tasks/` 中剩余的 5 个任务，每个任务严格遵循其 `prd.md`、`design.md`、`implement.md`，按批次提交，直到满足「完成定义」。不要只给计划，不要跳步，不要提前做 smoke。持续自主执行；只有遇到真实外部阻塞才停下并说明。

工作目录：`/home/riceawa/Desktop/code/MCBE-AI-Agent`。所有路径相对仓库根目录。

### 固定执行顺序（不可调整）

1. `12-06-system-remind-channel` — 统一 system_remind 上下文注入通道
2. `12-06-agent-error-feedback` — 让 Agent 看见错误反馈（依赖任务 1）
3. `12-08-mid-turn-steering` — 回合中途消息 steering / queue
4. `12-09-ai-broadcast` — AI 消息广播（全服 / 指定玩家）
5. `12-06-baseline-feature-diff` — 与重构前基线比对功能差异（**最后做，纯文档**）

任务 1 是任务 2 的前置；任务 3 与任务 4 都改 `services/gateway/` 与 sink 契约，任务 4 必须在任务 3 完成后基于其最终 `EventSink.reset()` 契约实现。任务 5 只读代码与历史，不改行为。

### 通用铁律

- 开工前先读该任务的 `prd.md`、`design.md`、`implement.md`。设计文档与现有代码冲突时：以代码事实为准修正实现细节，以 `prd.md` 验收项为准修正目标；把偏差写进交付说明，不静默改需求。
- 遵守 `CLAUDE.md`：单一线协议 MCBEWS/2；Agent 不导入 SDK DTO / DDUI / 分片逻辑；钩子非阻塞；Pydantic 模型 `extra="forbid"`；不写兼容层；不手写 `commandLine` 分片。
- 只跑离线验证：`pytest`、`python cli.py info`、`FunctionModel`。**本阶段不做真实 MCBE smoke，不请求付费 API，不启动模拟器。** 所有 `implement.md` 中标注「实机 smoke」的批次整体跳过，对应验收项在收尾时标 `未实机验证` 并写明原因。
- 分支：从最新 `dev` 创建集成分支 `feature/trellis-batch`（任务文档中写 `master` 的以仓库分支策略为准，统一基于 `dev`）。每批一个 Conventional Commit；不 push、不 tag、不开 PR。任务 5 的文档提交也放在同一分支。
- 每批提交前必须：该批列出的测试通过、`git diff` 无无关文件、不提交 `config.json` / `.env` / `data/` 运行产物。`config.example.json` 的示例配置必须同步。
- 每完成一个任务，把该任务 `task.json` 的 `status` 更新为 `completed`（或仓库约定状态）并随该任务最后一批提交；不要移动或归档任务目录。
- 测试用离线 `FunctionModel`，不触网。新增测试文件按各任务 `implement.md` 指定路径；不要为了让测试变绿而削弱断言或改产品语义。
- 依赖版本已锁定：`pydantic-ai==2.77.0`、`pydantic-ai-harness==0.77.0`。若所需 API 在 venv 中不存在，先查证真实 API 再实现，不得臆造；确实无法实现时停止并报告。

### 任务 1：统一 system_remind 上下文注入通道

批次：模型与纯函数 → harness 接线 → 审计 → durable 语义 → 文档收尾。每批按 `implement.md` 验证。

验收条件：

- [ ] 存在单一注入入口 `services/agent/reminders.py`，接受条目列表并生成 `<system_remind>` 文本；`build_agent` 通过 `SystemReminders(dynamic_reminders=[...])` 接入，不手插 `SystemPromptPart`、不改 `instructions`。
- [ ] 支持 `volatile` / `durable`：volatile 只出现在本次 model request，绝不写入 JSONL；durable 走 `turn` 行独立字段并在 `load()` 重放，不使用 `Reminder(scope='conversation')`。
- [ ] 有字符/token 预算、按 key 去重（高 priority / 同 priority 取最新）、超限按优先级截断。
- [ ] 审计写入 `step.reminder`（keys / chars / injected / preview），审计关闭时 no-op。
- [ ] `ReminderPart` / `GeneratedReminderPart` 不进入 `RunOutcome.messages` 与 JSONL；`trim_history_with_model` 的 `reserve_text` 只并入 budget，不改变裁剪结果。
- [ ] `compaction.enabled=false` 或未注入时，现有行为与测试逐字节一致；全量 `pytest -q` 通过。
- [ ] 文档更新（`docs/dev/NEXT.md`、`CLAUDE.md`、`docs/dev/development.md`）。

提交批次示例：`feat(reminders): 注入模型与纯函数`、`feat(reminders): 接入 harness 注入`、`feat(reminders): 注入审计`、`feat(reminders): durable 提醒持久化`、`docs(reminders): 更新开发文档`。

### 任务 2：让 Agent 看见错误反馈

前置：任务 1 已合入当前分支。批次：终态缓存 → 注入接线 → 审计与文档。

验收条件：

- [ ] 上一轮失败/取消后，下一轮模型请求的 `<system_remind>` 包含该错误摘要；成功轮次不注入。
- [ ] 提醒只注入紧接的下一轮一次（consumed 语义），不写 JSONL、不计入轮次。
- [ ] 保留范围明确：至少同连接内有效；跨连接 / 重启策略由实现决定并在文档写明（默认可丢，但必须写明）。
- [ ] 审计可见来源终态；现有测试契约不破，全量 `pytest -q` 通过。
- [ ] `docs/dev/NEXT.md`、`CLAUDE.md`、`docs/dev/development.md` 更新；未实机验证项标注。

提交批次示例：`feat(agent): 缓存上一轮终态`、`feat(agent): 注入错误反馈提醒`、`docs(agent): 记录错误反馈保留范围`。

### 任务 3：回合中途消息（steering / queue）

批次：配置与依赖确认 → 注入核心 → 接入 `AgentApplication` → 提示词与文档。跳过实机 smoke 批次。

验收条件：

- [ ] `agent.mid_turn = {"mode": "steer"|"queue", "notify_in_game": bool}` 默认 `steer/true`；非法 mode 启动失败并指出字段；`python cli.py info` 显示 `mid_turn` 模式。
- [ ] steer：工具执行中提交的第二条消息出现在同一 run 的下一次 model request；最后一条回复流式期间提交的消息触发一次额外请求并进入 `new_messages()`。
- [ ] steer 不创建新 task、不改变 `response_id`、不递增 generation；`submit` 返回 `accepted=True, reason="STEERED"`。
- [ ] queue：第二条消息不进入第一轮历史，第一轮结束后作为独立轮次执行（独立 `response_id` 与 JSONL `turn`）。
- [ ] 同一玩家仍串行；`max_pending_per_player` 满时返回 `BUSY`；`#stop` / 断线后残留 steer 消息丢弃，不自动续跑；正常完成/失败后的未送达消息重新入队为下一轮。
- [ ] 审计 `step.steered`（enqueue_id、字符数）；`prompts/system.md` 说明中途消息是修正/补充；`TextDelivery.reset()` 实现并有测试。
- [ ] 全量 `pytest -q` 通过；未实机验证项标注。

提交批次示例：`feat(steering): 配置与依赖接线`、`feat(steering): SteerInbox 与 capability`、`feat(steering): 接入 AgentApplication`、`docs(steering): 更新提示词与配置文档`。

### 任务 4：AI 消息广播（全服 / 指定玩家）

前置：任务 3 完成，复用其 `EventSink.reset()` 契约。批次：配置与命令树 → 广播核心 → 接入两条聊天路径与管理命令 → CLI 与文档。跳过实机 smoke 批次。

验收条件：

- [ ] `auth.admins`（去空白、拒绝空项、casefold 去重）与 `storage.broadcast_file`（默认 `data/broadcast.json`）生效；空白管理员项启动失败并指出字段。
- [ ] 广播状态 `{"all": bool, "players": [...]}`，玩家名 casefold 匹配、保留输入大小写；临时文件 + `os.replace` 原子持久化；损坏时回落默认关闭并 warning，不阻止启动；写失败命令报错并回滚内存。
- [ ] 仅在成功轮次（`RunCompleted` 且 JSONL 已提交）后向 `@a` 发两条 tellraw：`【AI广播】<玩家> 问：<原始提问>`（`minecraft.info_color`）与 `【AI广播】AI 答：<完整回答>`（`minecraft.agent_color`）；失败/超时/取消/会话写入失败不广播；思考、工具状态、流式增量不广播。
- [ ] 提问是剥离聊天前缀 / `@ai` 后真正提交给模型的内容；长文本交 SDK 分片；广播 best-effort，异常不影响请求者回答、JSONL 与终态。
- [ ] `#广播` / `#broadcast` 命令树节点与 `broadcast` command type 生效；支持 `状态`、`全服 on|off`、`玩家 <名字> on|off`、`列表`、`重置`；非法参数只回用法，不改状态；非管理员回「无权限」；未登录沿用「请先登录」；`帮助` 含 `#广播`。
- [ ] 游戏内聊天与 DDUI 两条路径使用同一策略与同一 `BroadcastSink` 包装；`reset()` 转发 inner。
- [ ] 日志 `broadcast_sent` / `broadcast_failed` / `broadcast_state_write_failed`；`python cli.py info` 打印管理员、状态文件与当前状态。
- [ ] 全量 `pytest -q` 通过；未实机验证项标注。

提交批次示例：`feat(broadcast): 配置与命令树`、`feat(broadcast): 广播状态与 sink`、`feat(broadcast): 接入聊天路径与管理命令`、`docs(broadcast): 更新 CLI 与使用文档`。

### 任务 5：与重构前基线比对功能差异（最后执行，纯文档）

要求：从 git 历史（重构起点之前）与旧文档还原基线功能清单，逐项标注 `保留` / `保留但行为变化` / `删除`，覆盖命令、会话、工具、认证、审计、配置六个维度。不修改代码行为，不写兼容层。

验收条件：

- [ ] 产出 `docs/dev/migration-from-pre-refactor.md`，六大维度逐项标注；每个「删除」写明替代方案或「无替代」；每个「行为变化」写明新旧差异。
- [ ] 附「升级须知」清单：旧 `tokens.json` 需重新 `#登录`、旧配置字段被拒绝、旧 Addon 不兼容等。
- [ ] 比对依据可追溯（引用 commit SHA / 旧文档路径），不臆造。
- [ ] `docs/dev/NEXT.md` 移出该项；`CHANGELOG.md` 登记。
- [ ] 不修改任何运行时代码；`pytest -q` 保持通过（纯文档改动不影响）。

提交批次示例：`docs(migration): 产出重构前基线差异记录`、`docs(migration): 登记 NEXT 与 CHANGELOG`。

### 完成定义（DoD）

1. 5 个任务全部按顺序完成，每个任务的验收条件逐条有结论：`PASS` 或 `未实机验证（附原因）`；不得留空。
2. 每个任务至少 2 个批次提交，提交信息符合 Conventional Commits，`git diff` 无无关文件。
3. 最终全量 `pytest -q` 通过；`python cli.py info` 能正常启动并显示新增配置。
4. 收尾交付一份简报：按任务列出 commit SHA、通过的测试、验收项状态、明确标注的未实机验证项；不要 git push / tag / 开 PR。
5. 任务 5 的差异文档最后产出；在此之前不得提前写它。

### 停止条件

- 依赖缺失或 API 与文档不符且无法在仓库内解决（例如 harness API 不存在）：停止该任务，保留已完成批次，报告具体缺失与最小复现。
- 需要真实 MCBE、付费 API 或人工操作才能继续：标记 `未实机验证` 并继续其他可离线完成的批次，不要伪造通过。
- 出现必须改需求才能继续的冲突：停止并列出冲突点与建议，不擅自扩大范围。
