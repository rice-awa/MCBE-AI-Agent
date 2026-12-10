# 执行器闭环技术设计

## 0. 与设计文档的对应关系

实现时按主题回查 `docs/mcbe-dynamic-js-eval.md`：

| 本设计章节 | 设计文档 |
|---|---|
| 1 模块划分 | §3（当前基线）、§6.1（Addon 目录）、§7（Host 实现） |
| 2 生命周期 | §6.12（脚本生命周期） |
| 3.1 方法表 | §5.1（方法表） |
| 3.2 执行模型 | §5.2（`eval_execute`）、§5.3（信封）、§6.5（注入）、§6.11（webpackIgnore） |
| 3.3 结果裁剪 | §6.8 |
| 3.4 订阅 | §5.5、§6.9 |
| 3.5 取消与超时 | §5.6、§11.2 |
| 3.6 错误原因 | §4.6、§5.9 |
| 4.1–4.4 Host 契约与工具 | §5.9、§7.1–§7.6 |
| 4.5 审计 | §7.7 |
| 5 配置 | §13 |
| 6 测试 | 设计文档 §14（分阶段验证） |
| 7 失败与回滚 | §11、§12 |

本文与设计文档冲突时，先改 PRD 与设计文档，再改实现，不静默取舍。

## 1. 模块划分

### Host（Python）

| 文件 | 改动 |
|---|---|
| `config/settings.py` | 新增 `DynamicJsConfig` 并挂到 `AgentConfig.dynamic_js`；`extra="forbid"`、数值范围校验 |
| `config.example.json` | 同步默认配置 |
| `services/agent/contracts.py` | `DynamicCodeStatus` / `DynamicCodeOutcome` / `DynamicCodeGateway` / `DynamicCodeBinding` |
| `services/agent/tools/deps.py` | 新增 `dynamic_js: DynamicCodeGateway` |
| `services/agent/tools/dynamic_js.py` | `execute_js` / `subscribe_js` / `unsubscribe_js` / `list_js_subscriptions` |
| `services/agent/tools/manager.py` | `from_settings` 在 `dynamic_js.enabled=false` 时把四个工具并入 disabled 集合 |
| `services/agent/dynamic_js/__init__.py` | 导出规则加载与检查函数 |
| `services/agent/dynamic_js/guards.py` | 读共享规则文件、Python 侧 tokenizer、`check_code` / `check_subscription` |
| `services/gateway/dynamic_code.py` | `V2DynamicCodeGateway`：开关/管理员/体积/guards/协议调用/异常映射/审计 |
| `services/gateway/auth.py` | 从 `broadcast.py` 迁入 `is_admin` |
| `services/gateway/business.py` | 注册 `host.command.request`，复用 `command_policy` 与 `WorldGateway` |
| `services/gateway/server.py` | 构造并暴露 `V2DynamicCodeGateway` |
| `cli.py` | 绑定 `DynamicCodeBinding`、启动日志、`info` 输出 |
| `tests/test_dynamic_js_guards.py` 等 | 见第 6 节 |

### Addon（TypeScript）

```
MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/
├── index.ts              # registerEvalCapabilities(registerCapability)
├── lifecycle.ts          # ready / generation / assertWorldReady / markWorldReady
├── guards.ts             # tokenizer + 规则判定
├── guards.rules.json     # 与 Host 共用的规则文件
├── runtime.ts            # 注入、new Function、结果信封、裁剪
├── execute.ts            # eval_execute / eval_cancel
├── subscriptions.ts      # eval_subscribe / unsubscribe / registry / playerLeave 清理
├── timers.ts             # tick 定时器映射与 per-generation 清理
├── stack.ts              # <input>:N 还原
└── probe.ts              # eval_ping 的 lazy 探测
```

`bootstrap.ts` 的 `configureProduct()` 末尾追加 `registerEvalCapabilities(registerCapability)` 与 `markWorldReady()`。

## 2. 生命周期

### 2.1 时序

```
模块加载（只建常量、注册能力）
  → startAddon(configureProduct)
  → SDK：世界加载完成
  → configureProduct()
      ├ 注册产品能力（含 eval_*）
      ├ 注册 playerLeave 清理
      └ markWorldReady()：ready=true, generation++
  → MCBEWS/2 协商 → READY_V2
  → host.ready 通知 → Addon bind client
  → Host 发起 eval_* 请求
```

### 2.2 规则

- 模块顶层禁止：`world.getAllPlayers()`、`world.getDimension()`、`world.getDynamicProperty()` 等非 early-execution 调用；禁止顶层 `await import("@minecraft/server")`。
- `world.afterEvents` 是 early-execution-readable，`playerLeave` 可以在 `configureProduct()` 内订阅；是否提前到模块顶层由稳定性决定，一期放在 `configureProduct()`。
- `assertWorldReady()`：`ready` 为 false 时尝试一次 `world.getAllPlayers()`；成功则置位。失败返回 `WORLD_NOT_READY`。
- `eval_ping` 的探测（`new Function`、直接订阅）在首次调用时执行并缓存；返回 `world_ready`。
- 所有异步回调携带创建时的 generation：订阅 handler、`ctx.after`、取消器。运行前比对，不匹配直接返回。
- `/reload`：模块重新执行 → generation 递增；旧订阅由引擎清空，旧定时器即使触发也会被 generation 拦住。
- 关服/卸载：不持久化订阅与定时器。

### 2.3 与 Host 的关系

Host 不感知 addon 的世界就绪状态；能力被调用时若未就绪，Addon 返回 `WORLD_NOT_READY`，Host 映射为 `UNAVAILABLE` 并提示"世界尚未就绪"。这是正常失败，不重试。

## 3. Addon 能力契约

### 3.1 方法表

| 方法 | params | result |
|---|---|---|
| `eval_ping` | `{}` | `{ok, eval_available, direct_subscribe, world_ready, mode_supported}` |
| `eval_execute` | `{code, mode?, grants?, player?, timeout_ms?, notify_risk?}` | `{ok, value_preview?, value_type?, ticks, truncated?, logs?, frames?, error?, reason?}` |
| `eval_subscribe` | `{key, signal, code, owner, max_subscriptions?}` | `{ok, key, signal, active, evicted?}` |
| `eval_unsubscribe` | `{key, owner}` | `{ok, key, removed}` |
| `eval_registry` | `{}` | `{ok, size, entries}` |
| `eval_cancel` | `{id}` | `{ok, cancelled}` |

所有失败都返回能力信封；协议层 `error` 只用于传输/校验/派发失败。

### 3.2 `eval_execute` 执行模型

模式 B（默认）：

```ts
const keys = Object.keys(mc).join(",");
const runner = new Function(
  "__ctx", "__mc",
  `"use strict";
   const {${keys}} = __mc;
   return (async () => {
${code}
   })();`
) as (ctx: Ctx, mc: typeof import("@minecraft/server")) => Promise<unknown>;
```

- `mc` 在 handler 内 `await import("@minecraft/server" /* webpackIgnore: true */)`，不在顶层缓存。
- 解构语句让 `world` / `system` / `ItemStack` 等名字可直接使用，同时保持 strict 模式。
- 模式 A（`mode:"expr"`）：`new Function(\`{${keys}}\`, "return (eval(...))")(mc)`，不支持 `return` / `await`。

`ctx` 实现：

| 成员 | 实现要点 |
|---|---|
| `request_id` | 当前协议 id |
| `log` | 收集到数组；20 条 × 200 字符，超限丢最老 |
| `repeat(n, fn)` | `n` 截断到 256；每轮检查 `cancelled` 与 generation |
| `after(ticks, fn)` | `system.runTimeout`；登记到当前执行的定时器集合；运行前检查 generation 与取消 |
| `grant(name)` | 读本次 grants |
| `cmd(command)` | `context.client.request("host.command.request", {command, player, request_id})`；仅 `grants` 含 `command` 时注入 |

安全细节：

- `runCommand` 不注入；代码里出现标识符被 guards 拒。
- `context.client` 不注入用户代码；`ctx.cmd` 是唯一反向调用入口，绑定 `player` 与 `request_id`，用户代码无法伪造。
- `eval` / `Function` 不注入，且 guards 拒绝其标识符。

### 3.3 结果裁剪

| 字段 | 上限 | 超限 |
|---|---|---|
| `value_preview` | 2048 B | 截断 + `truncated:true` |
| `logs` | 20 条 × 200 字符 | 丢最老 |
| `frames` | 8 | 截断 |
| `stack_preview` | 1024 B | 截断 |
| 整个 result | 4096 B | 只留 `value_preview` + `reason` + `ticks` |

序列化用 `JSON.stringify`；`undefined` / 函数 / 循环引用分别给 `"undefined"` / `"[function]"` / `"[unserializable]"`。

### 3.4 订阅

- `resolveSignal(signal)`：只解析 `world.afterEvents.*` 与 `system.afterEvents.*`；不存在 → `UNKNOWN_SIGNAL`；`beforeEvents` → `BEFORE_EVENTS_UNSUPPORTED`。
- handler 编译：`new Function("{keys}", "__ev", "__ctx", code)(mc, ev, ctx)`，与执行器同一注入方式。
- 注册表：

```ts
type Entry = {
  key: string; signal: string; owner: string; hits: number;
  unsub: () => void; generation: number; lastNotifyTick: number;
};
```

- `key` 幂等；上限 32，超出淘汰最老并返回 `evicted`。
- 回调 `try/catch`；异常记录 `lastError`，不冒泡。
- 命中通知：`context.client.notify("eval_event", {key, signal, hits})`；同 key 每 tick 最多 1 条。
- `playerLeave`：删除 `owner === "player:" + name` 的条目。
- generation 不匹配的 handler 直接返回，不解绑（由 reload 统一清空）。

### 3.5 取消与超时

- `activeExecutions: Map<string, Execution>`，`Execution` 含 `cancelled`、`generation`、`timers`。
- `eval_cancel {id}`：置 `cancelled=true`，清理该执行的定时器，返回 `{ok,cancelled:true}`。
- 执行结束（成功/失败）在 `finally` 中移除。
- 超时由 Host 的请求截止 + Addon 检查点共同实现；客户端世界没有可调 watchdog，阻塞代码可能卡死托管客户端，文档写明这一限制。

### 3.6 错误原因

`RUNTIME_ERROR`、`SYNTAX_ERROR`、`WATCHDOG_INTERRUPTED`、`OOM`、`BUSY`、`GUARD_REJECTED`、`UNKNOWN_SIGNAL`、`BEFORE_EVENTS_UNSUPPORTED`、`EVAL_UNAVAILABLE`、`WORLD_NOT_READY`、`CANCELLED`、`CODE_TOO_LARGE`。

## 4. Host 契约与流程

### 4.1 契约

```python
class DynamicCodeStatus(StrEnum):
    EXECUTED = "executed"
    REJECTED = "rejected"
    DISABLED = "disabled"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"

@dataclass(frozen=True, slots=True)
class DynamicCodeOutcome:
    status: DynamicCodeStatus
    value_preview: str = ""
    value_type: str = ""
    logs: tuple[str, ...] = ()
    frames: tuple[str, ...] = ()
    message: str = ""
```

`DynamicCodeBinding` 与 `WorldBinding` 同构：未绑定时返回 `UNAVAILABLE`。

### 4.2 Gateway 流程

1. `enabled` 为 false → `DISABLED`（正常情况下工具未注册，这里是兜底）。
2. `is_admin(settings, player_name)` 为 false → `REJECTED` + 审计 `reject`。
3. 代码字节数 > `max_code_bytes` → `REJECTED`（`CODE_TOO_LARGE`）。
4. Host guards 拒绝 → `REJECTED`（`GUARD_REJECTED`）。
5. `grants = ["world_write"]`，`allow_commands=true` 时再追加 `["command"]`；模型不可指定。
6. `asyncio.timeout(timeout_ms / 1000 + 1)` 包裹 `bridge.request`；超时后 best-effort `eval_cancel`。
7. 异常映射：

| 异常 | 状态 | 说明 |
|---|---|---|
| `RequestTimeoutError` / `asyncio.TimeoutError` | `UNKNOWN` | 可能已执行，不重试 |
| `RequestClosedError` / `NegotiationError` | `UNAVAILABLE` | 未执行 |
| `RemoteCallError` | `REJECTED` / `UNAVAILABLE` | 按 code；`TIMEOUT` → `UNKNOWN` |
| `FrameTooLargeError` | `REJECTED` | 不再重试同一份代码 |
| 其他异常 | `UNAVAILABLE` | 记 exception |

8. 能力信封 `ok=false` → 按 `reason` 映射；`WORLD_NOT_READY` / `EVAL_UNAVAILABLE` → `UNAVAILABLE`。
9. 成功 → `EXECUTED`，携带 preview / logs / frames。

### 4.3 工具

| 工具 | 参数 | 说明 |
|---|---|---|
| `execute_js` | `code`, `mode="function"` | 一次性执行；docstring 写明可用全局、禁 import/裸循环、结果上限 |
| `subscribe_js` | `key`, `signal`, `code` | owner 强制 `player:<deps.player_name>` |
| `unsubscribe_js` | `key` | 只允许本玩家 owner 的 key |
| `list_js_subscriptions` | 无 | 调 `eval_registry` 后按 owner 过滤 |

工具层不做身份分支：`player_name` 只来自 `AgentDeps`。

### 4.4 命令反向通道

`business.py` 注册 `host.command.request`：

```python
async def _handle_command_request(self, _name, payload, context):
    command = payload.get("command")
    player = payload.get("player")
    # 校验 connection 与 player 归属、admin、denylist
    denied = find_denied_command(command, self._settings.agent.command_denylist)
    if denied:
        return {"ok": False, "reason": "COMMAND_DENIED", "message": f"命令被拒绝：{denied}"}
    outcome = await self._world.run_command(connection_id, player, command=command, executor=CommandExecutor.ADDON)
    return {"ok": outcome.status is CommandStatus.OK, "output": outcome.output, "success_count": outcome.success_count}
```

- `WorldGateway` 通过晚绑定注入 `HostBusiness`，避免复制 `run_world_command` 逻辑。
- 校验 `payload.player` 是连接内已认证玩家；不允许空或他人。
- 嵌套请求超时 5 s；失败只回结构化错误，不重试。

### 4.5 审计

- 路径：`agent.dynamic_js.audit_file`；目录不存在时启动失败。
- 字段：`ts` / `kind` / `player` / `connection_id` / `code_hash` / `mode` / `grants` / `ok` / `reason` / `ticks` / `bytes` / `frames`。
- `code_hash = sha256(code)[:16]`；不存代码。
- 写失败 `logger.warning("dynamic_js_audit_failed", ...)`。

## 5. 配置

```python
class DynamicJsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    max_code_bytes: int = Field(default=16384, ge=1, le=16384)  # 与 Addon MAX_CODE_BYTES 一致
    timeout_ms: int = Field(default=3000, ge=100, le=3000)
    max_subscriptions: int = Field(default=32, ge=1, le=256)
    guards_file: Path = Path("MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json")
    audit_file: Path = Path("data/dynamic_js_audit.jsonl")
    notify_risk: bool = True
    allow_commands: bool = True
```

- 启动时 `guards_file` 必须存在且可解析；否则 `serve` 在监听前退出。
- `audit_file` 的父目录必须存在。
- `enabled=true` 时 `cli.py info` 与启动日志打印风险行。

## 6. 测试

### pytest

- `tests/test_dynamic_js_guards.py`：读共享夹具，逐条断言；Host/Addon 夹具同一份。
- `tests/test_dynamic_js_gateway.py`：假 bridge 记录调用；断言非管理员、关闭开关、超大代码、guards 拒绝时**没有** `request`；异常映射；审计行。
- `tests/test_dynamic_js_tools.py`：四个工具的 schema 与结果形状；`AgentDeps` 身份绑定；`ToolManager` 开关。
- `tests/test_dynamic_js_config.py`：默认值、非法值、路径校验、`info` 输出。
- `tests/test_admin_role.py`（或并入广播测试）：`is_admin` 迁移后行为不变。

### vitest

- `guards.test.ts`：与 pytest 同一夹具；tokenizer 对字符串/注释/模板/正则的处理。
- `lifecycle.test.ts`：未就绪返回、generation 失效、ping 缓存。
- `subscriptions.test.ts`：幂等、上限淘汰、未知信号、beforeEvents、playerLeave 清理、异常吞掉。
- `execute.test.ts`：模式 A/B、返回值、异常栈过滤、裁剪边界、取消。
- `timers.test.ts`：tick 映射、generation 拦截、数量上限。

### 测试夹具

`tests/fixtures/dynamic_js_guards.json`：

```json
{
  "allowed": ["for (const x of xs) {}", "ctx.repeat(3, () => {})", "const s = \"while (true)\";"],
  "rejected": ["while (true) {}", "eval(\"1+1\")", "import x from \"y\"", "globalThis.x = 1", "for (;;) {}"]
}
```

Addon vitest 通过相对路径读取同一文件；若跨包读取不便，构建脚本复制到 addon `tests/fixtures/` 并在 CI 校验两份一致。

## 7. 失败与回滚

- 关闭 `enabled`：工具不注册；已注册的能力仍在 addon 内，但 Host 不会调用。
- `script_eval` 不可用：`eval_ping` 报 `eval_available=false`；工具返回 `UNAVAILABLE`，不假装成功。
- 反向命令通道异常：`ctx.cmd` 返回 `{ok:false}`，不影响其余 API；必要时关闭 `command` grant。
- 回滚代码：移除 manifest capability、删除 `capabilities/eval/`、移除工具注册即可；无持久化状态。

## 8. 未决与实测项

| 项 | 现状 | 验证方式 |
|---|---|---|
| `script_eval` 在客户端托管世界可用 | 未实测 | P0：`eval_ping`（目标环境） |
| eval 内直接订阅事件 | 未实测 | P0：`eval_ping.direct_subscribe` |
| `world.getAllPlayers()` 在未就绪时抛错形态 | 未实测 | P0：加载早期观察 + 日志 |
| 阻塞代码在客户端世界的实际表现（卡死 / 崩溃 / 恢复） | 不可调 watchdog，只有 BDS 经验 | P0：故障注入，谨慎操作 |
| 反向请求在 addon 执行中的嵌套时序 | 设计可行，未实测 | P1：`ctx.cmd` 实机 |
