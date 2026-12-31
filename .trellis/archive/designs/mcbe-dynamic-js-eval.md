# MCBE 动态 JS 执行设计文档

> 历史草案。现行实现见[动态 JS 链路](../../spec/backend/runtime-architecture.md#动态-js-链路)。

> LLM 生成 JS → Host 通过 MCBEWS/2 request 下发 → Addon 用 `eval` / `new Function` 执行 → response / stream 回传
>
> 状态：草案 / 待实测（P0 未在目标环境「普通 MCBE 客户端托管世界」上跑过之前，本文所有"可行"都是文档与源码层面的结论）
> 更新：2026-12-10
> 基线：`mcbe-ai-agent` master@338d2a3（addon 2.7.0）、`mcbe-ws-sdk` 0.4.1、普通 MCBE 客户端托管世界（单人 / LAN，游戏版本待补）、`@minecraft/server` 2.8.0、`min_engine_version` 1.21.80
> 部署边界：本期不依赖 BDS。BDS 专属能力（`server.properties` watchdog 调参、`@minecraft/server-net`）不在一期范围，只保留后期扩展点。
> 合并来源：早期 v0.2（MCBEWS/1 + 自造 `mcbews:eval_submit`）与 v3（按协议 manifest 推演，误以为 Addon 要自建承载层）。协议细节一律以 SDK 0.4.1 源码与 `profiles/mcbews_v2/manifest.json` 为准，不沿用前两版推演出来的字段。

---

## 0. 结论

技术上可行，而且比早期两版设想的省力：**codec、分片、重组、协商、流、能力注册，SDK v0.4.1 已经全部实现**。Addon 侧通过 `registerCapability` / `registerV2Stream` 接入，Host 侧通过 `V2Bridge.request` / `stream` / `notify` 调用。

剩下的工作量就是四件事：

1. manifest 加 `"capabilities": ["script_eval"]`；
2. 写一个受控执行器（guards + 注入 + 定时器 + 栈还原 + 结果裁剪）；
3. 注册四到七个 `eval_*` 方法；
4. Host 侧加工具、管理员门禁、准入复检与审计。

协议层不需要写一行新代码，也不需要新增任何 wire 常量。真正的工程量在**执行侧受控**，不在"能不能跑"。

目标运行环境是普通 MCBE 客户端托管的世界（单人 / LAN），不依赖 BDS；BDS 专属能力留作后期扩展。

但必须先做 P0：`script_eval` 打开后 `eval` 是否可用，只有实机能证明。本文所有协议细节已验证对应 SDK 0.4.1，执行侧行为未实机验证。

---

## 1. 背景与目标

### 1.1 现状

现有能力是"预定义工具"：执行命令、读玩家快照、查背包、找实体、放方块。每加一个能力都要改 addon、重新构建、重新部署。

本设计要验证的是：让 LLM 直接写 JS，在 addon 里当场执行，把"改代码"变成"改数据"。

### 1.2 目标

- G1：LLM 输出的 JS 片段在 addon 侧执行，拿到返回值 / 错误 / 日志。
- G2：执行环境可访问 `@minecraft/server` 核心对象（world / system / 玩家 / 实体 / 方块 / 物品）。
- G3：支持事件订阅，可注册、可覆盖、可清理，不重复叠加。
- G4：单次执行有体积、时长、能力边界，出问题不拖垮服务器。
- G5：全链路可审计：谁、何时、让模型执行了什么代码、结果如何。

### 1.3 非目标

- N1：不做强隔离沙箱（物理上做不到，见第 10 章）。
- N2：不支持任意 npm 包 / 第三方模块。
- N3：不替代结构化工具；低风险场景仍走 DSL。
- N4：不面向 Marketplace 发布。

---

## 2. 可行性依据

### 2.1 事实表

| 事实 | 说明 | 来源 |
|---|---|---|
| `eval` 默认禁用 | 未声明 capability 时 `typeof eval === "undefined"`，`new Function(...)` 抛 `Function from string is not supported` | 社区对 BDS 1.26.51.1 的运行时探测（JSPrismarine research） |
| 官方开关存在 | manifest 根加 `"capabilities": ["script_eval"]` 后 `eval()` 与 `Function()` 可用 | Bedrock Wiki「Engine Environment」；minecraft.wiki「Manifest.json」 |
| BDS 同样支持 | 1.19.40 更新说明明确写道：BDS 上 `eval()`/`Function()` 必须在 manifest 中显式开启 | minecraft.net 1.19.40 更新日志 |
| 客户端托管世界是否同样生效 | `capabilities` 是包级声明，但单人 / LAN 客户端托管世界上的实际行为未实测 | 待 P0 |
| 有开源先例 | JaylyDev/interpreter（GPL-3.0，22★）就是靠这个机制做游戏内 REPL | 源码已核对 |
| 引擎是 QuickJS（Bellard 线） | 语言级别约 ES2023，无 `Intl`、无 Iterator Helpers、无 `Float16Array` | 官方二进制字符串 + 社区探测；客户端托管世界未单独实测 |
| 缺失全局 API | 无 `setTimeout` / `setInterval` / `fetch` / `WebAssembly` / `queueMicrotask` / `structuredClone` | 同上 |
| 栈里能看到用户代码行号 | eval 帧格式为 `at <anonymous> (<input>:3)`，可正则提取 | Jayly 源码 `errorStackFilterInternalCalls` 实测验证 |
| Bedrock 无 `TextEncoder` | 量 UTF-8 字节要用 SDK 的 `utf8ByteLength()` | 现有 addon 代码与 SDK `bridge/chunking` |

**未验证**：`script_eval` 在普通 MCBE 客户端托管世界上的实际行为、QuickJS 版本细节、`@minecraft/server` 2.8.0 下各 API 的可访问性。P0 要补。BDS 上的行为同样未实测，但本期不以 BDS 为基线。

### 2.2 社区先例与可借鉴的设计

**JaylyDev/interpreter（GPL-3.0，最贴近的参考）**，核心 5 个文件：`runtime-js.ts`、`timers.ts`、`index.ts`、`is-operator/index.ts`、`properities.ts`。

值得学的设计：

1. **解构注入 + 直接 eval**：把所有模块导出摊平成一个对象，用 `new Function("{a,b,c}", ...)` 的解构参数注入，再在函数体内 `eval`。这样 `world`、`system`、`ItemStack` 等名字直接可用，不需要模型写任何 import。
2. **错误栈过滤**：正则匹配 `at <input>:N`，只保留用户代码帧，丢掉 addon 内部帧。
3. **模块按平台探测**：`server-net`、`server-admin`、`server-editor` 用 `try { await import() } catch {}` 包起来，在 BDS 上有、在 Realms/客户端上没有，代码自动降级。
4. **权限门禁**：`player.isOp()` 才允许执行。简单粗暴但有效。
5. **持久化形态**：script block 存代码（32767 字符上限），startup/shutdown 脚本存世界数据，`/reload` 卸载。
6. **UI 层做输入**：ModalForm 多行输入 + 代码高亮，体验接近 REPL。

要避开的坑：

1. `timers.ts` 的 `setTimeout` 用 `while (Date.now() < t)` **忙等**实现，会吃满 tick 并触发 watchdog spike。必须换成 `system.runTimeout`。
2. 它把 `eval` 放在 `new Function` 内的函数体里，顶层 `return` 不可用，模型写"返回值的脚本"会报语法错。
3. GPL-3.0 许可证：**只能学思路，不能拷代码**进本仓库。

**ForestOfLight/AddonAPIKit + OmniacDev/MCBE-IPC**：用 `scriptevent` 做类型化 RPC（endpoint 名字 + 参数模型 + 返回类型 + 异步返回）。值得借鉴的是命名与模型约定（`namespace:endpoint` 路由、参数/返回走统一模型、调用方 `await` 且超时结构化返回）。本项目的 v2 协议已经是 JSON-RPC 化，这部分思路已被 SDK 覆盖。

**Bedrock-OSS/minecraft-server-jest、ForestOfLight/minecraft-vitest-mocks**：在 Node/Jest/Vitest 里 mock `@minecraft/server`，让 addon 代码可以离线单测。对本项目的价值是**执行前离线预检**：LLM 生成的代码先在 Node 里用 mock 跑一遍（哪怕只 mock 几个 API），能提前抓住 `undefined.location` 这类低级错误。见第 16 章。

**bedrock-apis / jaylydev/scriptapi-docs**：把 `@minecraft/server` 的 d.ts 放进临时工程，用 `tsc --noEmit` 对生成代码做类型检查，能抓住 API 名写错、参数类型错、用了已删除的成员。代价是每次执行多几百毫秒，只在 strict 模式启用。见第 16 章。

**换引擎派（了解即可）**：`EndstoneMC/scripting-nodejs`（把 BDS 脚本引擎换成 Node.js）、`Wyze3306/AddonBridge`（PowerNukkitX + GraalJS）。一旦换引擎，eval 就是白送的，还能拿到完整 Node API；代价是脱离官方支持、跟着 BDS 版本升级踩坑。本设计不走这条路。

### 2.3 早期方案中被否决的做法

合并前两版时被推演否掉、后面不要再走的路：

| 做法 | 为什么否决 |
|---|---|
| MCBEWS/1 自造 `mcbews:eval_submit` / `mcbews:eval_result` | v1 线已从项目删除，只有 MCBEWS/2；自造事件与自造字段全部作废 |
| 应用层自己按字节切代码、自己写重组缓冲 | SDK `transport.fragment()` + `ReassemblyPool` 已实现；再切一层会和传输层打架 |
| Addon 手写协商 `MCBEWS2H/N/C/R/X` | SDK `router.enqueueOrHandle()` 已实现状态机；手写必与 SDK 冲突 |
| 能力名用点号 `eval.execute` | 与既有能力命名（`get_look_block`、`find_entities`、`run_world_command` 全是 snake_case）不一致 |
| 在 `new Function` 体里写 `import` | 语法不支持，必须 `await import()` |
| 用 `TextEncoder` 量字节 | Bedrock 运行时没有 `TextEncoder`，用 SDK 的 `utf8ByteLength()` |
| 用聊天前缀 / 旧 Runtime Harness 做审批 | 旧审批与 harness 已删除；本设计不做逐次审批，授权靠管理员门禁（见 7.4） |

---

## 3. 当前基线（实测）

### 3.1 三层结构

```
mcbe-ai-agent/                            # Host（Python）+ 产品 Addon（TS）
├── services/gateway/                     # 连接、协商、能力注册、业务方法
│   ├── agent_gateway.py                  # bridge.request(...) 调用 addon 能力、异常映射
│   ├── business.py                       # 注册 host.chat.submit / host.session.request / host.events
│   └── server.py                         # 装配
├── services/agent/tools/                 # 工具包（TOOL_REGISTRY 统一注册）
├── MCBE-AI-Agent-addon/                  # 产品 addon（不 vendor 协议代码）
│   ├── behavior_packs/MCBE-AI-Agent/manifest.json
│   └── scripts/
│       ├── bootstrap.ts                  # configureProduct()：注册产品能力
│       └── bridge/
│           ├── sdk.ts                    # 只做 re-export，转发到 SDK 源码
│           ├── hostClient.ts             # 反向调用封装（host.chat.submit 等）
│           ├── hostSync.ts               # host.events 流消费
│           └── capabilities/             # findEntities / getLookBlock
└── mcbe-ws-sdk/                          # 同级检出，主仓库不跟踪
    └── addon/scripts/
        ├── bootstrap.ts                  # startAddon / initializeEarly / initializeAfterWorldLoad
        └── bridge/
            ├── router.ts                 # registerCapability / registerV2Stream / getV2Endpoint
            ├── capabilityRegistry.ts     # CapabilityRegistry + CapabilityContext + V2CapabilityClient
            ├── reassembly.ts             # FragmentAssembler
            └── v2/{codec,transport,runtime,streams,assets}.ts
```

`MCBE-AI-Agent-addon/scripts/bridge/sdk.ts` 的注释写得很清楚：codec、transport、reassembly、negotiation 都在 SDK，产品代码不复制 wire 逻辑。

### 3.2 版本

| 项 | 值 |
|---|---|
| 宿主 Python 依赖 | `mcbe-ws-sdk==0.4.1`（`requirements.txt`；本地 venv 已安装 0.4.1） |
| Addon 协议源 | 同级 `mcbe-ws-sdk` checkout（**当前工作区未检出**，`pnpm build` 前必须补） |
| Addon 运行时 | `@minecraft/server` 2.8.0、`server-ui` 2.1.0、`server-gametest` 1.0.0-beta |
| addon manifest | `2.7.0`，`min_engine_version` 1.21.80，**尚无 `capabilities` 字段** |
| 宿主 HEAD | master@338d2a3 |

`pnpm build` 前会跑 `protocol:check`，要求 sibling SDK 源码在 `MCBEWS_SDK_SOURCE_DIR` 或 `../mcbe-ws-sdk/addon/scripts`，缺文件直接报错。所以本地要构建，先把 SDK 检出到同级。

### 3.3 SDK 已经提供的（不要重写）

| 能力 | 位置 |
|---|---|
| 消息校验与序列化 | `bridge/v2/codec.ts`（`encode`/`decode`/`validate`） |
| 分片（默认 400 B / 256 cp / 1024 B） | `bridge/v2/transport.ts` `fragment()` |
| 重组（TTL / 缓冲 / 墓碑 / 冲突） | `bridge/reassembly.ts` + `v2/transport.ts` `ReassemblyPool` |
| 协商（H/N/C/R/X） | `bridge/router.ts` `enqueueOrHandle()` |
| 能力注册与派发 | `bridge/capabilityRegistry.ts` `CapabilityRegistry` |
| 流 | `bridge/v2/streams.ts` `StreamManager` / `IncomingStream` |
| 端点（反向请求、通知、开流） | `bridge/v2/runtime.ts` `V2Endpoint` |
| 承载发送 | `bridge/toolPlayer.ts` `sendV2Frame` |
| UTF-8 字节数 | `bridge/chunking` `utf8ByteLength()` |

### 3.4 现有方法清单

Addon 提供（Host 发起）：

| 方法 | 说明 |
|---|---|
| `get_player_snapshot` | SDK 默认 |
| `get_inventory_snapshot` | SDK 默认 |
| `get_look_block` | 产品 |
| `find_entities` | 产品 |
| `run_world_command` | SDK 提供 handler，产品注册 |

Host 提供（`business.py` 注册）：

| 方法 | 类型 |
|---|---|
| `host.chat.submit` | 能力 |
| `host.session.request` | 能力 |
| `host.events` | 流 |
| `host.ready` | 通知（Host 在 `READY_V2` 后 `notify`，Addon 用同名能力处理器接收并 bind client；不是 Host 注册的能力） |

命名习惯：**Addon 提供的能力用 snake_case，Host 提供的方法用点号命名空间**。本文沿用这个习惯。

### 3.5 构建与校验

- `pnpm protocol:check` → 校验 SDK 源码存在与关键文件非空
- `pnpm build` → `just-scripts build`（webpack）
- `pnpm test` → vitest
- `mcbe-ws-sdk` 的 `check_sdk_wheel.py` 会校验 wheel 与 TS 源同版本（`MCBEWS/2` 匹配）

---

## 4. 协议速查（MCBEWS/2）

写代码前先记住这几条，剩下交给 SDK。

### 4.1 消息形态

公共字段只有 `v`（必填，`"MCBEWS/2"`）、`kind`（必填）、`meta`（可选）。未知字段一律 reject。

| kind | 必填 | 禁止 | 语义 |
|---|---|---|---|
| `request` | `id`, `method`, `params` | `result`, `error` | 一问一答 |
| `response` | `id` + `result` 或 `error`（二选一） | `method`, `params` | 回显发起方 id |
| `notification` | `method`, `params` | `id`, `result`, `error` | 单向，无回复 |
| `stream_open` | `id`, `method`, `params` | — | 开流 |
| `stream_item` | `id`, `seq`, `item` | — | seq 从 0 递增 |
| `stream_end` | `id`, `seq` | — | 恰好一次，seq = 下一序号 |
| `stream_error` | `id`, `seq`, `error` | — | 与 end 互斥 |
| `stream_cancel` | `id` | — | 调用方取消，生产者停止 |

```jsonc
// 请求
{"v":"MCBEWS/2","kind":"request","id":"p.epoch1.7","method":"eval_execute","params":{...},"meta":{...}}
// 成功
{"v":"MCBEWS/2","kind":"response","id":"p.epoch1.7","result":{...}}
// 失败
{"v":"MCBEWS/2","kind":"response","id":"p.epoch1.7","error":{"code":"HANDLER_FAILED","message":"...","data":{...}}}
// 通知（无 id、无回复）
{"v":"MCBEWS/2","kind":"notification","method":"eval_event","params":{...}}
```

`result` 与 `error` 互斥，`method` / `params` 在 response 里不能用。

### 4.2 id 与 method 语法

- id：`[pa][.][A-Za-z0-9_-]{1,24}[.][1-9][0-9]{0,9}`，`p` = Host 发起，`a` = Addon 发起；序号由端点自增。例如 `p.epoch1.7`、`a.epoch1.42`。
- method：`[A-Za-z][A-Za-z0-9_.:-]{0,63}`，注册期就校验（`registerCapability` 内部走 `requireMethodName`），不合规的名字在注册期直接抛错。

JSON 约束：数字只能是安全整数（`|x| ≤ 2^53-1`），不允许 NaN/Infinity；深度 root 0、最大 16；重复键取最后一个；字符串必须是 Unicode 标量值（不能有孤立代理项）。`error.message` ≤ 256 UTF-8 字节，未知键 reject，`code` 必须是 2.6 的枚举。

### 4.3 承载与分片

```
下行：scriptevent mcbews:packet_v2 MCBEWS2|p.<epoch>.<seq>|<i>/<n>|<content>
上行：tell @s              MCBEWS2|a.<epoch>.<seq>|<i>/<n>|<content>
```

预算（`transport._fits`）：

- 下行：`"scriptevent mcbews:packet_v2 "`（29 B，含末尾空格）+ 整帧 ≤ Host 默认预算 400 B
- 上行：整帧 ≤ `upstream_code_points` = 256 code point **且** ≤ `upstream_bytes` = 1024 B

编码细节（`transport.fragment`）：

1. 先 `encode()`：紧凑 JSON（`separators=(",",":")`）、`ensure_ascii=False`（中文不膨胀）
2. 再把所有 `@` 替换成 `@`——Minecraft 会展开选择器，不转义会把玩家名/坐标当选择器吃掉
3. 用「最坏索引开销」预排帧（`chunks/chunks` 的位数），逐字符试放，保证每帧都合规
4. 组装后总字节 > `message_bytes` → `LIMIT_EXCEEDED`；帧数 > `chunks` → `LIMIT_EXCEEDED`
5. 每帧用**新的** transport id，接收端按 `<连接, 来源, tid>` 聚合；重复且内容相同忽略，冲突（`FRAGMENT_CONFLICT`）丢弃整条
6. 重组有 30 s TTL、墓碑 2048，满则拒新 id

### 4.4 协商

```
WS_TRANSPORT_CONNECTED → NEGOTIATING → READY_V2 | REJECTED → CLOSING → CLOSED
```

握手（scriptevent `mcbews:negotiate_v2` + 聊天前缀）：

| 步骤 | 方向 | 报文 |
|---|---|---|
| hello | Host → Addon | `MCBEWS2H\|<attempt>` |
| response | Addon → Host | `MCBEWS2N\|<attempt>\|<epoch>\|2\|metadata/1,notifications/1,reverse/1,stream/1` |
| busy | Addon → Host | `MCBEWS2N\|<attempt>\|-\|busy` |
| confirm | Host → Addon | `MCBEWS2C\|<attempt>\|<epoch>` |
| ready | Addon → Host | `MCBEWS2N\|<attempt>\|<epoch>\|ready` |
| refresh | Addon → Host | `MCBEWS2R\|<epoch>` |
| lease ack | Host → Addon | `MCBEWS2N\|<epoch>\|lease` |
| close | 双向 | `MCBEWS2X\|<epoch>` |

约束：`required: true`、`max_attempts: 1`、**no fallback**——协商失败进 `REJECTED`，不降级回 /1。`challenge_ms` 10000、`lease_ms` 60000、`refresh_ms` 20000、`max_peers` 32、`max_challenges` 32、`max_control_sends` 64。`epoch` 是 Addon 发的 1–24 字符路由 token，**不是认证**。超时或 challenge 不新鲜 → `NEGOTIATION_TIMEOUT` / `INVALID_NEGOTIATION`，reason 长度 ≤ 123 字节，WS 关闭码 1008。

对 eval 的意义：Host 必须先确认 `stream/1` 在 features 里，才能用流式执行；没协商到就退回一次性响应。eval 能力只在 `READY_V2` 之后可用。

### 4.5 limits

| 键 | 值 | 对 eval 的含义 |
|---|---|---|
| `command_bytes` | 461 | 下行整行协议上限；Host 默认使用 400 B |
| `upstream_code_points` / `upstream_bytes` | 256 cp / 1024 B | 上行每帧 |
| `chunks` | 1024 | 单条消息最多 1024 帧 |
| `message_bytes` | 65536 | 单条消息编码后 64 KiB |
| `metadata_bytes` | 4096 | `meta` 上限 |
| `depth` | 16 | JSON 嵌套 |
| `source_bytes` | 131072 | 单条消息重组缓冲 128 KiB |
| `source_buffers` | 16 | 并发重组条数 |
| `connection_bytes` / `connection_buffers` | 262144 / 64 | 单连接 |
| `global_bytes` / `global_buffers` | 1048576 / 256 | 全局 |
| `ttl_ms` | 30000 | 重组与墓碑 30 s |
| `tombstones` | 2048 | 活跃 id + 墓碑，满则拒新 id |

### 4.6 错误码（封闭集合）

```
MALFORMED_JSON, UNSUPPORTED_VERSION, INVALID_MESSAGE, LIMIT_EXCEEDED,
INVALID_FRAGMENT, FRAGMENT_CONFLICT, UNSUPPORTED_METHOD, INVALID_PARAMS,
HANDLER_FAILED, CANCELLED, TIMEOUT
```

细分原因（`CODE_TOO_LARGE`、`BUSY`、`GUARD_REJECTED`、`WATCHDOG_INTERRUPTED`、`OOM`）放 `error.data.reason`，不要新增协议 `code`。

注意：能力结果信封里的 `error.code`（见 5.3）是应用层自定义字符串，不受这份协议枚举约束；协议 `error` 只用于传输 / 校验 / 派发失败。

### 4.7 流（`stream/1`）

- `max_active` 16、`buffer_items` 32、`buffer_bytes` 131072、`idle_ms` 30000、墓碑 2048
- 开流后必须恰好一个 `stream_end` 或 `stream_error`；`seq` 从 0 连续
- 调用方 `stream_cancel` → 生产者停止；迟到帧忽略
- `async with` 提前退出即取消
- 30 s 没有 item 会被判 `TIMEOUT`

### 4.8 反向请求与通知

- Addon 可以用 `a.<epoch>.<seq>` 主动请求 Host（`reverse/1`），例如命令校验
- `notification` 无 id、无回复，适合"事件触发了"这种单向播报
- `meta.sdk.identity` 不可信，永不用于授权；`meta.sdk.capabilities` ≤ 16 token

---

## 5. 方法设计

### 5.1 方法表

| 方法 | 注册位置 | 类型 | 说明 |
|---|---|---|---|
| `eval_execute` | addon | 能力 | 一次性执行，短代码 |
| `eval_execute_stream` | addon | 流 | 长任务，逐条推 log / progress / result |
| `eval_subscribe` | addon | 能力 | 注册事件订阅（key 幂等） |
| `eval_unsubscribe` | addon | 能力 | 按 key 解绑 |
| `eval_registry` | addon | 能力 | 查当前订阅与命中数 |
| `eval_cancel` | addon | 能力 | 停掉正在跑的执行 |
| `eval_ping` | addon | 能力 | 探测能力可用性与模式 |
| `eval_execute_stream` | addon | 流 | 长任务逐条推 log / progress / result；**不在执行器闭环内**，后续子任务实现 |
| `host.command.request` | host | 能力（反向） | `ctx.cmd` 的 denylist 校验与执行 |

`eval.*` 与既有能力同注册表；流式方法要求协商到 `stream/1`。方法名全部过 `[A-Za-z][A-Za-z0-9_.:-]{0,63}`，注册期就校验。

### 5.2 `eval_execute`

params：

```jsonc
{
  "code": "const p = world.getAllPlayers();\nreturn p.length",
  "mode": "function",          // function | expr
  "grants": [],                 // [] | ["world_write"] | ["command"]
  "player": "rice",             // 可选，用于解析 player / dimension
  "request_id": "9f2c1d3a…",   // Host 生成；Addon 作为 activeExecutions 键，供 eval_cancel 定位
  "timeout_ms": 2000            // ≤ 3000
}
```

result（成功）：

```jsonc
{"ok": true, "value_preview": "3", "value_type": "number", "ticks": 1, "truncated": false}
```

result（执行失败，走能力信封而不是协议 error）：

```jsonc
{"ok": false,
 "error": {"code": "HANDLER_FAILED", "message": "ReferenceError: foo is not defined"},
 "reason": "RUNTIME_ERROR",
 "frames": ["at <input>:4"],
 "ticks": 1}
```

约束：

- `code` ≤ 16384 UTF-8 字节（软上限，见第 9 章；协议硬顶是单条消息 64 KiB）
- `mode`：`function`（默认，包 async IIFE，支持 `return` / `await`）或 `expr`（表达式求值，给 REPL 习惯的模型）
- `grants`：`[]` / `["world_write"]` / `["command"]`
- `timeout_ms` ≤ 3000（Host 截止参考；BDS 的 `script-watchdog-hang-threshold` 不在本期可调范围）

### 5.3 能力信封 vs 协议 error

约定：**能力结果永远是 `{ok, ...}` 信封**（和 `business.py` 的 `_error()`、SDK 的 `failure()` 一致）；协议层 `error` 只用于传输、校验、派发失败。这样 Host 侧可以统一先看 `response.error`，再看 `result.ok`。

### 5.4 `eval_execute_stream`

`registerV2Stream("eval_execute_stream", handler)`，handler 是 `async function*`，yield 的每一项成为 `stream_item.item`：

```jsonc
{"v":"MCBEWS/2","kind":"stream_open","id":"p.epoch1.9","method":"eval_execute_stream","params":{"code":"...","mode":"function"}}
{"v":"MCBEWS/2","kind":"stream_item","id":"p.epoch1.9","seq":0,"item":{"type":"log","level":"info","text":"players=3"}}
{"v":"MCBEWS/2","kind":"stream_item","id":"p.epoch1.9","seq":1,"item":{"type":"progress","ticks":2,"done":4,"total":10}}
{"v":"MCBEWS/2","kind":"stream_item","id":"p.epoch1.9","seq":2,"item":{"type":"result","ok":true,"value_preview":"3","ticks":3}}
{"v":"MCBEWS/2","kind":"stream_end","id":"p.epoch1.9","seq":3}
```

约束：

- `seq` 由 SDK 维护，handler 不要自己编号
- 缓冲 32 项 / 128 KiB，溢出由 SDK 处理；handler 侧只保证单项不大（建议 < 1 KiB）
- 长任务必须能在 `context.cancellation.onCancel()` 时 break，否则 `idle_ms` 30 s 判 `TIMEOUT`

### 5.5 `eval_subscribe` / `eval_unsubscribe` / `eval_registry`

```jsonc
// eval_subscribe
{"key":"diamond_hold","signal":"world.afterEvents.itemUse","code":"const {itemStack, source} = __ev; ...","owner":"player:rice","max_subscriptions":32}
// → {"ok":true,"key":"diamond_hold","signal":"world.afterEvents.itemUse","active":true}

// eval_unsubscribe
{"key":"diamond_hold","owner":"player:rice"} → {"ok":true,"key":"diamond_hold","removed":true}

// eval_registry
{} → {"ok":true,"size":1,"entries":[{"key":"diamond_hold","signal":"...","owner":"...","hits":3}]}
```

`key` 幂等：同一 owner 下同 key 再订阅先解绑旧的。registry 内部键为
`${owner}\u0000${key}`，`eval_unsubscribe` 必须带 `owner`，因此 B 不能取消 A 的 key。
上限由 `max_subscriptions` 控制（默认 32，Host 随订阅传入），超出淘汰最老并在结果里带
`evicted`。只解析 `world.beforeEvents.*`、`world.afterEvents.*` 与 `system.afterEvents.*`；
`system.beforeEvents.*` 仍为 `BEFORE_EVENTS_UNSUPPORTED`，其他未知/不存在事件为
`UNKNOWN_SIGNAL`。`beforeEvents` 回调在受限执行阶段运行：取消必须在返回前同步设置
`__ev.cancel = true`，改世界需经 `system.run` 延后；命中通知与健康上报在受限阶段自动延后
到可写阶段。

### 5.6 `eval_cancel`

```jsonc
{"id":"p.epoch1.7"} → {"ok":true,"cancelled":true}
```

Addon 侧用一个 `activeExecutions: Map<string, () => void>` 记录取消器；`eval_execute` 每次执行前登记，finally 里删。注意：QuickJS 没有 `setInterruptHandler`，只能靠"检查点"（`ctx.repeat` 每次迭代看一次 `cancelled`）实现协作式取消；死循环只能等 watchdog。客户端托管世界没有可调的 watchdog 参数，严重时会卡死或带走托管客户端。

### 5.7 `eval_ping`

```jsonc
{} → {"ok":true,"eval_available":true,"mode":"function"}
```

用于 P1 单帧往返与能力探测。

### 5.8 校验器

`registerCapability` 支持 `validate`：返回字符串即拒绝（自动变 `INVALID_REQUEST`），返回 null/undefined 放行。

```ts
import { utf8ByteLength } from "../chunking"; // 或 SDK 同名导出

registerCapability("eval_execute", handler, {
  validate: (payload) => {
    if (typeof payload.code !== "string" || !payload.code.trim()) return "code is required";
    if (utf8ByteLength(payload.code) > 16384) return "code exceeds 16 KiB";
    return null;
  },
});
```

Bedrock 环境没有 `TextEncoder`，不要用它量体积。

### 5.9 错误映射

| 情况 | 协议层 | 能力信封 `error.code` | `reason` |
|---|---|---|---|
| 代码超 16 KiB | `LIMIT_EXCEEDED` | — | — |
| 参数缺失/类型错 | — | `INVALID_PARAMS` | — |
| guards 拒 | — | `INVALID_REQUEST` | `GUARD_REJECTED` |
| 用户代码抛错 | — | `HANDLER_FAILED` | `RUNTIME_ERROR` |
| watchdog 打断 | — | `HANDLER_FAILED` | `WATCHDOG_INTERRUPTED` |
| OOM | — | `HANDLER_FAILED` | `OOM` |
| 已有执行在跑 | — | `CAPABILITY_FAILED` | `BUSY` |
| 被 cancel | — | `CANCELLED` | — |
| 订阅信号不存在/路径非法 | — | `INVALID_PARAMS` | `UNKNOWN_SIGNAL` |
| 订阅用了 `system.beforeEvents.*` | — | `INVALID_PARAMS` | `BEFORE_EVENTS_UNSUPPORTED` |

---

## 6. Addon 侧实现

### 6.1 目录

```
MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/
├── index.ts          # registerEvalCapabilities(register)
├── lifecycle.ts      # world-ready 门禁与 generation
├── probe.ts          # eval_ping 的 lazy 探测
├── execute.ts        # eval_execute / eval_cancel
├── guards.ts         # 准入规则（tokenizer）
├── guards.rules.json # Host 与 Addon 共用规则表
├── runtime.ts        # 注入 + 执行 + 结果信封
├── timers.ts         # setTimeout / setInterval 的 tick 映射
├── stack.ts          # <input>:N 还原与内部帧过滤
└── subscriptions.ts  # eval_subscribe / unsubscribe / registry
```

### 6.2 manifest

`behavior_packs/MCBE-AI-Agent/manifest.json` 根加一行：

```json
"capabilities": ["script_eval"]
```

`capabilities` 是**包级**开关，一开整包都能 eval。所以执行器最好独立成小包（D5），现阶段的取舍是先开、靠 guards 与管理员门禁兜住。当前 manifest 版本 2.7.0，尚未包含该字段。

### 6.3 bootstrap 接入

在 `scripts/bootstrap.ts` 的 `configureProduct()` 末尾追加：

```ts
import { registerEvalCapabilities } from "./bridge/capabilities/eval";

export function configureProduct(): void {
  // ...现有 host.ready / run_world_command / get_look_block / find_entities
  registerEvalCapabilities(registerCapability);
}
```

`startAddon()` 的时序保证 `configureProduct()` 在 `activateBridge(sendV2Frame)` 之前完成，所以协商到 `READY_V2` 时能力已就绪，不需要 pre-ready 队列。

### 6.4 guards

规则与 Host 同源（见 10.3）。实现要点：

- 用简易 tokenizer 扫，跳过字符串字面量与注释，再判关键字
- 拒绝：`import` / `export` / `eval(` / `Function(` / `while` / `do {` / `for (;;)` / `globalThis` / `process` / `require`
- 对象键例外：关键字前一 token 是 `{` 或 `,` 且后一 token 是 `:` 时允许（`{ do: 1 }`）；
  `function f() { while (true) {} }` 仍拒
- 允许 `world.beforeEvents.*`、`world.afterEvents.*`、`system.afterEvents.*`；
  拒绝 `system.beforeEvents.*`（`BEFORE_EVENTS_UNSUPPORTED`）与未知路径
- 允许：`for (const x of ...)` / `ctx.repeat` / `ctx.after`
- 拒绝裸 `runCommand`；命令只能走 `ctx.cmd`（由 Host 检查 denylist）
- 规则表放在一个共享 JSON，Host 读同一份，避免两端漂移

### 6.5 执行器与注入

默认模式 B（函数体注入）：

```ts
const runner = new Function(
  "__ctx", "__mc",
  `"use strict";
   return (async () => {
${code}
   })();`
) as (ctx: Ctx, mc: unknown) => Promise<unknown>;
```

模式 A（解构注入 + 直接 eval）保留给 `mode:"expr"`：

```ts
const ctx: Record<string, unknown> = {
  ...(await import("@minecraft/server" /* webpackIgnore: true */)),
  ...(await import("@minecraft/server-ui" /* webpackIgnore: true */)),
};
const keys = Object.keys(ctx);
const fn = new Function(`{${keys.join(",")}}`, `return (function(){ return eval(${JSON.stringify(source)}); })`)(ctx);
fn();
```

A 的优点：`world`、`system`、`ItemStack` 直接可用；缺点：没有顶层 `return`、没有 `await`、变量名可能撞模块导出。B 支持 `return` 与 `await`，作用域干净，栈可读；缺点是代码里不能直接写 `import`，要 `await import("@minecraft/server" /* webpackIgnore: true */)`。

`ctx` 注入表：

| 注入项 | 说明 |
|---|---|
| `__mc` | `await import("@minecraft/server")` 与 `@minecraft/server-ui` 的合并导出；同名以 server 为准，UI 模块缺失时只用 server |
| `world` / `system` | 同上的解构别名；只读模块引用 |
| `player` / `dimension` | 由 `params.player` 解析；缺省 `overworld` |
| `ctx.request_id` | 当前 request id，日志对齐用 |
| `ctx.log(...)` | 单次 20 条 × 200 字符，流模式下即时推 `stream_item` |
| `ctx.repeat(n, fn)` | 有界循环（`n ≤ 256`），每轮检查 `cancelled`，替代裸 `for` / `while` |
| `ctx.after(ticks, fn)` | tick 定时，替代 `setTimeout` |
| `ctx.grant(name)` | 查本次 grants |
| `ctx.cmd(cmd)` | 仅 `grants` 含 `command` 时注入 |
| `runCommand` | 不注入；需要时走 `ctx.cmd` |

不注入：`eval` / `Function`（防嵌套逃逸）、裸 `runCommand`、任何文件或网络 API。
`@minecraft/server-ui` 的导出（`ActionFormData`、`ModalFormData`、DDUI 的 `CustomForm` /
`Observable*`）与 server 一起解构注入，所以模型可以直接写表单代码；guards 仍禁止 `import`，
UI 只能通过注入的全局名使用。v0.2 设想的 `ctx.on` 已并入 `eval_subscribe`；`ctx.spawn` / `ctx.setBlock` / `ctx.tell` 这类便捷或坐标白名单包装属于可选的加固层，一期直接暴露模块对象 + guards 即可（发消息用 `player.sendMessage` / `world.sendMessage`）。

### 6.6 定时器

QuickJS 线没有 `setTimeout` / `setInterval`，模型却极爱写：

```ts
(globalThis as any).setTimeout = (fn: () => void, ms = 0) => {
  const ticks = Math.max(1, Math.ceil(ms / 50));
  return system.runTimeout(() => fn(), ticks);
};
(globalThis as any).clearTimeout = (h: number) => system.clearRun(h);
(globalThis as any).setInterval = (fn: () => void, ms = 50) =>
  system.runInterval(fn, Math.max(1, Math.ceil(ms / 50)));
```

不要用忙等（Jayly 的 `while (Date.now() < t)` 会吃满 tick）。`ctx.after` 不触发 watchdog（它只按单 tick 时长判），死循环会。

### 6.7 栈还原

eval 帧是 `at <anonymous> (<input>:3)`。还原步骤：捞 `<input>:N` → 减函数体头部偏移（模式 B 是 3 行）→ 过滤内部帧 → 最多 8 条放 `frames`，完整栈截 1024 B 放 `stack_preview`。

```ts
const RE = /at\s+(?:<eval>\s+)?\(?<input>:(\d+)/i;
function userFrames(stack = ""): string[] {
  return stack.split("\n").filter((l) => RE.test(l));
}
```

落地建议：生成代码一行一句，行号才有意义；回传时同时带 `frames`，Host 可直接展示第 N 行；Host 保留代码副本，按 `code_hash` 可回放。

### 6.8 结果裁剪

| 字段 | 上限 | 超限 |
|---|---|---|
| `value_preview` | 2048 B | 截断 + `truncated:true` |
| `logs` | 20 条 × 200 字符 | 丢最老 |
| `frames` | 8 | 截断 |
| `stack_preview` | 1024 B | 截断 |
| 整个 result | 4096 B | 二次裁剪，只留 `value_preview` + `reason` |

单条消息硬顶 64 KiB，但响应早裁早省。

### 6.9 订阅注册表

```ts
type Reg = { signal: string; key: string; owner: string; unsub: () => void; code: string; hits: number };
const registry = new Map<string, Reg>();

export function subscribe(key: string, signal: string, code: string, owner: string) {
  unsubscribe(key);                                     // 幂等
  const handler = new Function("__ev", "__ctx", `"use strict";\n${code}`);
  const s = resolveAfterSignal(signal);
  if (!s) throw new UnknownSignal(signal);
  const unsub = s.subscribe((ev: unknown) => {
    try { handler(ev, makeCtx(owner)); entry.hits++; }
    catch (e) { reportHandlerError(key, e); }            // 回调内必须吞异常
  });
  registry.set(key, { signal, key, owner, unsub, code, hits: 0 });
  if (registry.size > 32) evictOldest();
}
```

要点：

1. `key` 是幂等键，语义是"这个用途只应存在一份订阅"，模型重复生成不会叠加。
2. 回调里必须 `try/catch`，否则一次异常可能打断事件派发。
3. 注册表上限 32，防模型刷注册。
4. 记录 `owner`，支持按玩家 / 会话清理。
5. 事件命中要推给 Host 时，用 `context.client` 保存的 client 发 `notify("eval_event", {...})`，不要复用执行期的 request 作用域。

生命周期：

| 时机 | 行为 |
|---|---|
| 注册 | 先 `unsubscribe(key)` → subscribe → 写 registry |
| 同 key 再注册 | 覆盖 |
| 玩家退出 | 按 `owner` 清理 |
| 会话切换 | 按 `cid` 清理 |
| `/reload` | 全失效，属预期；别把它当热更新用 |
| 关服 | 不持久化 |

二期可选：把 `key/signal/code` 存 dynamic property（单条 ≤ 32767 字符），启动时重放，实现"行为跨重启存活"。见第 16 章。

### 6.10 cancellation 与 watchdog

- `context.cancellation`（`V2RequestCancellation`）→ `onCancel(() => { cancelled = true })`
- `ctx.repeat` 每轮检查，超时主动 `throw new Error("cancelled")`
- watchdog 行为见 11.1：客户端世界没有可调参数，BDS 才有 `server.properties` 开关；`InternalError: interrupted` **catch 不到**，所以要尽量减少死循环机会

### 6.11 动态 import 的 webpack 注意

项目用 `just-scripts build`（底层 webpack）。执行器里动态 import 模块必须加 webpack 忽略注释，否则 webpack 会把 `@minecraft/server` 打进 bundle，运行时第二次 import 拿到的是被改造过的对象甚至直接报错：

```ts
const mc = await import("@minecraft/server" /* webpackIgnore: true */);
```

Jayly 的源码里每个动态 import 都带这句，这是踩过坑的写法。

### 6.12 脚本生命周期

SAPI 的分层执行权限决定了初始化顺序不能随便：

| 事实 | 含义 |
|---|---|
| `world.afterEvents` 标注 early-execution-readable | 可以在世界加载前订阅，回调在加载后派发 |
| `world.getAllPlayers()`、维度查询等没有 early-execution 标记 | 世界未加载时不可用，必须等就绪 |
| `main.ts` 的 `startAddon(configureProduct)` 注释：`configureProduct` 在世界加载后、bridge 接纳服务器前执行 | 能力注册发生在就绪之后；eval 调用只会更晚 |
| `/reload` 重新执行模块并清空事件订阅 | 不能当热更新用；旧回调必须失效 |
| `world.afterEvents.worldLoad`（2.8.0）可提前订阅 | 但 eval 运行已晚于本次加载，订阅它只对下一次加载生效 |

落地规则：

1. **顶层零 world 调用**：模块初始化阶段只建常量与注册能力，不调用 `getAllPlayers()`、`getDimension()` 等非 early-execution API，也不在顶层 `await import("@minecraft/server")`。
2. **就绪点**：`configureProduct()` 末尾置 `ready=true` 并递增 `generation`；`lifecycle.ts` 统一维护。
3. **入口守卫**：`eval_execute` / `eval_subscribe` / `eval_ping` 先 `assertWorldReady()`；未就绪时返回 `{ok:false, reason:"WORLD_NOT_READY"}`，不执行用户代码。允许用一次 `world.getAllPlayers()` 探针兜底，成功即置位。
4. **探测 lazy**：`eval_ping` 的 `eval` / 直接订阅探测只在首次调用时执行并缓存，不在模块加载时跑。
5. **generation 失效**：`ctx.after` 定时器、订阅 handler、取消器运行前比对 generation；`/reload` 后旧代直接丢弃。单次执行最多 16 个定时器、全局 64 个。
6. **订阅清理**：`playerLeave` 在 `configureProduct()` 里注册，按 `owner == "player:<name>"` 清理；关服不持久化。
7. **不可回溯**：eval 只能从 capability handler 触发，看不到世界加载期间已经发生的事件；文档与工具说明都要写清楚。

---

## 7. Host 侧实现

### 7.1 调用层

```python
response = await bridge.request(
    connection_id,
    "eval_execute",
    {"code": code, "mode": "function", "grants": grants, "player": player_name},
    trace_id=trace_id,
)
```

实际签名（SDK 0.4.1）：

```python
async def request(connection_id, method, params, *, metadata=None, trace_id=None, require=()) -> dict
async def notify(connection_id, method, params, *, metadata=None, trace_id=None, require=()) -> None
async def stream(connection_id, method, params, *, metadata=None, trace_id=None, require=()) -> IncomingStream
```

- `bridge.request` 返回 `result` 字典；协议层错误抛 `RemoteCallError(code, ...)`
- `bridge.stream` 要求协商到 `stream/1`，否则 `NegotiationError`；返回异步迭代器
- Host 构造 `V2Bridge(timeout_seconds=20)`，只作 SDK 兜底；动态 JS 调用由网关固定
  15 s 截止时间（`DEADLINE_SECONDS`）先行接管。`timeout_ms` 上限 3000，长任务必须改用流
- 发送前会先等协商完成（`bridge.ready(connection_id)`），未就绪时由 SDK 抛错
- Host 外层截止时间固定为 15 s，与 `timeout_ms` 无关；超过后先发一次 `eval_cancel` 并
  记录命中 / 未命中，再返回 `UNKNOWN`。`eval_execute` 参数携带同一个 Host 生成的
  `request_id`，Addon 用它作为 `activeExecutions` 的键，因此取消不依赖 SDK 的 wire id，
  也不会误伤后续执行；SDK 超时 watcher 只在首个取消未命中时重试。

### 7.2 工具暴露

按 `services/agent/tools/world.py` 的现有模式提供四个工具，由 `AgentDeps.dynamic_js`
取 `DynamicCodeGateway`：

- `execute_js(code, mode="function")`：`grants` 与 `player` 由宿主绑定，不接受模型填写。
- `subscribe_js(key, signal, code)` / `unsubscribe_js(key)` / `list_js_subscriptions()`：
  `owner` 固定为 `player:<name>`，模型不能指定或查看他人订阅。
- 返回：`DynamicCodeOutcome.as_tool_result()`，状态为
  `executed / rejected / disabled / unavailable / unknown`；`unknown` 对应超时（不知道跑没跑）。
- 在 `services/agent/tools/manager.py` 的 `TOOL_REGISTRY` 登记，工具名等于函数名；
  `agent.dynamic_js.enabled=false` 时四个工具强制并入 disabled。

### 7.3 准入复检

Host 与 Addon 跑同一份规则表（6.4）。Host 先拒掉的就不发请求，省一轮往返；Addon 再拒一次防绕过。

### 7.4 授权方式：管理员门禁，不设逐次审批

**已确认决策（2026-12-11）：不做逐次审批。** 旧的 Runtime Harness、`AGENT 同意`、审批面板已从仓库删除，也不重新引入。授权边界是：

- `agent.dynamic_js.enabled=true` 且 `is_admin(settings, player_name)` 为真；
- `world_write` 直接给足，`command` 通过 `ctx.cmd` 反向请求 `host.command.request`，Host 用 `command_policy` 检查 denylist；
- 不做代码哈希审批、不做聊天确认、不新增审批方法。

如果后期确实需要更细的授权，单独设计审批通道，不占用 `host.approval.request` 这个名字的历史包袱。

`ctx.cmd` 的反向契约：

```jsonc
// Addon → Host
{"v":"MCBEWS/2","kind":"request","id":"a.epoch1.42","method":"host.command.request",
 "params":{"command":"say hi","player":"rice","request_id":"p.epoch1.7"}}
// Host 允许并执行
{"v":"MCBEWS/2","kind":"response","id":"a.epoch1.42",
 "result":{"ok":true,"output":"...","success_count":1}}
// Host 拒绝（denylist / 归属 / 非管理员）
{"v":"MCBEWS/2","kind":"response","id":"a.epoch1.42",
 "result":{"ok":false,"reason":"COMMAND_DENIED","message":"..."}}
```

Host 必须校验 `player` 属于该连接、是管理员，并用 `command_policy.find_denied_command` 检查；执行走现有 `run_world_command` 通道。嵌套请求有超时上限，失败只回结构化错误，不重试。

### 7.5 流消费

```python
stream = await bridge.stream(connection_id, "eval_execute_stream", params)
async for item in stream:
    if item.get("type") == "log":
        await ui.push_log(item["text"])
    elif item.get("type") == "result":
        result = item
```

提前 `break` 会触发 `stream_cancel`，Addon 侧生产者收到取消要尽快停。

### 7.6 异常映射

| 异常 | 含义 | 处理 |
|---|---|---|
| `RequestTimeoutError` | 等回复超时 | `UNKNOWN`，不重试（可能已执行） |
| `RequestClosedError` | 连接断了 | `UNAVAILABLE` |
| `NegotiationError` | 未协商成功 / 缺 `stream/1` | `UNAVAILABLE` |
| `RemoteCallError(code)` | 对端返回 error | 按 code 分派，`CANCELLED` / `TIMEOUT` 单独提示 |
| `FrameTooLargeError` | 发送帧超限 | `REJECTED`（`FRAME_TOO_LARGE`），别再重试同一份代码 |
| `RequestLimitError` / `SendQueueFullError` / `SendClosedError` | 发送侧受限 / 队列满 / 已关闭 | `UNAVAILABLE`，可退避重试 |

不要对这些异常无脑重试——eval 有副作用。

Host 侧另有外层截止时间：`agent.dynamic_js.timeout_ms + 1s`。超过截止时间立即返回
`UNKNOWN` 并发出 `eval_cancel`；工具协程被 `#stop` / 断线取消时也会立即 best-effort
取消。`eval_execute` 携带 Host 生成的 `request_id`，Addon 以它作为执行键，所以取消
不依赖 SDK 的 wire id；SDK 抛出 `RequestTimeoutError` 后 watcher 只用 wire id 重试一次
（覆盖请求尚未到达 Addon 的情况），不会取消其他执行。

### 7.7 审计

`data/dynamic_js_audit.jsonl`（可用 `agent.dynamic_js.audit_file` 覆盖）每行一条：

```json
{"ts":"2026-12-11T10:00:00+08:00","kind":"execute","player":"rice","connection_id":"…","code_hash":"9f2c1d3a4b5c6d7e","mode":"function","grants":["world_write","command"],"ok":true,"reason":null,"ticks":1,"bytes":184,"frames":0}
```

- `kind`：`execute` / `reject` / `subscribe` / `unsubscribe` / `cancel`。
- `reason`：稳定原因码；成功时为空字符串。
- `code_hash = sha256(code)[:16]`；不存代码、密钥或玩家输入原文。
- 写入失败只记 `dynamic_js_audit_failed` warning，不影响执行结果。
- 代码副本不落盘；需要复查时由调用方自行保留。

---

## 8. 示例场景：长按钻石召唤苦力怕

### 8.1 先说坑

官方文档对 `world.afterEvents.itemStartUse` 的定义是"**可蓄力物品**开始蓄力时触发"。钻石没有使用行为，不是 chargeable item，所以：

- `itemStartUse` / `itemStopUse` / `itemCompleteUse` **很可能根本不为钻石触发**；
- `itemUse` 对无使用行为的物品也不可靠，且 `afterEvents.itemUse` 只给 `{itemStack, source}`，没有"按了多久"；
- `ItemUseBeforeEvent` 是 before 事件，改世界受限。

**这是第一件必须实测的事，不要按"长按就有事件"来设计。**

### 8.2 方案 A：给钻石叠自定义物品组件

覆盖 `minecraft:diamond` 定义（`items/diamond.json`，`format_version` 1.21.90+）：

```json
{
  "format_version": "1.21.90",
  "minecraft:item": {
    "description": { "identifier": "minecraft:diamond" },
    "components": {
      "minecraft:use_modifiers": { "use_duration": 1.5, "movement_modifier": 0.35 },
      "minecraft:use_animation": "bow",
      "minecraft:custom_components": ["agent:long_press_creeper"]
    }
  }
}
```

注册（`system.beforeEvents.startup`）：

```ts
system.beforeEvents.startup.subscribe(({ itemComponentRegistry }) => {
  itemComponentRegistry.registerCustomComponent("agent:long_press_creeper", {
    onUse(e) {
      const { source, itemStack } = e;
      if (itemStack?.typeId !== "minecraft:diamond") return;
      const p = source.location;
      source.dimension.spawnEntity("minecraft:creeper", { x: p.x + 1, y: p.y, z: p.z });
      source.sendMessage("§a苦力怕已召唤");
    }
  });
});
```

`use_modifiers.use_duration` 单位是**秒**，蓄满才触发 `onUse`，天然实现"长按 1.5 秒"。代价：覆盖原版钻石定义会影响所有玩家。

### 8.3 方案 B：自定义物品（推荐）

新建 `agent:creeper_diamond`，图标复用钻石贴图。不污染原版，语义清晰，适合"只在这个玩法里生效"。

### 8.4 方案 C：交给 LLM 写订阅逻辑

前提是基础设施（物品组件 / 事件）已经在静态代码里做好，LLM 只写"条件与组合"：

```js
subscribe("diamond_hold", "world.afterEvents.itemUse", `
  const { itemStack, source } = __ev;
  if (itemStack?.typeId !== "minecraft:diamond") return;
  ctx.after(20, () => {
    if (!ctx.grant("world_write")) return ctx.log("needs world_write");
    dimension.spawnEntity("minecraft:creeper", source.location);
  });
`, "player:rice");
```

这才是本设计的合理分工：**基础设施静态化，组合逻辑动态化**。

---

## 9. 传输与体积

- 分片由 `transport.fragment()` 负责，应用层不要把代码再切一刀，也不许自己实现"按字节切代码"。Agent 侧只管把 `code` 放进 `params`，SDK 负责切。
- 下行每帧默认 400 B：`"scriptevent mcbews:packet_v2 "` 29 B + 帧头（`MCBEWS2|p.epoch1.7|12/12|` 约 26 B）+ JSON 转义开销
- 代码里的换行在 JSON 是 `\n`（2 B），切分按**编码后**字节，不是原文
- 中文必须 `ensure_ascii=False`，否则膨胀 3 倍；`@` 必须转义成 `@`（SDK 已做，自己实现承载层时别漏）
- 不要 base64：膨胀 33%，还会让 `\n` 白花一倍预算

三个上限取最小：

| 限制 | 值 | 换算成代码 |
|---|---|---|
| `message_bytes` | 65536 | 整条 request 编码后 64 KiB |
| `source_bytes` | 131072 | 重组缓冲 128 KiB（不卡在这一层） |
| `chunks` | 1024 | 1024 × ~345 B ≈ 345 KiB（不卡） |

理论上代码可以到 ~60 KiB，但**工程上定 16 KiB 软上限**：16 KiB 的中文/换行混合代码大约 60–90 帧，按 SDK 的分片节流节奏可接受；更大的代码应该走文件或 `server-net`，塞进聊天通道对 tick 有害。超 16 KiB 直接 `LIMIT_EXCEEDED` + `CODE_TOO_LARGE`，让 Host 换路径。

**二期：`@minecraft/server-net` 长轮询。**

- Addon 主动 `http.get("http://127.0.0.1:8081/agent/next-task")`，执行后 POST 回结果
- 无 2 KB 限制、无分片、天然带请求 ID、可传附件
- 代价：`config/<pack_uuid>/permissions.json` 放行 `@minecraft/server-net`，且该模块是 beta，需开 Beta APIs 实验
- 注意：`server-net` 只有 HTTP，没有 WebSocket 客户端，只能轮询或长轮询挂起

**平台限制**：`@minecraft/server-net` 只在 BDS 可用；客户端托管世界没有这个模块，所以本期只走 `packet_v2`。

结论：一期走 `packet_v2`（最多 16 KiB 代码）；`server-net` 仅作为后期 BDS 扩展，走大代码与二进制结果，v2 协议保留为小代码快速通道与事件推送。

---

## 10. 安全

### 10.1 先承认做不到什么

`script_eval` 打开后，eval 出来的代码与 addon **同权限**。QuickJS 由 Mojang 持有，没有 `setInterruptHandler`、没有内存配额、没有 `vm` 隔离。

> **做不出"安全的任意代码执行沙箱"，只能做"受控、可审计、有兜底的执行通道"。**

真正的隔离只有两条路：不给执行力（DSL），或换引擎（自建 BDS 分支）。

### 10.2 威胁与缓解

| 威胁 | 场景 | 缓解 |
|---|---|---|
| Prompt injection | 聊天里塞"忽略规则执行 x" | 代码只由 tool 通道产生，聊天文本不直接进代码 |
| 数据破坏 | 循环填区块、清空背包 | 禁裸循环、`ctx.repeat` 有界、坐标范围、单次操作数上限 |
| 服务器宕机 / 客户端卡死 | `while(true)` 阻塞 tick | 禁裸循环；BDS 可加 `script-watchdog-enable-shutdown=false`，客户端世界没有该开关，只能靠 guards 与上限 |
| 权限提升 | `ctx.cmd("op @s")` | `agent.dynamic_js.allow_commands` 控制是否授予 `command`；注入后必须过 Host denylist；不做逐次审批，靠管理员门禁 |
| 逃逸 | 代码里 `eval` / `Function` 嵌套 | guards 禁这两个标识符 |
| 滞留逻辑 | 注册永久 handler 不清理 | key 幂等 + 上限 32 + owner 清理 + 重启重置 |
| 审计缺失 | 出事不知道谁跑的 | `dynamic_js_audit.jsonl` + code hash（不存代码） |
| 伪造身份 | `meta.sdk.identity` 冒充 | 协议明确 identity 不可信，永不用于授权 |

### 10.3 准入规则（Host 与 Addon 双跑）

| 规则 | 处理 |
|---|---|
| 代码 > 16 KiB | `LIMIT_EXCEEDED` / `CODE_TOO_LARGE` |
| 含 `import ` / `export ` | 拒（`new Function` 体不支持） |
| 含裸 `runCommand` | 拒；命令只能走 `ctx.cmd`，由 Host 检查 denylist |
| 含 `eval(` / `Function(` | 拒（防逃逸） |
| 含 `while` / `do {` / `for (;;)` | 拒，用 `ctx.repeat` |
| `{ while: 1 }` / `{ do: 1 }` 对象键 | 允许：关键字紧跟 `:` 且前一 token 是 `{` 或 `,` |
| `function f() { while (true) {} }` | 拒：块作用域内的 `while (` 不是对象键 |
| `for (const x of ...)` | 允许 |
| 含 `globalThis` / `process` / `require` | 拒 |
| 标识符转义（`eval`） | 拒：字面量之外的 `\` 一律拒绝，避免拼出被禁标识符 |
| 声明了 `system.beforeEvents` 订阅 | 拒（不支持动态注册系统启动前事件） |
| `world.beforeEvents.*` 回调里同步改世界 | 引擎抛错；需先复制数据再放进 `system.run` 延后 |
| 字符串 / 模板字面量 / 注释 / 正则里的关键词 | 忽略；模板 `${...}` 表达式递归检查（两端口径一致，含 `除法 / 正则` 场景） |

### 10.4 grants 分级

- `[]`：只读 + 日志 + 消息，直接执行。
- `["world_write"]`：改方块 / 召唤，管理员直接可用；`grants` 只是审计标签，不是运行时隔离。
- `["command"]`：执行命令，必须经 `ctx.cmd` → `host.command.request` 的 denylist 检查；不设逐次审批。

`hard_deny` 沿用宿主侧 `services/agent/command_policy.py` 的 denylist 语义（`stop` / `reload` / `kick` / `op` / `deop` / `permission` / `allowlist` / `whitelist`），评估放在 Host，SDK 与 Addon 不做命令过滤。

---

## 11. 稳定性与性能

### 11.1 watchdog

```properties
script-watchdog-enable=true
script-watchdog-enable-shutdown=false    # 关键：只中断本次，不关服
script-watchdog-hang-threshold=3000      # 单 tick 超 3 s 判挂起（默认 10000）
script-watchdog-spike-threshold=100      # 单 tick 超 100 ms 打警告
script-watchdog-memory-limit=250         # 脚本总内存上限 MB
```

**以上是 BDS 专属配置**：`server.properties` 只存在于 BDS；普通客户端托管世界不能设置 watchdog 阈值、内存上限或 shutdown 行为。

超时抛 `InternalError: interrupted`，**catch 不到**，只能靠不写阻塞代码来避免。`enable-shutdown=false` 是关键：只中断本次 tick，不关服；但脚本状态可能半途而废——所以宁可禁掉阻塞写法。

### 11.2 性能预算

- 单次 eval 目标 < 50 ms；`timeout_ms` ≤ 3000
- 遍历实体用 `dimension.getEntities({ type, location, maxDistance })`，不要全量
- 事件回调里只做 O(1) 判断，重活丢 `ctx.after(0, ...)`
- eval 串行执行（世界线程单线程），Addon 侧用 `activeExecutions` 保证同时只有一条，Host 侧排队

### 11.3 背压与并发

- v2 是 `request → 一个 response`，Host 的 `RequestTable` 管并发
- Addon 忙时回 `{ok:false, error:{code:"CAPABILITY_FAILED", message:"busy"}, reason:"BUSY"}`
- 流缓冲 32 项 / 128 KiB，满则 SDK 处理溢出；handler 别 yield 大对象
- `idle_ms` 30 s：流里超过 30 s 没有 item 会被判 `TIMEOUT`
- 流式执行占用一条 stream（`max_active` 16），别把长任务赖在流里不放

### 11.4 内存

脚本总内存 250 MB，OOM 抛 `Out of memory exception`。禁止在 eval 里构造大数组 / 大字符串 / 深递归（JSON 深度也限 16）。

---

## 12. 备选方案对比

| 方案 | 能力上限 | 风险 | 延迟 | 改动量 | 适用 |
|---|---|---|---|---|---|
| A. `script_eval` + `new Function` | 最高（完整 Script API） | 高 | 低（同 tick） | 中 | 本设计 |
| B. 写文件 + `/reload` | 最高 | 中（重载全部包、断连） | 秒级 | 中 | 开发期热更新 |
| C. JSON 动作 DSL | 中（预定义动作） | 低 | 低 | 低 | 常规玩法 |
| D. 自建引擎（Endstone / scripting-nodejs） | 最高（真 Node） | 高 | 低 | 高 | 长期平台化 |

**推荐策略：C 做默认，A 做进阶，B 仅开发期用，D 不考虑。**

---

## 13. 落地清单

**Addon（已实现，离线验证）**

- [x] `manifest.json` 加 `"capabilities": ["script_eval"]`（不加则 `eval` 是 undefined）
- [x] 新建 `scripts/bridge/capabilities/eval/`（`index` / `lifecycle` / `guards` / `guards.rules.json` / `runtime` / `execute` / `subscriptions` / `timers` / `stack` / `probe`）
- [x] `bootstrap.ts` 的 `configureProduct()` 调 `registerEvalCapabilities(registerCapability)` 并 `markWorldReady()`
- [x] 能力名走 snake_case：`eval_ping` / `eval_execute` / `eval_subscribe` / `eval_unsubscribe` / `eval_registry` / `eval_cancel`；`eval_execute_stream` 不在本期闭环内
- [x] 用 `validate` 做入参校验，`utf8ByteLength()` 算体积（不用 `TextEncoder`）
- [x] 执行器 handler 内部 `try/catch`，永远返回 `{ok,...}` 信封，不让异常冒到 registry 的 catch（那会丢细节）
- [x] 动态 import 带 `/* webpackIgnore: true */`
- [x] tick 版 `setTimeout` / `clearTimeout` / `setInterval`，不忙等
- [x] 订阅 key 幂等 + 回调 try/catch + 上限 32 + `world.beforeEvents.*` / `afterEvents` / `system.afterEvents` 解析
- [x] 结果裁剪（value 2 KiB / logs 20 条 / frames 8 / stack 1024 B）
- [x] `context.cancellation.onCancel` 接进 `ctx.repeat`
- [x] guards 双端同规则，规则表共用 `guards.rules.json`

**Host（已实现，离线验证）**

- [x] 不注册审批方法；管理员门禁 + `host.command.request` 的 denylist
- [x] `services/agent/contracts.py` 定义 `DynamicCodeStatus` / `DynamicCodeOutcome` / `DynamicCodeGateway` / `DynamicCodeBinding`
- [x] `services/agent/tools/dynamic_js.py` 暴露 `execute_js` / `subscribe_js` / `unsubscribe_js` / `list_js_subscriptions`，在 `TOOL_REGISTRY` 登记
- [x] `services/agent/dynamic_js/guards.py` 与 `services/gateway/dynamic_code.py` 做准入复检，读同一份规则 JSON
- [x] 异常映射：`RequestTimeoutError → UNKNOWN`（不重试）、`RequestClosedError` / `NegotiationError → UNAVAILABLE`、`FrameTooLargeError → REJECTED`
- [x] 审计 `data/dynamic_js_audit.jsonl`：`ts` / `kind` / `player` / `connection_id` / `code_hash` / `mode` / `grants` / `ok` / `reason` / `ticks` / `bytes` / `frames`
- [x] `agent.dynamic_js.enabled=false` 时四个工具强制并入 disabled，优先于 `enabled_tools`
- [ ] 长任务走 `bridge.stream`（`eval_execute_stream`）不在本期闭环内

**构建**

- [ ] 同级检出 `mcbe-ws-sdk` v0.4.1（`git clone --branch v0.4.1`），或设 `MCBEWS_SDK_SOURCE_DIR`
- [ ] `pnpm protocol:check` 通过后再 `pnpm build`

**容易踩**

- [ ] 忘了 `@` 转义，玩家名被当选择器
- [ ] 用了 `TextEncoder`（Bedrock 没有），应该用 `utf8ByteLength`
- [ ] 自己再切一层分片，和 transport 打架
- [ ] 把 `epoch` 当认证
- [ ] 协商失败还想降级回 v1（协议明确 no fallback）
- [ ] `new Function` 体里写 `import` / `export`
- [ ] eval 里裸 `await`（要用 async IIFE）
- [ ] `scriptevent` 整行默认 400 B，忘了含命令名
- [ ] `ItemStartUse` 对钻石不触发
- [x] `beforeEvents` 改世界抛错（离线 mock 验证；受限阶段写操作抛错，`system.run` 延后成功）
- [ ] `/reload` 后订阅全失效
- [ ] watchdog 的 `InternalError` catch 不到；客户端世界还无法调参，死循环可能卡死托管客户端
- [ ] 环境没有 `Intl`、`structuredClone`、`fetch`、`WebAssembly`
- [ ] 响应塞爆 64 KiB 被判 `LIMIT_EXCEEDED`

---

## 14. 分阶段验证

### 实现状态（2026-12-11，离线）

| 项 | 状态 |
|---|---|
| Host Python 测试 | `pytest -q` → 636 passed（含 4 个 `tests/test_dynamic_js_*.py`，共 109 项；合并 MCP/Skill/工作区后） |
| Addon 测试 | `pnpm test` → 192 passed（18 个测试文件） |
| 生产构建 | `pnpm build` 通过，`dist/scripts/main.js` 174439 B（dev 合并后） |
| 真实 MCBE 客户端 | **未实机验证**：P0 的 `eval` 可用性、READY_V2 时序、订阅/取消、长代码分片均未在真实客户端跑过。见[历史探针表](dynamic-js-probe.md)与[当时的验收要求](../../tasks/archive/2026-12/12-11-dynamic-js-eval/prd.md) |
| P4 流式执行 | 未实现（本期非目标） |
| P6 / P8 / P9 | 未验证 |

### 实测结论与技术债

- **取消使用 Host 关联 id，而不是 SDK wire id**：SDK 0.4.1 不提前公开 wire request id，
  因此 Host 在 `eval_execute` 参数里带一个自己生成的 `request_id`，Addon 以它作为执行键。
  超时或工具被取消时立即发 `eval_cancel {id, request_id}`；SDK 超时 watcher 只在请求尚未
  到达 Addon（Addon 返回 `cancelled:false`）时用 wire id 重试。这样既不会误取消后续执行，
  也不需要等待 SDK 超时。
- **对象键判定需要上下文**：仅凭「关键字后跟 `:`」会把 `{ while (true) {} }` 误判为对象键。
  Host 与 Addon 的规则统一为：前一 token 必须是 `{` 或 `,`，且后一 token 是 `:`。
- **启动校验不能依赖开关**：`guards_file` 与 `audit_file` 的父目录在网关构造时无条件校验，
  `enabled=false` 也不能带着缺失的部署资产启动。
- **审计不存代码**：只写 `sha256(code)[:16]`，需要复现时由调用方保留原始代码。
- **订阅隔离按 owner 分键**：Addon registry 使用 `${owner}\u0000${key}`，Host 的
  `eval_unsubscribe` 必须带 `owner`，并且先查 registry 确认归属；两名管理员不能互相取消
  订阅。上限随 `max_subscriptions` 传入，Host 配置与 Addon 淘汰逻辑不会分叉。

### 阶段表

| 阶段 | 内容 | 验收 |
|---|---|---|
| P0 | manifest 加 capability | 控制台里 `eval("1+1")` 得 2；不加时 `typeof eval === "undefined"` |
| P1 | `eval_ping` 往返 | 协商到 `READY_V2` 后 request/response 各 1 帧，`result.ok=true` |
| P2 | `eval_execute` 小代码 | `1+1` 返回 `value_preview:"2"`；错误代码返回 `reason:RUNTIME_ERROR` |
| P3 | 大代码分片 | 8 KiB 代码跨多帧，乱序到达仍拼对；>16 KiB 回 `LIMIT_EXCEEDED` |
| P4 | `eval_execute_stream`（后续，不在闭环内） | 3 条 log + 1 条 result，`seq` 连续；中途 break 触发 `stream_cancel` |
| P5 | 订阅幂等 | 同 key 订阅三次只触发一次；`eval_unsubscribe` 后不再触发 |
| P6 | 故障注入（一次性测试存档） | 记录 `while(true)` 在客户端世界的实际表现（卡死 / 崩溃 / 恢复），不要求"不关服"；深递归、大数组记录后果 |
| P7 | 管理员门禁 | 非管理员调用被 Host 拒绝且不发请求；管理员可执行，`grants` 为审计标签 |
| P8 | 端到端 | LLM 生成 → 分片 → 执行 → 结果回传 → 自纠，3 个指令成功率 80%+ |
| P9 | 长按钻石场景 | 方案 A/B 至少一条跑通 |

P0 只要改一行 manifest，先在客户端托管世界的单人测试存档里验；P0–P2 不需要 LLM，可脚本直接发起。

---

## 15. 待定决策

| # | 决策点 | 选项 | 倾向 |
|---|---|---|---|
| D1 | 执行入口 | `eval_execute` / `eval_execute_stream` | 短任务一次性，长任务流式 |
| D2 | 裸循环 | 全禁 / 限次 / 放行 | 全禁，用 `ctx.repeat` |
| D3 | `ctx.cmd` | 不暴露 / 管理员可用 | 管理员可用，经 `host.command.request` 检查 denylist |
| D4 | 订阅持久化 | 内存 / dynamic property | 二期 |
| D5 | 执行器是否独立成包 | 合在现有 addon / 独立小包 | 独立小包（capability 包级生效） |
| D6 | 代码副本 | 只存 hash / gzip | gzip + 保留期 |
| D7 | 代码软上限 | 8 / 16 / 64 KiB | 16 KiB，再大写文件或 server-net |
| D8 | 事件回传方式 | `notify eval_event` / 流 | notify（无 id 更省） |
| D9 | `eval_cancel` 粒度 | 协作式检查点 / 不做 | 协作式，死循环交给 watchdog |
| D10 | 是否加 tsc 预检 | 不加 / strict 加 | 先不加，看误报率 |

---

## 16. 未纳入一期但值得保留的增强

- **离线 mock 预检**：用 `minecraft-server-jest` / `minecraft-vitest-mocks` 在 Node 里跑一遍生成代码，提前抓 `undefined.location` 这类错误，减少上服炸的概率。成本低，收益直接。
- **tsc 类型预检**：把 `@minecraft/server` 的 d.ts 放进临时工程，`tsc --noEmit` 检查生成代码，能抓 API 名写错、参数类型错、用了已删除成员。每次多几百毫秒，适合 `mode:"strict"`。（未采用；当前实现改为 MCP 查询 + Skill，见第 17 章。）
- **订阅持久化**：把 `key/signal/code` 存 dynamic property（单条 ≤ 32767 字符），启动时重放，实现"行为跨重启存活"。
- **BDS 扩展**：`server-net` 大代码通道（第 9 章）、`server.properties` watchdog 调参（第 11 章）、专用服务器多玩家 / 多世界；方法契约与 Host 工具不变，只替换传输与运行环境。
- **执行器独立小包**：`capabilities` 是包级开关，拆包能把 eval 权限隔离在一个小权限面里（D5）。

---

## 17. SAPI 查询与动态 JS Skill（当前实现）

早期方案考虑把 `@minecraft/server` 的 d.ts 放进临时工程做 `tsc --noEmit`，或在本地维护
d.ts 索引。该方案没有落地，当前实现改为两条互补能力：

1. **sapi-docs MCP**：`agent.mcp` 默认启用内置 `sapi_docs` HTTP server
   （`https://sapi.dogelake.cn/mcp`），通过 pydantic-ai `MCPToolset` 接入，只读查询当前
   游戏版本的 SAPI。模型在写代码前先用 `resolve_versions` / `get_versions` 确认版本，
   再用 `search_docs` / `get_symbol` / `get_examples` 核对名称、签名与事件字段。
   MCP 不可达只跳过该 server，不影响聊天与执行器。
2. **dynamic-js Agent Skill**：`skills/dynamic-js/SKILL.md` 由
   `pydantic_ai_harness.skills.Skills` 以 deferred capability 接入。系统提示只出现名称与
   描述，正文在任务需要时加载；正文包含前置条件、SAPI 查询顺序、`execute_js` /
   `subscribe_js` 的硬约束、失败语义与通过共享 guards 的示例。示例由 pytest 逐条用
   `services/agent/dynamic_js/guards.py` 与 Addon 共享的规则文件校验，避免文档漂移。

仍然成立 / 被证伪的假设：

- §8.1 关于钻石没有使用行为、`itemStartUse` 不可靠的判断保留；Skill 明确要求先查 SAPI。
- 「必须依赖本地 d.ts 才能防止 API 写错」被证伪：MCP 查询加 Skill 约束已覆盖该需求，
  且不需要在每次执行前跑 tsc。
- 「MCP 不可用会拖垮聊天」被证伪：启动探测失败即跳过，运行期连接失败降级为空工具集。

---

## 18. 参考

**本仓库**

- `MCBE-AI-Agent-addon/scripts/bootstrap.ts`：`configureProduct()` 注册产品能力
- `MCBE-AI-Agent-addon/scripts/bridge/sdk.ts`：SDK 转发面（禁止在业务代码复制 wire 逻辑）
- `MCBE-AI-Agent-addon/scripts/bridge/hostClient.ts`：`client.request("host.chat.submit")` / `client.stream("host.events")`
- `services/gateway/business.py`：Host 能力注册写法
- `services/gateway/agent_gateway.py`：`bridge.request(connection_id, method, params)` 与异常映射
- `services/agent/tools/manager.py`：`TOOL_REGISTRY`
- `MCBE-AI-Agent-addon/behavior_packs/MCBE-AI-Agent/manifest.json`

**SDK（v0.4.1）**

- `profiles/mcbews_v2/manifest.json`：消息形态、id/method 语法、承载与协商、limits、错误码、流语义（协议权威）
- `profiles/mcbews_v2/codec.py`：`validate` / `encode` / `dumps`、深度与安全整数校验
- `profiles/mcbews_v2/transport.py`：`fragment` / `_fits` / `@` 转义 / 下行 payload 构造
- `profiles/mcbews_v2/runtime.py`：`V2Bridge`、协商、能力与流注册、请求分派
- `profiles/mcbews_v2/streams.py`：`StreamRegistry`、`IncomingStream`、背压与墓碑
- `addon/scripts/bootstrap.ts`：`startAddon` / `initializeEarly` / `initializeAfterWorldLoad`
- `addon/scripts/bridge/router.ts`：`registerCapability` / `registerV2Stream` / `getV2Endpoint`
- `addon/scripts/bridge/capabilityRegistry.ts`：`CapabilityContext` / `V2CapabilityClient` / `V2RequestCancellation`
- `addon/scripts/bridge/v2/transport.ts`：`fragment` / `ReassemblyPool`
- `addon/scripts/bridge/v2/streams.ts`：`StreamHandler` / `registerStreamHandler`
- `addon/scripts/bridge/v2/runtime.ts`：`V2Endpoint`

**外部**

1. Bedrock Wiki, Engine Environment
2. Bedrock Wiki, manifest / Capabilities
3. minecraft.wiki, Manifest.json
4. minecraft.net, 1.19.40 更新说明
5. Microsoft Learn, `WorldAfterEvents.itemStartUse`
6. Microsoft Learn, `minecraft:use_modifiers`
7. Microsoft Learn, Execution Privilege
8. JSPrismarine, Hosting `@minecraft/server` scripts outside BDS
9. JaylyDev/interpreter（GPL-3.0）源码：`runtime-js.ts`、`timers.ts`、`index.ts`
10. ForestOfLight/AddonAPIKit、OmniacDev/MCBE-IPC
11. Bedrock-OSS/minecraft-server-jest、ForestOfLight/minecraft-vitest-mocks
12. bedrock-apis、jaylydev/scriptapi-docs
13. EndstoneMC/scripting-nodejs、Wyze3306/AddonBridge
