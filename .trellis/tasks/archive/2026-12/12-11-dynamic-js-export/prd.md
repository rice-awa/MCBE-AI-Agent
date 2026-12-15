# 动态 JS 工作区导出为独立 addon（纯使用 / 开发模式）

## 背景与定位

这是父任务 `12-11-dynamic-js-eval`（已归档）里的子任务 3。执行器、工作区文件工具与写锁、SAPI Skill 都已落地，唯独导出这块一直挂着没派生，本任务补上这一环。

目标：让玩家在游戏里攒出的 TS 工作区，能一键变成可以直接放进 `behavior_packs` 跑起来的独立 addon，或者变成可以继续在本地开发的工程。

## 现状基线（动手前先确认）

- 工作区：`services/agent/workspace.py` 负责 root 解析与 Harness `FileSystem`；`services/agent/workspace_lock.py` 是世界级写锁；配置在 `config.example.json` 的 `agent.workspace`。
- 编译：**目前没有任何 esbuild / TS 打包链路**，`services/` 下找不到 compile 代码，配置里也没有对应开关。这是本任务最大的前置缺口，必须先在 PRD 里定掉由谁补。
- 动态 JS 执行通道：`services/gateway/dynamic_code.py` + `MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/`。
- 产品 addon 基线：`MCBE-AI-Agent-addon/behavior_packs/MCBE-AI-Agent/manifest.json`，版本 2.7.0，`min_engine_version` 1.26.30，`capabilities: ["script_eval"]`，依赖 `@minecraft/server` 2.8.0、`server-ui` 2.1.0、`server-gametest` 1.0.0-beta。

## 需求

### R1 导出入口

- 新增工具或命令，输入是当前世界工作区（按 `workspace.root_dir` 解析），输出是一份导出产物目录 + 一句结构化摘要（产物路径、模式、文件数、体积、编译 hash）。
- 只有管理员可触发，沿用现有 `is_admin` 语义。
- 导出动作要有审计记录，写入与动态 JS 同一套审计文件，不含完整代码。

### R2 纯使用模式

- 产出可直接放入 `behavior_packs` 与 `resource_packs` 的双包结构，两包 `dependencies` 互指、导入后一起生效：行为包含 `manifest.json` + `scripts/`（编译后的单文件 JS 入口）+ `pack_icon.png`（可选）+ 依赖声明，资源包含 `manifest.json`（`resources` 模块，依赖行为包）+ `pack_icon.png`（可选）。
- manifest 的 `uuid` 必须每次新生成，避免与产品 addon 或其他导出包撞。
- `min_engine_version` 来自导出工具链的 `compat.json`；`@minecraft/*` 版本优先取工作区 `package.json`（去掉 `^` / `~` / `>=` 等前缀），再由 `node_modules/<module>/package.json` 覆盖，缺失时回落到 `compat.json`。不写死产品 addon 的 2.7.0。
- 工具可传 `name` / `description` 写入 manifest 展示字段：模型先阅读工作区实际代码，再生成简洁具体的名称（≤48 字符）与一句话描述（≤200 字符）；留空用默认值，超长返回 `INVALID_PARAMS`。
- 可选是否带 `capabilities: ["script_eval"]`（只在导出产物自己需要 eval 时才有意义，默认不带）。

### R3 开发模式

- 产出可继续开发的工程：`package.json`（`just-scripts` / esbuild 脚本）、`tsconfig.json`、`scripts/` 下放工作区 `.ts` 源码、`behavior_packs` 与 `resource_packs` 骨架。
- 结构对齐 Mojang `ts-starter`，但不联网拉取，模板固定在仓库里。
- 生成后本地 `pnpm install && pnpm build` 应能直接出包（离线校验脚本至少检查 package.json 与 tsconfig 字段齐全）。

### R4 复用编译缓存（运行时独立执行）

- 导出前重跑一次编译校验，产物落在 `<workspace>/build/<compile_hash>/`；同一工作区的 `runtime` / `dev` 导出复用这份缓存，避免"能跑但导出失败"。
- 运行时 `eval_execute` 直接执行 JS，不读取该缓存；不承诺"导出与运行时共用同一份编译产物"。
- 编译失败返回结构化错误（文件、行号、列、消息），不产出半成品目录。

### R5 全离线

- 两种模式的模板都内置在仓库（建议 `config/templates/addon/{runtime,dev}/`），导出过程不发起任何网络请求，测试中要能断言无网络。

### R6 配置与降级

- 新增 `agent.dynamic_js.export`（或 `agent.workspace.export`）配置块：`enabled`、模板目录、产物根目录、单次导出体积上限、保留份数。
- 关闭时工具不出现在 Agent 工具列表，提示词不提及；与现有 workspace、dynamic_js 开关互不牵连。

### R7 失败路径

- 产物目录已存在、磁盘不足、模板缺文件、manifest 校验失败，都要返回结构化错误码，不静默覆盖、不静默降级。

## 依赖与风险

| 项 | 影响 | 处理 |
|---|---|---|
| esbuild 编译链路缺失 | 导出没有输入，R4 无法成立 | 先定：本任务内一并补最小 compile 步骤，还是先派 `dynamic-js-compile` 前置任务 |
| 测试设备 MCBE 1.21.132.1 无法创建脚本上下文（`docs/dev/dynamic-js-probe.md`） | 导出产物只能离线校验，无法实机加载 | 验收拆两层：离线（pytest）必过；实机加载等 ≥1.26.30 设备，记录为待验 |
| 模板体积 | 仓库变大 | 模板只放最小骨架，图标复用现有 `pack_icon.png` |
| uuid 冲突 | 两个导出包互相顶掉 | 每次导出生成 v4 uuid，并在产物里留 `export_meta.json` 记录 |

## 验收标准

- [ ] 纯使用模式导出的目录放入 `behavior_packs` / `resource_packs` 后结构合法（manifest 字段、模块 entry 存在、版本合法、BP↔RP 依赖互指），pytest 断言通过。
- [ ] 开发模式导出的工程字段齐全（`package.json` scripts、`tsconfig.json`、scripts 目录），并有离线校验测试。
- [ ] 导出复用编译缓存：同一工作区 runtime / dev 的编译 hash 一致，第二次导出不再调用 esbuild；运行时执行通道不读取该缓存。
- [ ] 编译失败时返回结构化错误，且不留下导出目录。
- [ ] 导出全流程无网络请求（测试里用 monkeypatch 断网断言）。
- [ ] 非管理员调用被 Host 侧拒绝，且不产生协议请求。
- [ ] 关闭开关后工具消失，提示词不提及。
- [ ] 审计落一行导出记录，不含完整代码或密钥。
- [ ] `python cli.py info` 与 `config.example.json` 反映全部新配置。
- [ ] `.trellis/spec/backend/` 与 `CLAUDE.md` 同步导出约定。

## 非目标

- 不做 Marketplace 发布所需的图标、描述、审核适配。
- 不支持导出带 npm 第三方依赖的工作区（`@minecraft/*` 之外一律拒绝）。
- 不做多世界并发命名空间，按 `server_id` 只预留目录分层。
- 不做 BDS 专属配置（`server.properties`、watchdog）写入导出产物。

## 备注

- 父任务约定的跨子任务验收在这里同样适用：离线测试不依赖真实 LLM、Minecraft 世界或外部网络；失败路径一律结构化返回。
