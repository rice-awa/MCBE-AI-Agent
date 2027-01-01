# Agent 工具与权限

[动态 JS 链路](runtime-architecture.md#动态-js-链路) · [配置与开关](configuration-and-secrets.md)

## 注册与权限

- 工具定义集中在 `services/agent/tools/` 包（`deps.py` / `world.py` / `command.py` /
  `wiki.py` / `skills.py` / `dynamic_js.py` / `workspace.py` / `export.py` /
  `run_workspace.py` / `todo.py`），由
  `services/agent/tools/manager.py` 的 `ToolManager` 统一注册；
  `agent_core.py` 的 `build_agent` 只从管理器取得工具列表，不再维护硬编码列表。新增工具 =
  在包内加模块 + 在 `TOOL_REGISTRY` 登记一行（工具名必须等于函数名）。当前工具：只读世界
  工具 `get_player_snapshot`、`get_look_block`、`get_inventory_snapshot`、`find_entities`，
  命令工具 `run_command`（`server` / `addon` 两种执行通道），`wiki_search` /
  `wiki_get_page`，`read_skill`（按需读取 Agent Skill 正文），`todo`（读写当前对话的任务
  计划，计划详情只在当前世界与对话作用域内可见），默认关闭的动态 JS 工具 `execute_js` /
  `subscribe_js` / `unsubscribe_js` / `list_js_subscriptions` 与部署管理工具
  `put_js_deployment` / `list_js_deployments` / `disable_js_deployment` /
  `delete_js_deployment`，默认关闭的工作区工具
  `workspace_status` 与 `run_workspace`（工作区预检与
  真实编译执行；执行需同时启用工作区与动态 JS），以及默认关闭的工作区
  导出工具 `export_workspace`（`runtime` 产出可直接放入 `behavior_packs` + `resource_packs`
  的编译包，行为包与资源包互相声明依赖、导入后一起生效；`dev` 产出可继续开发的 ts-starter
  工程；工作区可用 `@minecraft/server` 与 `@minecraft/server-ui` 写 UI；可传
  `name` / `description` 作为 manifest 展示字段，
  要求模型先阅读工作区实际代码再生成简洁具体的名称与一句话描述，留空用默认值；受
  `agent.workspace.export.enabled` 控制且要求工作区开启）。新增只读能力直接扩展；写入、
  Shell、SubAgent、Code Mode 等有副作用或高权限能力
  必须先设计审批、超时与失败语义，不能作为普通工具直接暴露。动态 JS 与工作区导出是例外：
  默认关闭，按[动作所需节点](../../design/proposals/permissions.md#按实际动作授权)授权，不设逐次审批。动态 JS 依靠 `mcai.script`、准入 guards 与
  `host.command.request` 的 denylist 控制，导出读取工作区快照、写独立产物目录并复用同一
  审计文件。工作区文件工具来自
  Harness `FileSystem` capability，不经 `TOOL_REGISTRY`；需要 `mcai.workspace`。修改已有文件先读，
  版本冲突返回 `FILE_CHANGED` 和相对路径，禁止自动覆盖。
`AgentDeps.capabilities()` 返回轮初与当前策略的交集。模型请求前按交集过滤工具、说明、历史和 Skill。执行前按规范化参数重新检查，包括 `target` 缺省的世界管理分支。`check_only=true` 不发布源码。预编译、实际运行、导出目录发布和轮末草稿发布分别复核权限。失权不补发草稿，不清除已登记的调度或部署。

## 脚本决策与工具展示

**Harness 负责边界和兜底，模型负责最终决策。** Harness 校验身份、配置、参数、文件版本与运行预算，返回实际回执。模型根据目标选择一次性执行、试玩或持久化，并决定如何处理旧实例。不要按玩家措辞强制改写生命周期、自动停用旧实例或在失败后切换路径。

- 一次性操作用 `execute_js`。可重复玩法优先写入工作区 TypeScript，显式使用 `lifecycle="persistent"` 和稳定 ID。现有个人调度更新保留原作用域，同玩家同 ID 成功登记才替换。停止个人调度用 `disable_js_deployment(target="schedule", ...)`。
- 配置先决定能力，工具展示再按轮次收敛。两个列表均启用时由 `ToolManager.functions()` 提供统一视图 `list_js_runtime`。只启用其一时提供原查询。合并查询仍由各自的 Gateway 验权，`list_history` 分别过滤各作用域的私有字段。
- `read_skill("dynamic-js")` 成功后，本轮后续请求显示获准的临时订阅与退订。挂载工作区时，内联持久事件写入也按需显示。没有可读指南时保留原配置提供的工具。收起工具不改变 `workspace_persist_allowed`。

## 长程进度

- 长程进度：`services/agent/progress/` 按 `(world, player, conversation)` 在
  `<storage.conversations_dir>/progress.sqlite3` 记录目标、步骤、补充、意图与真实回执。
  `todo` 按需使用，不把计划注入每一轮；历史中的参数与返回由 `agent_core._history_messages`
  脱敏并保留调用配对。世界身份不明、旧记录缺少版本化能力集合或能力不等价时禁止读写旧进度。撤权后仍允许为原 owner 已登记的在途操作补全回执。
  `ProgressGuard` 不根据玩家措辞或旧回执拦截工具。模型决定是否重试或换方案，宿主不自动重放；
  每次调用独立校验权限、命令策略、文件版本和预算。进度写入失败单独报告，不替换工具结果、
  中断补充指令交付或覆盖终态。新操作成功不能核销另一项未知回执。

## MCP 与技能

- MCP 是只读查询能力，不是聊天主链路：`services/agent/mcp.py` 用 pydantic-ai
  `MCPToolset` 逐 server 构造（HTTP streamable 或 stdio），启动时带超时探测，失败只跳过
  该 server 并记 warning；运行期连接失败降级为本轮无 MCP 工具，`AI 你好` 等聊天不受影响。
  关闭 `agent.mcp.enabled` 时不构造 client、不发连接、不显示任何 MCP 工具。MCP 工具名统一
  加 `mcp_` 前缀（`PrefixedToolset`），模型看到的是 `mcp_search_docs` 这类名字，与内置工具
  一眼可分；前缀让「MCP 与本地工具重名」结构上不可能，两个 server 之间重名仍在启动期报错。
- Agent Skill 随仓库发布在 `skills/dynamic-js/SKILL.md`，由
  `pydantic_ai_harness.skills.Skills` 在启动期解析，模型通过 `read_skill` 工具按需读取正文：
  系统提示只列名称与描述，正文不常驻上下文。不使用框架的 deferred capability——`load_capability`
  是 pydantic-ai 保留工具名，框架强制注入且无法改名。Skill 解析失败（缺 `description`、
  YAML 非法、目录缺失）在 `serve` 监听前失败；`python cli.py info` 显示已加载的 Skill。
- `agent.enabled_tools` / `agent.disabled_tools` 是配置期开关（改 `config.json` 后重启）：
  `enabled_tools` 存在时以它为准；未知工具名在启动阶段失败并指出字段与工具名；被禁用的
  工具会向系统提示词追加一行"本次未启用"说明，该字符串仍同时用于 Agent 构造与上下文预算。
- `run_command` 的命令策略在宿主侧执行：`services/agent/command_policy.py` 读取
  `agent.command_denylist`，命中时不发送请求。SDK 与 Addon 不做命令过滤。

## 提示词与思考

- 系统提示词来自 `agent.system_prompt_file`（默认 `prompts/system.md`）指定的单个文件，
  启动时读取一次；文件缺失、不是文件或空白时 `serve` 在监听前退出。Agent 构造与上下文
  预算必须共用同一份文本，不热重载。
- `Settings.thinking_for(name)` 统一解析思考强度，映射到 Pydantic AI 的 `ModelSettings.thinking`。
  实例 `thinking` 省略或为 `null` 时继承 `agent.thinking`，显式 `false` 请求关闭。
  `agent.thinking_summary` 控制摘要请求，默认 `null` 交给框架处理；`agent.show_thinking`
  默认关闭，开启时只追加灰色 tellraw，不发布 `host.events` 思考事件，也不改变 JSONL 中的思考消息。
