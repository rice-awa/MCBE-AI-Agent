# 目标：把 MCBE AI Agent 切到 MCBEWS/2，然后重写最小 Agent（挂机执行）

## 环境

- 仓库：`/home/riceawa/Desktop/code/MCBE-AI-Agent`
- 当前分支：`refactor/agent-core`（从 `dev` 拉出，不要改 `master`，不要 push）
- 任务目录：`.trellis/tasks/11-29-progressive-agent-refactor`
- 开工先按顺序读：
  - `.trellis/tasks/11-29-progressive-agent-refactor/prd.md`
  - `.trellis/tasks/11-29-progressive-agent-refactor/design.md`
  - `.trellis/tasks/11-29-progressive-agent-refactor/implement.md`
  - `docs/review/2026-11-29-progressive-refactor-plan.md`
  - `mcbe-ws-sdk/docs/migration.zh.md`
  - `mcbe-ws-sdk/docs/protocol-v2.zh.md`
- 然后执行：

```bash
python3 ./.trellis/scripts/task.py start .trellis/tasks/11-29-progressive-agent-refactor
```

## 总目标

按顺序完成两个里程碑，中间固定干净基线：

1. Host + 产品 Addon 切到 MCBEWS/2，不兼容 MCBEWS/1。
2. 在 `refactor/agent-core` 上重写最小 Agent：连续对话 + 上下文管理 + 一个本人快照工具 + 多供应商；删除审批、写世界工具、工具卡片提示词渲染、模板/变量、MCP/Wiki、自建 trace 及相关配置。

## 硬约束

- 不保留 MCBEWS/1 双栈、V1 fallback、旧路由、旧 Addon 兼容。
- 不修改 `mcbe-ws-sdk` 源码；只消费公开 API。SDK 问题写进任务记录，不打补丁。
- 不 push、不建 PR、不合入 `dev`/`master`；只在 `refactor/agent-core` 本地提交。
- 旧 conversation history 不读、不迁移；新内核用新格式和新路径。
- 不引入审批、写世界工具、Shell、SubAgents、Code Mode、自动记忆。
- 不新造通用消息 DTO、HTTP 协议转换层、插件框架。
- 不删除用户的 `config.json`、`.env`、世界数据；可以改 `config.example.json` / `.env.example`。
- 每个可独立验收的切片单独提交，提交信息用 Conventional Commits。

## 执行循环

每一步都按这个循环，不要一口气乱改：

1. 选一个最小可验收切片。
2. 需要确认 SDK / Pydantic AI / Minecraft API 时，派 `trellis-research` 查 Context7 或官方文档，结论写入任务的 `research/` 目录。
3. 派 `trellis-implement` 写代码。每个子代理提示词第一行必须是：

   ```text
   Active task: .trellis/tasks/11-29-progressive-agent-refactor
   ```

4. 主线程跑测试和静态检查，读失败输出。
5. 派 `trellis-check` 复审；修完再提交。
6. 勾选 `implement.md` 对应项，更新 task notes，提交。

## 里程碑 1：MCBEWS/2 切换（先完成，再谈 Agent）

### 1.1 依赖与 SDK

- `requirements.txt` 使用正式 `mcbe-ws-sdk==0.3.1`；确认 `.venv` 装的是 wheel，不是嵌套 editable 源冒充。
- 当前 Host 引用的 `McbeServerFacade` / `AddonBridgeService` / `MCBEWS_V1` / `McbewsV1Profile` / `profiles.mcbews_v1.*` 在 0.3.1 已删除，全部替换。

### 1.2 Host

- `services/gateway/server.py`：`McbeServerFacade` → `McbeServer`。
- `hook.py`：只实现 SDK 现有五个生命周期钩子；`READY_V2` 后才创建业务会话；钩子内不等待 LLM。
- `sink.py` / `broker_bridge.py` / `settings_map.py`：改用 MCBEWS/2 delivery 和 stream，删除 V1 profile 与 `MCBEWS|*` 常量。
- `ingress.py` / `command_handlers.py` / `ws_command_runner.py`：删除 V1 DTO 导入；原生命令走 SDK `command_client.run`；普通能力走 `server.v2.request`。
- 定义宿主自己的业务方法：聊天提交、会话 list/new/switch/save/restore/delete、文本增量/完成、本人快照。方法名和错误码写进文档。
- 聊天提交立即返回受理/繁忙/拒绝，LLM 在后台任务运行，断线取消。
- DDUI 文本流用 `stream/1`：合并增量、只发一次完成、usage 只结算一次。
- 阶段 1 不迁移审批、写工具、模板、变量、MCP、Wiki、trace；旧入口返回明确的“不再支持”，不静默成功。
- 把旧 Agent 的工具注册裁到只剩本人快照工具，避免调用未迁移的审批链。

### 1.3 产品 Addon

- 用同 tag 的 SDK TS 源：`registerCapability`、`getV2Endpoint`、`registerV2Stream`、`startAddon`。
- 删除 V1 协议生成资产和旧路由：`mcbews:bridge_req`、`mcbews:text_resp`、`mcbews:session_req`、`MCBEWS|*`。
- 删除审批 UI 和对已删能力的调用；保留聊天、会话列表/切换、流式文本。
- DDUI 流按连接订阅，面板关闭后仍消费并写历史；重连重绑，不重放旧请求。

### 1.4 验收

- Host 测试：生命周期、登录、聊天、DDUI 会话、文本流、快照、旧 Addon/无 Addon 拒绝、断线清理。
- Addon：`pnpm protocol:check && pnpm test && pnpm build`。
- 有实机时验证：`/wsserver → READY_V2`；两名玩家共享连接；中文/emoji；快照；断线重连。
- 没有实机就明确写“未实机验证”，不能编造通过。

### 1.5 基线

- 阶段 1 全部提交，工作区干净。
- 确认当前分支是 `refactor/agent-core`。
- 在任务 notes 记录基线提交 hash。

## 里程碑 2：最小 Agent

### 2.1 配置与多供应商

- 配置形状：`providers.default` + `providers.<instance>`，字段 `protocol` / `model` / `api_key` / `base_url` / `timeout` / `context_window`。
- `protocol` 只接受四种：
  - `openai-chat-completions` → `OpenAIChatModel` + `OpenAIProvider`
  - `openai-responses` → `OpenAIResponsesModel` + `OpenAIProvider`
  - `anthropic-messages` → `AnthropicModel` + `AnthropicProvider`
  - `google-generate-content` → `GoogleModel` + `GoogleProvider(vertexai=False)`
- 显式构造 Model，不用实例名拼 `vendor:model`，不按实例名猜端点。
- 实例名只是身份；第三方通过 `base_url` + 所选协议接入。
- 删除旧四厂商扁平字段和原生 `OllamaModel`；旧配置直接报错，不做迁移。
- Responses 默认 `openai_store=False`，不用服务端 conversation / `previous_response_id`。
- 缓存键含实例、协议、模型、有效 `base_url`、`timeout`、凭据摘要；创建者关闭自己拥有的客户端。
- 升级 Pydantic AI 到当前稳定 2.x，实施时锁定精确版本；API 不确定时先用 Context7 查官方文档，再写代码。

### 2.2 应用与会话

- 用一个 `AgentApplication` 持有队列、每玩家串行、活跃任务、取消和历史；Gateway 只调用它。
- 历史按 `(connection_id, player_name, conversation_id)` 隔离。
- 新存储格式、新路径，旧 history 不读。
- 断线取消进行中的运行；旧结果不能写回；同连接另一名玩家不受影响。
- 保留会话 list/new/switch/save/restore/delete 的最小语义，删掉审批恢复和 attempt 概念。

### 2.3 Agent 内核

- 一份短 `instructions`：角色、何时必须观察世界、只凭结果回答、失败或未知不编造。
- 玩家输入、历史、工具结果作为数据传入；删除模板、变量、工具卡片和 schema 扩写。
- 统一 `Agent.run_stream_events()`；最终结果决定成功，早到文本和流结束不算成功。
- 上下文管理：按整轮裁剪，保留系统指令和最近完整轮次，保护工具调用/结果配对；模型支持 `count_tokens` 时用，否则保守字符估算；首版不引入自动摘要的额外 LLM 调用。
- 每轮独立 `UsageLimits`；请求/整轮超时、取消、失败终态明确。

### 2.4 工具与 Addon 链路

- 只注册 `get_player_snapshot`；宿主绑定当前玩家，模型参数不含可选玩家名。
- 工具返回结构化快照；区分不可用、未执行、失败、结果未知。
- 跑通实链路：聊天 → 模型调用工具 → Host 经 `server.v2.request` 请求 Addon → Addon 返回本人快照 → 模型回答 → 文本流回聊天/DDUI。
- 用 `FunctionModel` 做确定性测试：普通问题不调工具、状态问题调工具、工具失败不编造、两玩家不串历史。

### 2.5 删除

- `services/agent/harness/`、`block_ops/`、`mcp.py`、`mcwiki.py`、`model_metadata.py`、`trace*.py`。
- 旧 `prompt.py` 的模板/变量/工具卡片组合；旧 `tools.py` 的 21 个工具；旧 `worker.py` 的双执行和审批路径。
- trace CLI、`web/trace/`、JSONL 审计、相关配置和测试。
- Addon 审批 UI、模板/变量设置及已删能力的路由。
- 全仓搜索被删符号，确保帮助、文档、示例、测试没有悬空引用。

### 2.6 最终验收

- 离线：两名玩家连续对话、上下文裁剪、工具调用、失败/取消、四协议构造与请求序列化。
- 日志/测试 exporter 不含正文、key、鉴权头。
- 有实机时验证聊天和快照；没有就标注未验证。
- 跑 pytest（agent、gateway、conversation、settings、queue 相关）、Addon test/build、变更文件的 ruff/mypy。
- 更新 `README.md`、`CLAUDE.md`、`config.example.json`、`.env.example` 和相关 `.trellis/spec/`，清理 MCBEWS/1、审批、模板、trace 描述。

## 阻塞处理

- 测试失败先自己修；同一问题连续两次修不好，写入任务的 `research/blockers.md`，转做下一个独立切片，最终报告列出来。
- 没有真实 MCBE 环境：离线实现和测试照做，实机项标记“未验证”，不要假装通过。
- 没有 API key：用 mock/`FunctionModel` 和离线契约测试；不要请求用户付费调用。
- 只有遇到会删用户数据、需要改 `master`、或设计上出现无法自行决定的分叉时才停下来问。

## 最终报告

每个里程碑结束输出：

- 提交 hash 和一句话说明；
- 实际跑了哪些测试、结果；
- 哪些实机/真实 API 项未验证；
- 仍存在的阻塞和下一步。
