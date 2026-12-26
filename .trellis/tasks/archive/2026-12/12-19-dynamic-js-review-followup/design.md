# 动态 JS 复审修复设计

## 工作区构建与发布

**R1**：[预检](../../../../../services/agent/preflight/compiler.cjs#L33)允许显式 TS 扩展名，[生成器](../../../../../services/agent/export/dev_project.py#L176)未带出该选项。[模板](../../../../../config/templates/addon/dev/just.config.ts#L46)在打包前检查类型，因此只跑 esbuild 会漏掉 TS5097。保留模板 `noEmit: true`，生成 dev 配置时补 `allowImportingTsExtensions: true`，不改写用户源码或跳过类型检查。

**S1**：[快照退出](../../../../../services/agent/workspace_io.py#L44)也会落入[创建失败分支](../../../../../services/agent/export/service.py#L315)。以 [staging.rename(final)](../../../../../services/agent/export/service.py#L536) 为发布点，区分进入、导出主体、退出三个阶段。进入失败才提示未开始；已有导出结果时保留其状态、路径和原有警告，追加清理警告。保留取消传播和外层写锁释放，不靠扫描输出目录推断成功。

保留发布前验租与双包依赖，不强制每次导出都构建 dev 工程。导出不新增运行预检或动态 JS 开关要求；缺少 esbuild 时 dev 仍可带警告交付源码。

## 停用与取消回执

**R2**：[Addon](../../../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts#L226)返回字符串 `error`。[通用解析器](../../../../../services/gateway/agent_gateway.py#L71)读取对象消息，[传输层](../../../../../services/gateway/dynamic_transport.py#L413)过滤原始错误。由 Gateway 在能同时识别世界部署停用操作和 `STORAGE_BUDGET_EXCEEDED` 的位置映射固定中文提示，只换消息，保留原因、状态和回执标志。不要让通用解析器放行任意字符串或误改发布路径。

**S2**：[Addon 的未命中回执](../../../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/subscriptions.ts#L485)已证明请求到达。[Gateway 构造 NOT_FOUND](../../../../../services/gateway/dynamic_code.py#L895)时在 `data` 中保留 `remote_receipt: true`；[工具结果转换](../../../../../services/agent/contracts.py#L220)将其带到顶层，[进度分类](../../../../../services/agent/progress/guard.py#L44)沿用现有规则。不通过 `NOT_FOUND` 字符串猜测是否发过请求，不恢复列表预查。

保留停用空间预留、超时回调失效与执行 ID 核销。未知结果不自动重放，不自动删除部署或增加发布后轮询。

## 个人订阅与调度

**R3**：按项目锁定的 `@minecraft/server 2.8.0` 事件声明，在 [triggerPlayer](../../../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/subscriptions.ts#L95) 中只对 `world.beforeEvents.entityItemPickup` 用 `entity` 取拾取者，复用玩家类型判断。`item` 是物品；其他信号不增加通用 `entity` 回退，以免把受害者当作触发者。保持 before 回调同步。

**R4**：[即时查询](../../../../../services/gateway/dynamic_code.py#L953)只采信归属已确认的总数。[历史清洗](../../../../../services/agent/agent_core.py#L94)使用的 [list_history](../../../../../services/agent/dynamic_js/public.py#L67) 只需在订阅列表的 `size` 旁保留已有的 `schedule_size`、`truncated`。沿用明细白名单，不复制原始 `data`，不从明细长度推算总数，兼容缺字段的旧历史。

**R5**：[execute_js](../../../../../services/agent/tools/dynamic_js.py#L66) 在登记及派发前区分省略值与显式空白。参照 [run_workspace](../../../../../services/agent/tools/run_workspace.py#L95) 去除首尾空白，按规范化后的 ID 校验长度；让 [Addon](../../../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/execute.ts#L186) 和 [Host 账本](../../../../../services/agent/script_feedback.py#L128) 使用同一键。保留内部空格、中文、玩家作用域以及执行和实例匹配，不变更世界持久部署的命名要求。

## 兼容与回退

显式使用当前事件的 `sender` / `player_name`，保持 MCBEWS/2、SDK 接口、工具名和存档格式不变。按问题编号独立回退对应代码，保留既有产物、进度和世界数据。
