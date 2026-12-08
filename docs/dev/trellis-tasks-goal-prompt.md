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
- 验证分两层：
  - **离线（默认，占绝大多数）**：`pytest`、`python cli.py info`、`FunctionModel`。
  - **真实 provider（每个任务收尾按需做一次最小验证）**：从 `.env` 读取已配置的 API key，用最便宜的可用实例发一次最小真实请求，确认该任务改动的模型交互路径真实可用。**总预算 ≤ 8 次真实请求、单个任务 ≤ 2 次**；失败先重试一次，仍失败则按「未验证」记录，不反复消耗额度。验证前先 `python cli.py info` 确认实例与协议，验证后在简报记录实例名、协议与请求次数，**绝不记录或回显 key**。
  - **不做真实 MCBE smoke，不启动模拟器。** `implement.md` 中标注「实机 smoke」的批次整体跳过，对应验收项在收尾时标 `未实机验证` 并写明原因。
- 分支：从最新 `dev` 创建集成分支 `feature/trellis-batch`（任务文档中写 `master` 的以仓库分支策略为准，统一基于 `dev`）。每批一个 Conventional Commit；不 push、不 tag、不开 PR。任务 5 的文档提交也放在同一分支。
- 每批提交前必须：该批列出的测试通过、`git diff` 无无关文件、不提交 `config.json` / `.env` / `data/` 运行产物。`config.example.json` 的示例配置必须同步。
- 每完成一个任务，把该任务 `task.json` 的 `status` 更新为 `completed`（或仓库约定状态）并随该任务最后一批提交；不要移动或归档任务目录。
- 自动化测试一律用离线 `FunctionModel`，真实 provider 只用于上文约定的最小验证，不得写进测试套件；不得把 key 写入测试、日志、提交或 PR 描述。新增测试文件按各任务 `implement.md` 指定路径；不要为了让测试变绿而削弱断言或改产品语义。
- 依赖版本已锁定：`pydantic-ai==2.77.0`、`pydantic-ai-harness==0.77.0`。若所需 API 在 venv 中不存在，先查证真实 API 再实现，不得臆造；确实无法实现时停止并报告。

### 完成定义（DoD）

1. 5 个任务全部按顺序完成，每个任务的验收条件逐条有结论：`PASS` 或 `未实机验证（附原因）`；不得留空。
2. 每个任务至少 2 个批次提交，提交信息符合 Conventional Commits，`git diff` 无无关文件。
3. 最终全量 `pytest -q` 通过；`python cli.py info` 能正常启动并显示新增配置。
4. 每个任务至少完成一次真实 provider 最小验证（或写明无法验证的原因与缺失项）；简报按任务列出 commit SHA、通过的测试、验收项状态、真实验证使用的实例/协议/请求次数（不含 key）、明确标注的未实机验证项；不要 git push / tag / 开 PR。
5. 任务 5 的差异文档最后产出；在此之前不得提前写它。

### 停止条件

- 依赖缺失或 API 与文档不符且无法在仓库内解决（例如 harness API 不存在）：停止该任务，保留已完成批次，报告具体缺失与最小复现。
- 真实 provider 不可用（key 缺失、额度耗尽、网络不可达）：把该项标为「未验证（附原因）」，继续完成其他可离线验证的批次，不要让真实调用阻塞主体实现。
- 需要真实 MCBE 或人工操作才能继续：标记 `未实机验证` 并继续其他可离线完成的批次，不要伪造通过。
- 出现必须改需求才能继续的冲突：停止并列出冲突点与建议，不擅自扩大范围。
