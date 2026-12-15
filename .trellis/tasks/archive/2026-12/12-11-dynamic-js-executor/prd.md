# 动态 JS 执行器闭环：eval + 事件订阅 + 管理员门禁

## Goal

交付第一个可用闭环：管理员在游戏内让 Agent 生成 `@minecraft/server` 代码，Host 通过 MCBEWS/2 下发，Addon 用 `eval` / `new Function` 在当前世界执行，支持一次性脚本与事件订阅，并具备开关、准入、上限、审计与实机探针。

本子任务完成后，`给我做个小功能，长按钻石时召唤一只苦力怕` 这条链路可端到端跑通（前提：P0 证明 `script_eval` 可用）。

## 已确认约束

- 仅管理员（`dev_mode` 或 `auth.admins`）可触发；`agent.dynamic_js.enabled` 默认 `false`。
- 不做逐次审批；管理员身份即授权边界。
- `grants` 是审计与提示标签，**不是运行时权限边界**：eval 代码与 addon 同权限，无法靠 grants 阻止写世界。真正的边界是开关与管理员身份，文档必须如实说明。
- `world_write` 默认开放给管理员；`command` 仅通过 `ctx.cmd` 反向请求走 Host 侧 denylist。
- 本期不做 `eval_execute_stream`；日志随一次性结果返回。流式执行留给后续子任务。
- 订阅以静态注册表为主路径；eval 内直接 `subscribe` 只做探针记录。
- 目标环境：普通 MCBE 客户端托管世界（单人 / LAN），无 BDS；不保证 BDS 专属能力。
- 不恢复 MCP；不新增写世界工具；不提供非管理员入口。

## Requirements

### R1.0 脚本生命周期与就绪判定（设计文档 §6.12；§3.1 启动时序）

- 就绪点：`configureProduct()` 是产物侧"世界已加载"的契约点（`main.ts` 注释：SDK 在世界加载后、bridge 接纳服务器前调用）。在它末尾调用 `markWorldReady()`。
- `lifecycle.ts` 维护两个模块级状态：`ready: boolean` 与 `generation: number`；`configureProduct()` 每次执行递增 generation。所有异步回调（订阅 handler、`ctx.after`、取消器）在运行前比对 generation，旧代直接丢弃。
- 模块顶层禁止调用非 early-execution 的 world API；`@minecraft/server` 只在 handler 内 `await import(...)`，不在模块初始化时缓存。
- `eval_execute` / `eval_subscribe` / `eval_ping` 入口调用 `assertWorldReady()`：
  - `ready=false` 时先尝试一次 `world.getAllPlayers()` 探针（该 API 无 early-execution 标记）；
  - 成功则置 `ready=true` 继续；失败返回 `{ok:false, reason:"WORLD_NOT_READY"}`，不执行用户代码。
- `eval_ping` 的 `direct_subscribe` 探测必须 lazy：只在 `eval_ping` 调用时执行一次并缓存结果，包含 `world_ready`；不得在模块加载时运行。
- `playerLeave` 清理订阅在 `configureProduct()` 内注册（此时世界已加载）；`/reload` 后模块重新初始化、generation 递增，旧订阅与旧定时器不得再执行。
- `ctx.after` 定时器按 generation 校验；单次执行最多 16 个，全局最多 64 个；执行取消时清理。
- 文档写明边界：eval 只能从 capability handler 触发，因此无法回溯观察"世界加载时"已经发生的事件；订阅 `worldLoad` 只对下一次加载有效。

验收：

- [ ] 未就绪时三个方法都返回 `WORLD_NOT_READY`，且不执行用户代码。
- [ ] 代码审查/测试确认模块顶层没有 world API 调用与非 lazy 的 `import("@minecraft/server")`。
- [ ] `/reload` 后旧 generation 的定时器回调与订阅 handler 不执行（用假 generation 单测）。
- [ ] `eval_ping` 首次调用才做探测，第二次命中缓存。

### R1.1 能力开关与探测（设计文档 §2.1、§5.7、§13）

- `behavior_packs/MCBE-AI-Agent/manifest.json` 根增加 `"capabilities": ["script_eval"]`。
- Addon 注册 `eval_ping`：返回 `{ok, eval_available, direct_subscribe, world_ready, mode_supported}`。
- 探测不依赖用户代码，且必须 lazy（见 R1.0）：
  - `eval_available`：`new Function("return 1+1")()` 是否成功。
  - `direct_subscribe`：用 `new Function` 拿 `world.afterEvents.playerSpawn.subscribe`，订阅一个空回调后立即取消；异常则 `false`。
  - `world_ready`：就绪标志或 `world.getAllPlayers()` 探针结果。
- 探测结果只做诊断，不改变执行路径。
- 未开 capability 时，所有 `eval_*` 方法仍注册，但返回 `{ok:false, reason:"EVAL_UNAVAILABLE"}`。

验收：

- [ ] 无 capability 时 `eval_ping` 返回 `eval_available=false` 且不抛协议错误。
- [ ] 有 capability 时返回 `true`；`direct_subscribe` 记录真实结论。
- [ ] P0 步骤写入 `docs/dev/dynamic-js-probe.md`，结论含"未实机验证"标记直到实测。

### R1.2 一次性执行 `eval_execute`（设计文档 §5.2、§5.3、§6.5、§6.8、§9）

params：

```jsonc
{
  "code": "const p = world.getAllPlayers(); return p.length",
  "mode": "function",           // function | expr
  "grants": ["world_write"],    // 由 Host 决定，模型不可填
  "player": "rice",
  "timeout_ms": 3000,
  "notify_risk": true
}
```

- `mode="function"`（默认）：`async` IIFE 包裹，支持 `return` 与 `await`。
- `mode="expr"`：表达式求值，支持 REPL 风格；不支持 `return` / `await`。
- 注入的全局与 `ctx`：

| 注入项 | 说明 |
|---|---|
| SAPI 模块导出 | `await import("@minecraft/server" /* webpackIgnore: true */)` 的全部导出，解构为 `world`、`system`、`ItemStack` 等 |
| `player` | 由 `params.player` 精确解析；不存在时为 `undefined` |
| `dimension` | 玩家所在维度；缺省 `overworld` |
| `ctx.request_id` | 当前请求 id |
| `ctx.log(...)` | 最多 20 条 × 200 字符，随结果返回 |
| `ctx.repeat(n, fn)` | 有界循环，`n ≤ 256`，每轮检查取消 |
| `ctx.after(ticks, fn)` | 映射 `system.runTimeout`；单次执行最多 16 个，全局最多 64 个 |
| `ctx.grant(name)` | 查询本次 grants |
| `ctx.cmd(command)` | 仅 `grants` 含 `command` 时注入；走 `host.command.request` |

- 结果信封：`{ok, value_preview, value_type, ticks, truncated, logs, frames}`；`value_preview` ≤ 2048 B，整体 ≤ 4096 B。
- 失败信封：`{ok:false, error:{code,message}, reason, frames, ticks}`。
- 栈：过滤内部帧，最多 8 条，完整栈 ≤ 1024 B。
- 超时：Host 以 `timeout_ms + 1s` 作为请求截止；Addon 在 `ctx.repeat` / `ctx.after` 检查点协作退出。客户端世界没有可调 watchdog，阻塞代码可能卡死托管客户端；超时语义与风险在文档中明确写清。
- 取消：工具协程被取消时，Host best-effort 发 `eval_cancel {id}`；Addon 标记取消，检查点退出。

验收：

- [ ] 离线测试覆盖：成功返回值、抛异常、语法错误、超长代码、超长结果、取消标记。
- [ ] `mode="expr"` 与 `mode="function"` 各有测试。
- [ ] 注入表与实现一致，未注入 `eval` / `Function` / 裸 `runCommand`。
- [ ] 结果裁剪有边界测试（2048 / 4096 / 20×200 / 8）。

### R1.3 事件订阅（设计文档 §5.5、§6.9）

- `eval_subscribe {key, signal, code, owner}`：
  - `key` 幂等：同 key 先解绑旧的再注册。
  - `signal` 只接受 `world.afterEvents.*` 与 `system.afterEvents.*`；`beforeEvents` 返回 `BEFORE_EVENTS_UNSUPPORTED`。
  - `code` 是 handler body，注入 SAPI 导出、`__ev`、`ctx`。
  - 注册表上限 32，超出淘汰最老并在结果带 `evicted`。
  - 回调内 `try/catch`，异常只计数与记录，不冒泡。
- `eval_unsubscribe {key}` → `{ok, key, removed}`。
- `eval_registry {}` → `{ok, size, entries:[{key,signal,owner,hits}]}`，不返回代码。
- 事件命中通过 `notification "eval_event"` 推给 Host；同一 key 每 tick 最多 1 条，`hits` 始终累计。
- 清理：`world.afterEvents.playerLeave` 删除 `owner == "player:<name>"`；`/reload` 全部失效；不持久化。

验收：

- [ ] 同 key 订阅三次只触发一次；unsubscribe 后不再触发。
- [ ] 未知信号、beforeEvents、超限淘汰各有测试。
- [ ] 回调抛异常不影响后续事件派发。
- [ ] playerLeave 清理有测试（用注入的假事件系统）。

### R1.4 准入规则（设计文档 §6.4、§10.3）

- 规则文件：`MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json`，Host 通过 `agent.dynamic_js.guards_file` 读取同一文件。
- 拒绝：`import`、`export`、`eval(`、`Function(`、`while`、`do`、`for (;;)`、`globalThis`、`process`、`require`、裸 `runCommand`。
- 允许：`for (const x of ...)`、`ctx.repeat`、`ctx.after`、数组方法。
- 字符串、模板字符串、注释、正则字面量中的关键词不参与匹配。
- Host 先拒，Addon 复检；两端规则由共享夹具 `tests/fixtures/dynamic_js_guards.json` 对齐。

验收：

- [ ] pytest 与 vitest 都消费同一份夹具，结论一致。
- [ ] 夹具覆盖字符串、注释、模板字符串、正则字面量、属性名、复合 `for` 形态。
- [ ] 规则文件缺失或非法时 `serve` 启动失败并指出路径。

### R1.5 Host 集成（设计文档 §7.1–§7.6）

- `services/agent/contracts.py` 增加 `DynamicCodeStatus`、`DynamicCodeOutcome`、`DynamicCodeGateway`。
- `services/agent/tools/deps.py` 增加 `dynamic_js: DynamicCodeGateway`。
- Gateway 实现放在 `services/gateway/dynamic_code.py`：
  - 检查 `enabled`、`is_admin`、代码体积、Host guards；
  - 调用 `V2Bridge.request(connection_id, "eval_execute", params)`；
  - 异常映射：`RequestTimeoutError → UNKNOWN`（不重试）、`RequestClosedError` / `NegotiationError → UNAVAILABLE`、`RemoteCallError → REJECTED/FAILED` 按 code；
  - 写审计。
- 新增工具（工具名 = 函数名）：
  - `execute_js(code, mode="function")`
  - `subscribe_js(key, signal, code, owner?)`（owner 由 Host 强制为 `player:<name>`，模型不可指定）
  - `unsubscribe_js(key)`
  - `list_js_subscriptions()`
- `TOOL_REGISTRY` 登记四个工具；`ToolManager.from_settings` 在 `dynamic_js.enabled=false` 时把它们放入 disabled 集合，系统提示词只出现"本次未启用"，不诱导调用。
- `is_admin` 从 `services/gateway/broadcast.py` 移到 `services/gateway/auth.py`，更新引用与测试。
- `host.command.request` 在 `business.py` 注册：校验 `player` 与连接归属、用 `command_policy.find_denied_command` 检查 denylist，再走 `WorldGateway.run_command(..., executor=ADDON)`；失败返回结构化 `{ok:false, reason}`。

验收：

- [ ] 非管理员调用任一新工具：`REJECTED`，且测试断言没有发出 `bridge.request`。
- [ ] `enabled=false` 时工具不在 `ToolManager.enabled`，提示词无诱导。
- [ ] 断线、超时、协议错误分别映射到 `UNAVAILABLE` / `UNKNOWN` / `REJECTED`。
- [ ] `host.command.request` 命中 denylist 时不执行，并返回拒绝原因。
- [ ] 现有 `run_command` 行为不变。

### R1.6 配置与告知（设计文档 §13）

```json
"dynamic_js": {
  "enabled": false,
  "max_code_bytes": 16384,
  "timeout_ms": 3000,
  "max_subscriptions": 32,
  "guards_file": "MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json",
  "audit_file": "data/dynamic_js_audit.jsonl",
  "notify_risk": true,
  "allow_commands": true
}
```

- `DynamicJsConfig`（Pydantic，`extra="forbid"`）加入 `AgentConfig`；数值范围校验。
- `allow_commands=false` 时不注入 `ctx.cmd`，本次 grants 不含 `command`；默认 `true`。
- `config.example.json`、`cli.py info`、相邻配置测试同步。
- `enabled=true` 时 `serve` 启动日志打印风险提示；`notify_risk=true` 时每个玩家首次执行收到一条灰色 tellraw（由 Addon 发送，每玩家每连接一次）。
- 关闭时启动不打印风险提示，`info` 显示未启用。

验收：

- [ ] 非法配置（负数、0、未知字段、路径不存在）启动失败并指出字段。
- [ ] `python cli.py info` 显示开关、上限与四个工具的启用状态。
- [ ] 首次执行提示只出现一次。

### R1.7 审计（设计文档 §7.7）

`agent.dynamic_js.audit_file`，一行一条 JSONL：

```json
{"ts":"...","kind":"execute","player":"rice","connection_id":"...","code_hash":"...","mode":"function","grants":["world_write"],"ok":true,"reason":null,"ticks":1,"bytes":184,"frames":0}
```

- `kind`：`execute` / `subscribe` / `unsubscribe` / `cancel` / `reject`。
- 代码不落盘；只存 SHA-256 前 16 位与长度。
- 写失败只记 structlog warning，不改变工具结果。
- 审计文件目录不存在时启动失败（与 `storage` 其他路径一致）。

验收：

- [ ] 成功、失败、拒绝、订阅各有审计行。
- [ ] 审计写入异常不影响工具返回。
- [ ] 不包含完整代码或密钥。

### R1.8 文档（设计文档 §14）

- 新增 `docs/dev/dynamic-js-probe.md`：P0/P1 实验步骤、预期、实测记录表。
- 更新 `docs/mcbe-dynamic-js-eval.md`：把已实现部分与实测结论回填；删除被证伪的假设。
- 更新 `CLAUDE.md`：工具清单、`agent.dynamic_js` 配置、管理员边界。
- 更新 `.trellis/spec/backend/`（配置、工具、错误）与 `.trellis/spec/addon/`（能力注册、测试）。

## Non-goals（明确不做的部分见设计文档 §1.3、§10.1、§15）

- `eval_execute_stream`、多文件 TS、工作区、导出、SAPI 索引、Skill 示例集。
- 逐次审批、非管理员使用、沙箱隔离、运行时内存配额。
- 订阅持久化、跨重启存活。
- 多世界命名空间。

## Risks

| 风险 | 处理 |
|---|---|
| `script_eval` 在客户端托管世界不可用 | P0 先在目标环境验证；失败则停止后续实现，把结论写回设计文档 |
| eval 内直接订阅不可用 | 不影响交付，静态注册表是主路径 |
| 阻塞代码无法协作取消 | 客户端世界不可调 watchdog；文档写明可能卡死托管客户端，不承诺强制中断 |
| 反向命令请求与当前执行嵌套 | 设独立超时；失败时 `ctx.cmd` 返回结构化错误，不重试 |
| Host 与 Addon guards 漂移 | 共享规则文件 + 共享夹具，CI 两侧都跑 |
| 世界未加载 / `/reload` 后旧回调残留 | 就绪判定 + generation 失效 + playerLeave 清理；顶层不碰非 early-execution API |
| 定时器在 reload 后触发已废弃代码 | `ctx.after` 校验 generation，执行取消时清理 |

## Acceptance Criteria

- [ ] 所有离线测试通过：`pytest`、`cd MCBE-AI-Agent-addon && pnpm test`。
- [ ] `pnpm protocol:check` 通过；`pnpm build` 在本机可完成。
- [ ] 非管理员、未开启、超限、guards 拒绝四条路径都在 Host 侧拦截且不发请求。
- [ ] 世界未就绪、`/reload`、玩家离开三条生命周期路径有明确处理与测试。
- [ ] 客户端托管世界的 P0/P1 结果记录在 `docs/dev/dynamic-js-probe.md`；BDS 行为未验证时明确标注。
- [ ] `CLAUDE.md`、`config.example.json`、`python cli.py info` 三处一致。
- [ ] 第三方代码的版权头与 NOTICE 存在。
