# 程序级技术设计：动态 JS 执行

本文件只定义跨子任务的边界、契约与数据流；执行器内部细节见子任务 1 的 `design.md`。

## 1. 组件与边界

```
Minecraft 客户端
      │ chat / DDUI
      ▼
AgentApplication ── tools ──► DynamicCodeGateway (services/gateway/dynamic_code.py)
      │                              │
      │                              ├─ guards（Host 侧，读共享规则文件）
      │                              ├─ 管理员门禁（is_admin，来自 auth）
      │                              ├─ workspace / compiler（子任务 2）
      │                              ├─ export（子任务 3）
      │                              └─ audit（JSONL）
      │                              │
      │                              ▼
      │                        MCBEWS/2 V2Bridge.request
      │                              │
      │                              ▼
      │                        Addon: capabilities/eval/*
      │                         ├─ 注入 + new Function / eval
      │                         ├─ 订阅注册表
      │                         ├─ tick 定时器
      │                         └─ 栈还原 / 结果裁剪
      ▼
Pydantic AI Agent
```

约束沿用现有分层：

- Agent 工具不导入 SDK DTO、不直接构建分片；工具只依赖 `services/agent/contracts.py` 里的 Protocol。
- Gateway 负责身份、管理员判定、协议调用与异常分类。
- Addon 不读取 Host 配置；准入规则以共享 JSON + 共享测试用例对齐。
- 长文本下行仍走 SDK delivery；动态代码的结果回传走 v2 response，不经过 tellraw 分片。

## 2. 关键流程

### 2.1 一次性执行

1. 模型调用 `execute_js(code, mode?)`；`AgentDeps` 提供 `connection_id` 与 `player_name`。
2. 工具调用 `DynamicCodeGateway.execute(...)`。
3. Gateway 检查开关、管理员身份、代码体积、Host 侧 guards；任一失败返回结构化状态，不发请求。
4. `V2Bridge.request(connection_id, "eval_execute", params)`；超时 5 s 内。
5. Addon 复检 guards，构造注入环境，执行并裁剪结果。
6. Gateway 把能力信封映射为 `EvalOutcome`，写审计，返回给工具。

### 2.2 事件订阅

1. 模型调用 `execute_js` 传入 `subscribe` 意图，或使用独立工具参数（子任务 1 决定最终形态）。
2. Host 调 `eval_subscribe`，params 包含 `key`、`signal`、`code`、`owner`。
3. Addon 以静态注册表保存 handler body；`key` 幂等，超限淘汰最老。
4. 事件触发时在 addon 内执行 handler，异常吞掉并计数；命中通过 `eval_event` notification 推给 Host（按 key 限流）。
5. `eval_unsubscribe` / 玩家离开 / `/reload` 清理。

### 2.3 工作区编辑与编译（子任务 2）

1. 管理员或模型调用文件工具；Host 校验路径在 workspace 根内。
2. 写操作先获取世界级写锁；锁记录持有人与时间。
3. 编译请求 → esbuild（`bundle: true`、`format: "esm"`、`platform: "neutral"`、`@minecraft/*` external）。
4. 产物为单文件 JS，放入临时目录并记录 hash；随后按 2.1 执行。
5. 编译错误转成 `{file, line, column, message}` 返回，不执行。

### 2.4 导出（子任务 3）

- 纯使用：复制模板 manifest，写入编译产物与最小 scripts 入口，声明 `@minecraft/server` 依赖，生成 zip/目录。
- 开发：复制内置 `ts-starter` 结构，把工作区 `.ts` 放入 `scripts/`，生成 `package.json`、`tsconfig.json`、`just-scripts`/`esbuild` 脚本。
- 两种模式共享同一份编译产物，导出前再跑一次编译校验。

### 2.5 SAPI 查询（子任务 4）

- 索引构建脚本读取本地 `node_modules/@minecraft/server` 的 d.ts 或仓库内固定副本。
- 查询工具按符号名/关键词返回签名、成员、枚举与示例片段，单次结果限 2–4 KiB。
- 示例集放在 prompts 或独立文件中，按需注入，不常驻系统提示。

## 3. 跨子任务契约

### 3.1 Gateway 协议（`services/agent/contracts.py`）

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
    def as_tool_result(self) -> dict[str, object]: ...
```

`AgentDeps` 增加 `dynamic_js: DynamicCodeGateway`，与 `snapshots` / `world` / `wiki` 同级。

### 3.2 能力命名与信封

- Addon 能力：`eval_ping`、`eval_execute`、`eval_subscribe`、`eval_unsubscribe`、`eval_registry`、`eval_cancel`。
- Host 反向能力：`host.command.request`（`ctx.cmd` 的校验与执行通道）。
- 所有能力结果使用 `{ok: bool, ...}` 信封；协议层 `error` 只承载传输/校验/派发失败。
- 失败原因放 `reason`：`RUNTIME_ERROR`、`WATCHDOG_INTERRUPTED`、`OOM`、`BUSY`、`GUARD_REJECTED`、`UNKNOWN_SIGNAL`、`BEFORE_EVENTS_UNSUPPORTED`、`DISABLED`、`NOT_ADMIN`。

### 3.3 共享准入规则

- 规则文件：`MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json`。
- Host 通过 `agent.dynamic_js.guards_file` 指向同一文件；缺失或格式非法时 `serve` 启动失败。
- 共享测试夹具：`tests/fixtures/dynamic_js_guards.json`，pytest 与 vitest 都读取，覆盖字符串/注释/正则字面量/模板字符串。

### 3.4 配置形状

```json
{
  "agent": {
    "dynamic_js": {
      "enabled": false,
      "max_code_bytes": 16384,
      "timeout_ms": 3000,
      "max_subscriptions": 32,
      "guards_file": "MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json",
      "audit_file": "data/dynamic_js_audit.jsonl",
      "notify_risk": true,
      "allow_commands": true,
      "workspace_dir": "data/workspaces",
      "max_workspace_bytes": 1048576,
      "compile": {
        "enabled": true,
        "timeout_seconds": 20.0,
        "esbuild_path": "esbuild"
      }
    }
  }
}
```

子任务 1 只实现 `enabled` / `max_code_bytes` / `timeout_ms` / `max_subscriptions` / `guards_file` / `audit_file` / `notify_risk`；其余字段在对应子任务加入，起步阶段不预留空字段。

### 3.5 审计

一行一条 JSONL，默认 `data/dynamic_js_audit.jsonl`：

```json
{"ts":"...","kind":"execute","player":"rice","connection_id":"...","code_hash":"...","mode":"function","grants":["world_write"],"ok":true,"reason":null,"ticks":1,"bytes":184,"frames":0}
```

订阅、取消、拒绝各有 `kind`。审计写入失败只记日志，不改变执行结果。

### 3.6 脚本生命周期契约

SAPI 的分层执行权限决定了初始化顺序不能随便：

- `world.afterEvents` 标注为 early-execution-readable，可以在世界加载前订阅；`world.getAllPlayers()`、维度查询等世界方法没有该标记，只能在加载后使用。
- 当前 addon 的 `main.ts` 调用 `startAddon(configureProduct)`，注释明确 `configureProduct` 在世界加载后、bridge 接纳服务器前执行。eval 能力注册放在这里，因此能力被调用时世界已就绪。
- 仍然要防御：`lifecycle.ts` 维护 `ready` 与 `generation`；模块顶层不调用非 early-execution API，不缓存 `@minecraft/server` 的模块对象；handler 入口做 `assertWorldReady()`，未就绪返回 `WORLD_NOT_READY`。
- `/reload` 会重新执行模块并清空事件订阅；`generation` 递增使旧定时器与旧回调失效。`ctx.after`、订阅 handler、取消器都必须在运行前校验 generation。
- `eval_ping` 的能力探测 lazy 执行，不在模块加载时跑；`world.afterEvents.worldLoad` 只用于防御性置位，不能用来回溯观察已经发生的加载。

## 4. 安全模型

| 层 | 控制 |
|---|---|
| 开关 | `agent.dynamic_js.enabled=false` 默认；关闭时工具不注册 |
| 身份 | `is_admin(settings, player_name)`；`dev_mode` 视为管理员；non-admin 在 Host 侧拒绝 |
| 体积 | 代码 16 KiB；订阅 32；日志 20×200；结果 4 KiB；工作区 1 MiB |
| 执行 | 禁 `eval`/`Function`/`import`/`export`/`while`/`do`/`for(;;)`/`globalThis`/`process`/`require` |
| 写世界 | `world_write` grant，由管理员身份兜底；不提供逐次审批 |
| 命令 | `ctx.cmd` 反向请求 `host.command.request`，Host 用 `command_policy` 检查 denylist 后执行 |
| 兜底 | 客户端世界无 watchdog 可调，靠禁裸循环与上限；`/reload` 清空全部订阅 |
| 审计 | 每次执行、订阅、取消、拒绝都落盘 |

明确不做的：内存配额、指令中断、真实沙箱。文档与 PRD 必须保留这句话。

## 4.1 部署形态与 BDS 扩展点

本期目标环境是**普通 MCBE 客户端托管的世界**（单人 / LAN），Host 与加装行为包都运行在托管客户端所在机器上。由此产生的约束：

- 没有 `server.properties`：`script-watchdog-*` 的 hang / spike / memory / shutdown 参数都不可调；死循环的后果是托管客户端卡死或世界异常，不能承诺"只中断本次 tick"。
- `@minecraft/server-net` 仅 BDS 可用：本期只走 `packet_v2`；大代码与二进制结果没有替代通道。
- 世界标识：客户端世界拿不到稳定的 level id，`server_id` 默认 `default`；多世界分桶留给 BDS / 多实例部署。
- 玩家规模：单客户端托管世界通常只有少量玩家，管理员判定仍走 `auth.admins` / `dev_mode`，与 BDS 的 op 无关。

后期 BDS 扩展点（本期不实现，但契约不得堵死）：

| 扩展 | 接口位置 | 说明 |
|---|---|---|
| `server-net` 大代码通道 | 传输层；`eval_execute` 参数与方法名不变 | 只替换承载方式，Host 工具与 Addon 能力契约不变 |
| watchdog 调参 | BDS `server.properties` | 可在 BDS 上放宽阈值、关闭 shutdown；不影响客户端世界的严格限制 |
| 多世界 / 专用服务器 | `server_id` 分桶 + 工作区目录 | 工作区与导出按 `server_id` 隔离，不改方法契约 |
| 多玩家规模 | 管理员白名单 | 仍然只有管理员可执行 |

明确不做的：为 BDS 预留空接口、双传输栈、运行时探测后自动切换。扩展点是"契约不变"，不是"现在写两套代码"。

## 5. 数据布局

```
data/
├── workspaces/<server_id>/        # 每个世界一个工作区（子任务 2）
│   ├── src/                       # 模型可写 .ts
│   ├── .lock                      # 写锁元数据（持有人、时间）
│   └── build/                     # 编译产物（可清理）
└── dynamic_js_audit.jsonl         # 审计
```

`server_id` 默认取配置里的部署标识；未配置时用 `default`。多世界并发不在本期。

## 6. 许可证与归属

- 复制/改写的 Jayly 文件在文件头保留原版权声明与仓库链接。
- `timers.ts` 按文件内 MIT 声明单独归属，不套用 GPL 段落。
- 新增 `NOTICE`：列出 `JaylyDev/interpreter`（GPL-3.0）与 `JaylyDev/GametestDB` timers（MIT）。
- GPLv3 §13 允许与 AGPLv3 组合；组合后的新增代码按仓库 AGPL-3.0-or-later 分发。

## 7. 失败与回滚

- 能力未协商 / 断线：`UNAVAILABLE`，不重试有副作用的执行。
- 超时：`UNKNOWN`（可能已执行），Host 明确提示；不自动重发。
- `script_eval` 不可用：`eval_ping` 返回 `eval_available=false`；工具报告不可用，任务回到设计结论。
- 关闭开关或回滚代码：删除工具注册与能力注册即可，addon 不依赖状态持久化；`/reload` 清理订阅。
- 工作区与导出子任务失败不影响执行器：各自有独立配置开关与测试。

## 8. 子任务依赖与实施顺序

1. 执行器闭环（P0 探针优先）→ 2. TS 工作区 → 3. 导出；4. SAPI 索引可与 2/3 并行，但排在执行器之后。
2. 每个子任务完成时更新 `CLAUDE.md` 与对应 spec，父任务在全部子任务完成后统一复核契约。
