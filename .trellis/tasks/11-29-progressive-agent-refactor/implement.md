# 实施顺序：先切 MCBEWS/2，再重写最小 Agent

## 开工门禁

- [x] 确认从最新 `dev` 开始；保存当前 `git status --short` 和 `git worktree list`。
- [x] 通读 `prd.md`、`design.md`、`docs/review/2026-11-29-progressive-refactor-plan.md`，以及 SDK 的 `docs/migration.zh.md`、`docs/protocol-v2.zh.md`。
- [x] 确认宿主依赖是正式 `mcbe-ws-sdk==0.3.1` wheel，不让嵌套 editable 源冒充发布 wheel；记录 `pip show mcbe-ws-sdk`。
- [x] 本任务提交文档并开 `refactor/agent-core` 之前，不改产品代码。

## 阶段 1 · MCBEWS/2 切换

### 1.1 Host 入口与生命周期

- [x] `services/gateway/server.py`：`McbeServerFacade` → `McbeServer`；删掉 `AddonBridgeService` 装配，改用 `server.v2`。
- [x] `services/gateway/hook.py`：只实现 SDK 现有五个生命周期钩子；`READY_V2` 后才创建业务会话；钩子内不等待 LLM 或人工决策。
- [x] `services/gateway/sink.py`、`settings_map.py`、`broker_bridge.py`：改用 MCBEWS/2 delivery / stream；删除 V1 profile、framing、`MCBEWS|*` 常量。
- [x] `services/gateway/ingress.py`：删除 `MCBEWS_V1` / `McbewsV1Profile` / V1 模型导入；身份从原生事件 sender 或受信 Addon 回调取。
- [x] `services/gateway/ws_command_runner.py`：原生命令走 SDK `command_client.run`；不再维护重复的命令关联表。

### 1.2 宿主业务方法

- [x] 定义产品自己的方法名和 DTO：聊天提交、会话管理、文本增量/完成、本人快照。方法名与错误码写进文档。
- [x] 聊天提交立即返回受理/繁忙/拒绝；真正的 LLM 运行在后台任务里，断线时取消。
- [x] DDUI 文本流使用 `stream/1`；合并增量、只发一次完成、usage 只结算一次；长列表分页。
- [x] 审批、写工具、模板、变量、MCP、Wiki 不迁移；旧入口返回明确的“不再支持”错误码。

### 1.3 产品 Addon

- [x] `scripts/bootstrap.ts`、`scripts/bridge/*`：改用同 tag SDK TS 源，`registerCapability` / `getV2Endpoint` / `registerV2Stream` / `startAddon`。
- [x] 删除硬编码 V1 的 `protocol-assets.mjs` 校验与 `protocol.generated.ts` 中的旧路由；不复制 SDK 编解码器。
- [x] DDUI 面板关闭后仍消费连接级流并写历史；重连重绑，不重放旧请求。
- [x] 删除审批 UI 和对已删能力的所有调用；其余面板保持能构建。

### 1.4 测试与实机验收

- [x] 更新受影响的 Host 测试：生命周期、登录、聊天、DDUI 会话、流、快照、拒绝 V1/无 Addon、断线清理。
- [x] 更新 Addon 测试与构建：`pnpm protocol:check`、`pnpm test`、`pnpm build`。
- [ ] 可实机时验证：`/wsserver → READY_V2`；两名玩家共享连接；中文/emoji；快照；断线重连；旧 Addon 拒绝。不能实机时明确记录“未实机验证”，不写成已通过。（未实机验证）
- [x] 跑 Host 测试与静态检查，记录既有失败，不顺手修无关问题。

## 基线

- [x] 阶段 1 完成后提交全部改动，确认工作区干净。
- [x] 从 `dev` 开 `refactor/agent-core` 分支（`git switch -c refactor/agent-core`）。
- [x] 用 `task.py set-branch` 记录分支；在 `task.json` notes 记录基线提交。

## 阶段 2 · 最小 Agent

### 2.1 配置与 Provider Registry

- [x] 重写 provider 配置：`providers.default` + `providers.<instance>`；字段 `protocol`、`model`、`api_key`、`base_url`、`timeout`、`context_window`。
- [x] `protocol` 只接受四种值；所有实例必填；旧配置、旧扁平字段、原生 Ollama 直接报错，不做迁移。
- [x] 显式构造 `OpenAIChatModel` / `OpenAIResponsesModel` / `AnthropicModel` / `GoogleModel`，Provider 注入 key、base_url、timeout、http client。
- [x] 缓存与关闭：只由创建者关闭自己拥有的客户端；构建失败回收本次资源；重复 shutdown 安全。
- [x] 日志与错误脱敏：不输出 key、鉴权头、完整配置字典。

### 2.2 应用与会话

- [x] 用一个 `AgentApplication` 持有队列、每玩家串行、活跃任务、取消和历史；Gateway 只调用它。
- [x] 历史按 `(connection_id, player_name, conversation_id)` 隔离；新格式、新路径；旧文件不读取。
- [x] 断线取消进行中的运行；旧结果不能写回；同连接另一名玩家不受影响。
- [x] 保留会话 list/new/switch/save/restore/delete 的最小语义；删掉审批恢复和 attempt 概念。

### 2.3 Agent 内核

- [x] 用 Pydantic AI 当前稳定 2.x（实施时锁定版本，必要时用 Context7 查最新文档）；首版只用 Core，不装 Harness。
- [x] 一份短 `instructions`；玩家输入、历史、工具结果作为数据；删除模板、变量、工具卡片和 schema 扩写。
- [x] 统一 `Agent.run_stream_events()`；最终结果决定成功；早到文本和流结束不作为成功条件。
- [x] 上下文管理：整轮裁剪、保留最近完整轮次、保护工具调用/结果配对；按配置预算估算；不新增自动摘要 LLM 调用。
- [x] 每轮独立的 `UsageLimits`；请求/整轮超时、取消、失败终态明确。

### 2.4 工具与 Addon 链路

- [x] 只注册 `get_player_snapshot`；宿主绑定当前玩家，模型参数不含可选玩家名。
- [x] 工具返回结构化快照；区分不可用、未执行、失败、结果未知。
- [x] 跑通实链路：聊天 → 模型调用工具 → Host 经 `server.v2.request` 请求 Addon → Addon 返回本人快照 → 模型回答 → 文本流回 DDUI/聊天。
- [x] 用 `FunctionModel` 做确定性测试：普通问题不调工具、状态问题调工具、工具失败不编造、两玩家不串历史。

### 2.5 删除

- [x] 删除 `services/agent/harness/`、`block_ops/`、`mcp.py`、`mcwiki.py`、`model_metadata.py`、`trace*.py`、旧 `prompt.py` 组合、旧 `tools.py` 目录、旧 `worker.py` 的双执行/审批路径。
- [x] 删除 trace CLI、`web/trace/`、JSONL 审计、相关配置与测试。
- [x] 删除 Addon 审批 UI、模板/变量设置及已删能力的路由。
- [x] 全仓搜索被删符号，确保帮助、文档、示例、测试没有悬空引用。

### 2.6 验收

- [x] 离线：两名玩家连续对话、上下文裁剪、工具调用、失败/取消、四协议构造与请求序列化。
- [x] 测试 exporter 或日志检查不含正文、key、鉴权头。
- [ ] 可实机时验证聊天与快照；不能实机时如实标注。（未实机验证）
- [x] 跑 `pytest`（至少 agent、gateway、conversation、settings、queue 相关）、Addon 的 test/build、变更文件的 ruff/mypy。

## 提交与评审

- [x] 每个可独立验收的里程碑单独提交，提交信息用 Conventional Commits。
- [x] 不把阶段 1 和阶段 2 塞进同一个提交；不直接改 `master`。
- [x] 完成后更新 `README.md`、`CLAUDE.md`、`config.example.json`、`.env.example` 和相关 `.trellis/spec/`；文档里的 MCBEWS/1、审批、模板、trace 描述一并清理。
- [x] 在任务下记录：SDK/游戏/Addon 版本、实际执行的测试、未验证项和回退点。
