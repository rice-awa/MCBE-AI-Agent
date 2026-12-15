# B｜Host 上运行真实 TypeScript 编译器，esbuild 仍负责产物

## 1. 为什么不直接跑转译器或扫字符串

`services/agent/workspace.py:260–455` 在快照内生成 `__mc` 和 `__ctx` 的 shim 再用 esbuild 打包。到这时 `World` 类型已经丢失。要在 shim 前分析原源码的符号和类型。`world` 可以重命名或被遮蔽，`getPlayer` 也可以属于用户对象；规则必须依据表达式的真实接收者。一次 `transpileModule`、空声明 `declare module '@minecraft/server'`、`any` 注入、只查 MCP 都不能通过负例。

## 2. 安装、离线和作用域

- 使用 Host 侧小型 Node 辅助进程，固定 TypeScript 5.9.3（当前锁文件解析值），依赖精确版本的 `@minecraft/server` 2.8.0、`@minecraft/server-ui` 2.1.0 及声明闭包 common 1.2.0、vanilla-data 1.26.13。版本清单从已锁安装和 `config/templates/addon/compat.json` 校验产生；CI 校对 Addon manifest、真实安装和检查器清单。MCP 用于解释，不能自动覆盖目标版本。
- 使用仓库内受控脚本和最小锁定依赖清单，随源码归档交付。复用工作区外的编译器缓存准备思路，构建/安装时按锁文件预备依赖（禁生命周期脚本），离线允许预置缓存。不要在每次调用时 npm 下载，更不能读取玩家项目的 tsconfig、插件、node_modules 或执行其脚本。开发机只拿 Addon/node_modules 做实验不算发布通过。
- 默认使用现有 Node 能力；为 Python-only 部署预备同版本检查器的独立可执行发行物或随部署配套的私有 Node 运行环境，验证不要求全局装 tsc、pnpm 或另行构建 Addon。发布必须实际验证干净安装和离线预置，不能暗中把全局 Node 变成所有已有入口的启动前提。新代码预检服务确实缺失时返回明确 `TYPECHECK_UNAVAILABLE` 和恢复动作，不假装成功；现有玩法继续运行，历史部署恢复、查询、停用、聊天、编辑、独立导出不调用检查服务。保留原有 ESBUILD_MISSING 语义。
- Host 异步管理单个按需启动的独立进程，stdin/stdout 传有 ID 的有界 JSON，调用有期限、等待队列有上限。一次只检查一份输入，预热后复用声明与标准库；每次隔离用户文件，绝不跨世界复用用户 Program。取消待执行请求时出队；工作进程挂起仅回收本进程，丢弃迟到响应，不重发世界操作。启动/退出与 Host 生命周期相连。记录原始预检耗时和冷启动成本，不混入网关 RTT。

## 3. 真实语义与注入环境

Python 传 `{id, kind, entry?, files?, code?, mode?, signal?, grants, profile}`。`kind` 由工具内部决定，不能让模型自报“已检查”。辅助进程固定 `target=ES2022`、`lib=['lib.es2022.d.ts']`、`types=[]`、`module=ESNext`、`moduleResolution=Bundler`、`noEmit=true`，不用 Node/DOM 全局。仅加载允许的声明和虚拟文件。`CompilerHost` 限制 `fileExists/readFile/getSourceFile/realpath`、目录查找、模块和引用解析；任何绝对路径、越界相对引用、额外类型指令不得回退到任意宿主路径。禁止用全局环境补齐缺失声明。

`ts.createProgram` 从目标根文件解析依赖，分别收集 options/global、syntactic 和 semantic diagnostics；标准库/官方声明不完整是工具错误，不是玩家源码错误。CI 严格验证声明闭包，运行时允许只跳过已验证声明文件内部复查，不能跳过用户文件或把缺包当 any。`getTypeChecker()` 给出符号及签名供业务规则使用。严格校验语法与注入变量，用户提供的 `@ts-nocheck`、压错指令、替换官方 ambient module 不得造成假通过。

|入口|输入与类型|检查差异|
|---|---|---|
|工作区|快照内配置的真实入口及其可达模块；`@minecraft/server`/`server-ui` 直接解析锁定声明。`@minecraft/agent.ctx` 由实际 Scheduler.context 公共类型生成并用导出目标交叉测。|TS 开严格空值检查。未标注参数等风格项不作为硬阻止。只准运行目标支持的模块和导入形态。不能拿 esbuild 生成的 JS 替代 TS。|
|execute function|虚拟 `.js` 的 async 函数体，精确复现 `runtime.ts:169–190` 的模块值、`ctx`、`player: Player \| undefined`、`dimension: Dimension \| undefined`。|`allowJs + checkJs`，允许 return/await；类型导出不是运行值。对齐 UI 合并次序与同名 server 优先。|
|execute expr|同样注入，按原有去尾分号和同步 `return (表达式)` 包装。|不误开放函数体语句、顶层 await 或 import。|
|subscribe / put|按 `subscriptions.ts:196–210` 使用普通函数体、`__ev`、真实注入模块和权限对应的 `ctx`。|无快捷 `player`/`dimension`；只允许原有 signal 范围。普通 handler 可返回 Promise，不因推导而改成 async 函数。|

在受控声明里从模块符号导出运行值，不对着每个 Minecraft 类手抄一份。`ctx` 的共享调度来自 `ReturnType<Scheduler['context']>`，额外属性从 `EvalContext` 生成，`cmd` 仅按真实 grants 可用。动态 JS 的声明环境示例：

```ts
declare const world: typeof import('@minecraft/server').world;
type UseEvent = Parameters<Parameters<typeof world.afterEvents.itemUse.subscribe>[0]>[0];
```

先验证 signal，再通过实际声明解出 subscribe 回调第一参数，给虚拟 JS 的 `__ev` 加 JSDoc。不能将未经检查的 signal 字符串拼进源码。签名存在重载时按实际可用签名选取或给出歧义诊断。使用合成头尾位置表把虚拟偏移映射到用户行列；语法错误落在收尾括号上时定位真实输入末尾。JS 默认兼容空值策略，避免把 26 号游戏的 `null` 状态初值推断成不可变类型；单独校验明确缺失的快捷量。可选能力缺失、确实可能为空等以针对性提示说明。

## 4. 何时拒绝，如何修复

- 阻断：真实类型上不存在的确定成员、必需参数数量或类型不符、错误事件字段、不能解析的支持范围外模块、语法和既有准入错误。不要从诊断数字名单直接推导严重度；结合位置和目标符号，不建议安装 DOM/Node 或按近似字符串替换方法。
- 独立规则：仅在能证明目标是受管调度且异常分支改走真实 `system.runInterval` 时报告 `UNMANAGED_SCHEDULE_FALLBACK`，指向 fallback 行和原调用；保留旧版合法原生路径由 A 托管。错误处理逻辑明确抛出原异常、清理、返回业务失败均可。关键 catch 吞错、非字面量索引、`any` 等信息丢失给出解释；无法证明时不伪造 API 错误。现有 guards 不因类型通过而跳过。
- 工具返回既有 `status/reason/ok`，追加 `typecheck_status`、`diagnostics`、`type_profile` 与截断信息。用户错误 `rejected`、工具错误 `unavailable`；均未下发，`side_effects=none`、`execution_phase=not_started`。诊断按用户路径、位置去重，先错误后提示，最多 20 条，路径仅工作区相对路径。保留原始 `TS2551` 等，提供同类型候选，不把编译器建议当作等价替换。

```json
{"status":"rejected","ok":false,"typecheck_status":"failed","reason":"SAPI_TYPE_ERROR","execution_phase":"not_started","side_effects":"none","diagnostics":[{"file":"src/pong.ts","line":58,"column":30,"code":"TS2551","message":"World 上不存在 getPlayer","suggestions":["getAllPlayers","getPlayers"]}]}
```

## 5. 执行与源码地图

`workspace.py` 同一个 `snapshot()` 内先检查后生成 shim、esbuild bundle、外部 map（不嵌入 sourcesContent）、现有大小及 guards。`prepare_workspace` 返回内部不可变产物（代码、类型目标、映射标识），`ProgressGuard` 和无 progress 的工具走同一准备函数。下发时将这份产物和执行 ID 关联；不能凭模型参数跳过检查。`check_only` 不注册世界实例，不复用上轮可变文件。动态工具在 Gateway 现有鉴权、形态、guards 通过后、`_call` 前做同一检查；包括无 progress 路径。避免对已检查的 bundle 做第二次 JS 语义判定。

Host 用 `(world, owner, target, execution_id, instance_id)` 关联不可变 map；`compile_hash` 保留为既有产物标识，不单独作为 map 键。相同 JS 可能来自不同行号的 TS。map、包装偏移和源相对路径只存 Host，先放入 pending 后发包；确认替换后旧索引限时保留，明确拒绝则释放候选，未知写等待核实。活跃索引不被普通历史淘汰，超限须显式报告。C 按具体版本消费。发布前用错误版本的地图做一次反例测试。
