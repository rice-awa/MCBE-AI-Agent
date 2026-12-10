# SAPI 动态 JS 执行：程序级需求与任务地图

## Goal

让模型按玩家请求生成 `@minecraft/server`（SAPI）代码，经 MCBEWS/2 下发到 addon，在当前世界执行。覆盖四块能力：一次性 JS 执行与事件订阅、多文件 TS 工作区、工作区导出为独立 addon、面向模型的 SAPI 查询与示例（Skill）。

这是实验性能力：默认关闭、仅管理员可用、开启时明确告知风险。设计基线见 `docs/mcbe-dynamic-js-eval.md`，实现参考 JaylyDev/interpreter（GPL-3.0，`timers.ts` 为 MIT）。

## 已确认决策（2026-12-11）

| 决策 | 结论 |
|---|---|
| 一期范围 | 执行器闭环：单文件 JS + 事件订阅 + 管理员门禁 + 审计；工作区/TS/导出/Skill 各自后续子任务 |
| 权限模型 | 仅管理员（`dev_mode` 或 `auth.admins`）+ `config.json` 显式开启；执行时 `grants` 由策略给足（`world_write`、`command`），不做逐次审批 |
| 部署形态 | 普通 MCBE 客户端托管世界（单人 / LAN）；无 BDS。BDS 作为后期扩展，不作为本期验收环境 |
| TS 工具链 | 宿主运行期依赖 Node + esbuild，`@minecraft/*` 标记 external |
| SAPI 查询 | 内置只读工具 + 本地 `@minecraft/server` d.ts 索引；**不恢复 MCP 运行时** |
| 导出模板 | 内置离线模板（从 Mojang `ts-starter` 固化），导出时不联网 |
| 工作区锁 | 世界级单写锁，记录持有人；断线或空闲超时自动释放，管理员可强制释放；读不阻塞 |
| 工作区目录 | `data/workspaces/<server_id>/`，默认单世界部署 |
| 订阅架构 | 静态注册表 + eval 只提供 handler body 为主路径；eval 内直接 `subscribe` 仅在实测可用时作为兼容模式 |
| 许可 | 复用 Jayly 代码，保留版权头与来源说明；仓库主体仍 AGPL-3.0-or-later |

## 设计基线索引

所有子任务以 `docs/mcbe-dynamic-js-eval.md` 为设计基线，实现时按主题查阅对应章节：

| 主题 | 文档位置 |
|---|---|
| 结论、背景、目标与非目标 | §0、§1 |
| 可行性事实、社区先例、被否决的做法 | §2.1、§2.2、§2.3 |
| 当前仓库基线、SDK 已提供能力、现有方法 | §3 |
| MCBEWS/2 协议（消息、id/method、分片、协商、limits、错误码、流） | §4 |
| 方法设计（`eval_*`、信封、错误映射） | §5 |
| Addon 实现（目录、manifest、guards、执行器、定时器、栈、裁剪、订阅、生命周期） | §6.1–§6.12 |
| Host 实现（调用层、工具、管理员门禁、流、异常、审计） | §7 |
| 长按钻石场景与方案取舍 | §8 |
| 传输、体积上限、server-net 二期 | §9 |
| 安全边界、威胁、准入规则、grants 分级 | §10 |
| watchdog、性能预算、背压、内存 | §11 |
| 落地清单与容易踩的坑 | §13 |
| 分阶段验证（P0–P9） | §14 |
| 待定决策（D1–D10） | §15 |

引用时以文档当前内容为准；本任务与文档冲突时，先在 PRD 中记录冲突并回填文档，不静默取舍。

## 对现有架构约束的显式变更

以下不是兼容层，而是本程序有意修改既有契约，必须同步更新 `CLAUDE.md` 与 `.trellis/spec/`：

| 旧约束 | 新约束 | 原因 |
|---|---|---|
| 有副作用 / 高权限能力（写世界、Shell、SubAgent、Code Mode）不得作为普通工具暴露 | `execute_js` 可作为工具暴露，但仅管理员、默认关闭、全量审计 | 需求明确要求模型生成代码并执行 |
| MCP 已删除，不提供兼容层 | 仍然不恢复 MCP；SAPI 查询用内置只读工具 | 已确认决策，避免重新引入 MCP 配置面 |
| 世界写入工具已删除 | eval 代码可通过 `world` / `dimension` 写世界，受 `world_write` grant 与管理员门禁约束 | 长按钻石等玩法需要写世界 |
| 仓库无文件工具 | 新增工作区文件工具（读/写/列表），仅管理员、仅 workspace 根目录内 | 多文件 TS 工作区需要 |
| 服务端不编译 TS | 宿主增加 esbuild 编译链路 | 多文件 TS 需求 |

## Requirements

### R1 执行器闭环（一期，子任务 1）

- manifest 增加 `script_eval` capability；未开启时能力可用性有明确探测结果。
- Addon 注册 `eval_ping` / `eval_execute` / `eval_subscribe` / `eval_unsubscribe` / `eval_registry` / `eval_cancel`。
- `eval_execute` 支持 `function`（默认，支持 `return` / `await`）与 `expr` 两种模式；注入 SAPI 模块对象、玩家、维度、`ctx` 辅助函数。
- 事件订阅采用静态注册表：`key` 幂等、上限 32、仅 `afterEvents`、回调吞异常、按 owner 清理。
- Host 新增 `DynamicCodeGateway` 契约与 `execute_js` 工具；非管理员在执行前被拒，不发送请求。
- 准入规则由共享规则文件驱动，Host 与 Addon 双端执行。
- 审计：每次请求记录玩家、代码 hash、grants、结果与原因。
- 首批实机实验（P0/P1）步骤与结论记录到文档；未实机验证的部分明确标注。

验收：见子任务 `12-11-dynamic-js-executor` 的 PRD。

### R2 多文件 TS 工作区（子任务 2）

- 模型可在世界级工作区内创建、读取、修改多个 `.ts` 文件；工具集接近 pydantic-ai 的文件读写能力。
- 世界级单写锁：加锁返回当前持有人；解锁显式释放；断线/超时自动释放；管理员可强制解锁。
- 编译：esbuild 将入口及依赖打包为单文件 JS（`@minecraft/*` external），交给 `eval_execute`。
- 编译失败返回结构化错误（文件、行号、消息），不执行运行时请求。

### R3 导出（子任务 3）

- 纯使用模式：把工作区打包为可直接放入 `behavior_packs` 的 addon 包（manifest、脚本、依赖声明）。
- 开发模式：生成可继续开发的 addon 工程，内置 `ts-starter` 结构。
- 两种模式都不联网拉取模板。
- 导出产物与运行时使用的代码来自同一编译结果，避免"能跑但导出失败"。

### R4 SAPI 查询与 Skill（子任务 4）

- 内置只读工具 `sapi_lookup` / `sapi_get_symbol`（名称待定），数据来自本地 d.ts 索引，包含签名、成员、枚举与示例。
- 模型提示中提供常用 SAPI 用法示例（事件、方块、实体、物品、命令）。
- 工具结果有体积上限，不把整份 d.ts 塞进上下文。

### R5 安全与审计（跨子任务）

- 默认关闭；开启时 `serve` 启动日志与 `python cli.py info` 明确显示风险。
- 仅管理员可触发；`dev_mode` 下所有玩家视为管理员（沿用现有 `is_admin` 语义）。
- 代码体积、执行时长、订阅数、日志条数、结果体积均有硬上限。
- 客户端世界没有可调的 watchdog 参数：死循环可能卡死或带走托管客户端；因此禁裸循环、限制 `ctx.repeat`，`server.properties` 调参只作为 BDS 后期扩展，不在本期承诺。
- 审计不写入模型密钥或完整凭据；代码副本按保留期处理。

### R6 配置与可观测（跨子任务）

- 新配置集中在 `agent.dynamic_js`，`extra="forbid"`；同步 `config.example.json`、Settings、相邻测试。
- `python cli.py info` 打印开关、上限与工具启用状态。
- 失败路径不静默降级：能力未就绪、未协商到 v2、未开 capability 都返回明确状态。

### R7 许可证与归属（跨子任务）

- 复制的 Jayly 代码保留原版权头；`timers.ts` 按其 MIT 声明引用来源。
- 新增 `NOTICE` 或等价文件，列出第三方来源与许可证。
- 仓库主体许可证保持 AGPL-3.0-or-later。

### R8 文档与契约（跨子任务）

- 更新 `CLAUDE.md`：工具清单、配置项、能力边界。
- 更新 `.trellis/spec/backend/` 与 `.trellis/spec/addon/` 中受影响条目。
- `docs/mcbe-dynamic-js-eval.md` 随实现回填实测结果，删除已被证伪的假设。

## Task map

| 子任务 | 交付物 | 依赖 | 状态 |
|---|---|---|---|
| 1 `dynamic-js-executor` | eval 执行器、订阅、Host 工具、管理员门禁、审计、P0 文档 | 无 | 规划中 |
| 2 `dynamic-js-workspace` | 文件工具、世界级锁、TS/esbuild 编译 | 1 | 待派生 |
| 3 `dynamic-js-export` | 纯使用 / 开发模式导出，内置模板 | 2 | 待派生 |
| 4 `dynamic-js-sapi-index` | 本地 d.ts 索引、查询工具、示例集 | 1（可与 2/3 并行） | 待派生 |

父任务只在子任务全部完成且跨子任务验收通过后归档；父任务本身不直接实现。

## Cross-child Acceptance

- [ ] 每个子任务都有离线测试（pytest / vitest），不依赖真实 LLM、Minecraft 世界或外部网络。
- [ ] P0/P1 在客户端托管世界执行并记录；BDS 行为单独标注"未在 BDS 验证"。
- [ ] `python cli.py info` 与 `config.example.json` 反映全部新配置。
- [ ] 非管理员路径在 Host 侧就被拒绝，且不产生协议请求。
- [ ] 关闭开关时，工具不出现在 Agent 工具列表，提示词不诱导模型尝试。
- [ ] 所有失败路径返回结构化状态，不使用静默回退或 v1 降级。
- [ ] 脚本生命周期有明确边界：世界未就绪不执行、`/reload` 后旧回调失效、玩家离开清理订阅；各子任务不得在模块顶层调用非 early-execution 的 world API。
- [ ] 许可证声明与来源链接存在且准确。

## Non-goals

- 不做物理隔离沙箱；不支持任意 npm 包。
- 不面向 Marketplace 发布。
- 一期不支持多世界并发命名空间（按 `server_id` 预留）。
- 不恢复 MCP 运行时。
- 不做 BDS 专属能力适配（`server-net`、`server.properties` watchdog 调参）；只保留契约不变的后期扩展点。
- 不提供命令行外的非管理员触发方式。

## Risks / Open Questions

| 项 | 影响 | 处理 |
|---|---|---|
| `script_eval` 在客户端托管世界（单人 / LAN）的实际行为未实测 | 整个能力可能不可用 | 子任务 1 的 P0 探针先在目标环境做；失败则任务降级为设计结论 |
| eval 内直接订阅事件是否可用 | 影响订阅实现形态 | 不依赖它：静态注册表为主路径；P0 只记录结论 |
| 死循环在客户端世界可能卡死托管客户端 | 没有 `server.properties` 可调，不能承诺只中断本次 | 文档告知 + 禁裸循环 + `ctx.repeat` 上限；BDS 调参作为后期扩展 |
| 命令 grant 需要反向校验 | 实现复杂度、嵌套请求风险 | 子任务 1 通过 `host.command.request` 反向请求；失败则该 grant 保持禁用 |
| esbuild 运行期依赖 | 部署多一个二进制 | 子任务 2 在启动时检测，缺失则 TS 功能不可用但 JS 执行不受影响 |
