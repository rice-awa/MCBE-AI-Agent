# C · 先验证规则来源，再调整允许范围

## 固定样本与反证

| 请求前缀 | 原始观察 | 复现与判定 |
| --- | --- | --- |
| `02afc502` 别墅 | x=-17…-5、z=29…41，含端点；远端拒绝，Host 循环检查通过 | 保留负数和双层块，检查 169 个坐标；与建造前的查询分开，拒绝本次不代表前序操作未生效 |
| `355758fb` 贪吃蛇 | i、j 从 0 到小于 13；远端拒绝，执行 0 ms | 保留场地只读检查，核对 `remote_receipt`、`execution_phase`、`side_effects`；不能归咎于同轮文件锁 |
| `28d3dfe7` 色盲派对 | `put_js_deployment` 的回调内 `for(let i=24;i>0;i--)` 被判边界不明 | 比较顶层、已知调度回调、未知函数回调。原始 Host 分析为外层倍率未知，不是 24 超过预算 |
| `581238de` 乒乓球 | 解构 `[block,type]` 时推断 `string | Block`，TS2339 涉及 `setType` 和 `typeId` | 对比原始 JS、对象 `{block,type}`、显式元组 TS 与真正的字符串误用；不能凭类型报错断言发生运行时异常 |

## 版本核查

`93cc9c7` 移除了 `use for...of/for...in or ctx.repeat` 的统一拒绝分支。前两例审计有远端回执且返回该旧文案，只证明行为与当前源码不符。按源码 → 构建脚本和 manifest → 世界启用的包 UUID、版本及重复安装 → READY_V2 后能力和无副作用探针核对。修改世界前保留原始加载证据。今天加载的版本不能反证历史加载版本；历史无法确定时分别记录两者。

先检查现有协商字段是否能标识 Addon 构建、guard 规则及支持能力，已有信息送入 A 的内部事件。字段不足时记录缺口；需 SDK 扩展的部分依赖独立 SDK 发布，不增加私有握手、降级栈或自造版本号。版本不一致优先更正加载包，不因旧包拒绝而收紧模型语法。

## 规则与诊断

- `services/agent/dynamic_js/{guards,loops}.py` 与 `MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/{guards,loops}.ts` 共用 `tests/fixtures/dynamic_js_guards.json`。当前展开预算 256，两层 13 次计入 13 + 169 = 182，不是 169 次预算。保留方向、整数安全、块边界、计数器修改和嵌套乘积校验。
- 仅在能识别调度语义且运行时确有频率、累计或存活期资源限制时，以单次回调为计量边界；不能因出现某个函数名就放行。测试 256、257、错误更新、回调嵌套和不可证明上界。没有可执行预算时保留限制并报告缺口。
- `services/agent/preflight/` 区分一次性 JS 与工作区 TS；先检查推断和源码定位，再决定是否存在可证明的误报。优先用对象或明确元组示例修复写法，不屏蔽整类 TS2339。A 保留行列、类型差异、拒绝阶段等事实，耗时进内部事件。
- 离线只复现静态判定及安全测试夹具，不直接重放审计中的建造、持久部署或计时脚本。回退时恢复两端匹配的规则和构建物，不重放效果未知的操作。

## 2026-12-27 离线核对结果

只读核对 `audit.sqlite3` 中各请求按时间排序的 `execute_tool` span，区分该段代码与同轮其他操作。下表的次数是历史上从首个被拒片段到后续相关调用的改写数，不代表整轮重试数。四次拒绝均为 `not_started / none`；后续结果单列。

| 请求 | 首份代码及拒绝证据 | 历史改写及下一次回执 | 当前离线判定 |
| --- | --- | --- | --- |
| `02afc502` | 含负坐标的双层扫描；远端 `GUARD_REJECTED`，`remote_receipt=true`，排队 2 ms、执行 0 ms、往返 580.30 ms | 1 次，改用 `for...of` 并合入建造，`completed / possible`，非原查询单独复验 | 原片段通过 Host 准入、JS 预检与构建物准入；脱敏遍历返回 169 个不同坐标 |
| `355758fb` | 场地检查同样远端拒绝，`remote_receipt=true`，排队 1 ms、执行 0 ms、往返 884.19 ms、估算传输 883.19 ms | 1 次，`ctx.repeat(169, ...)`，`completed / possible`，不代表创建了游戏 | 原片段通过两端准入与 JS 预检；独立遍历返回 169，与文件竞争无关 |
| `28d3dfe7` | `world.afterEvents.playerHotbarSelectedSlotChange` 正文顶层 `ctx.every('dance',2,()=>{...})`，回调中的 `if` 内洗牌；Host 先以倍率未知拒绝，未下发。移到顶层还能复现 `tiles[i]=...` 被误当计数器赋值 | 1 次，改用 `tiles.forEach`，仅 `persisted / deployment_state` | 原片段通过两端准入；预检仍有 `UNCHECKED_TYPE` 警告。离线事件夹具首拍记录 24 到 1，停用后不再增加 |
| `581238de` | Host 预检 `SAPI_TYPE_ERROR`，`execute.js` 1:386、1:643 的 `TS2339`（`setType`、`typeId`），未下发 | 1 次，改用对象，`completed / possible` | 原 JS 仍诊断 `string \| Block`；JS 对象、TS 显式元组和显式对象数组通过，真实字符串误用仍拒绝。TS 空数组未注明元素类型还可能推断为 `never[]` |

没有执行审计脚本。对原始代码仅运行 Host guard、固定声明的静态预检和从构建物中单独取出的 `checkCode`。主树原 `dist/scripts/main.js` 也接受两例扫描，但拒绝洗牌；共享工作树按 SDK `v0.4.5` 源构建的 `dist/scripts/main.js` 与共享夹具 36 个正例、87 个负例全部一致。候选行为包 header UUID `60411f7f-774b-4269-b1cd-f58ebe702995`，版本 `2.10.1`，不可用作历史或当前世界的加载证据。

`server.v2.ready(connection_id)` 暴露 `version` 与协商后的 `features`（候选 `metadata/1`、`notifications/1`、`reverse/1`、`stream/1`），可交内部事件记录。产品构建、guard 版本和脚本能力未知；`eval_ping` 是另一次业务探测。若需在握手中提供产品身份，依赖独立 SDK 发布。未提供受控世界的实际启用包与加载记录，历史具体构建无法确定。两次游戏遍历、部署触发与清理、四例玩法效果均未实机验证，按[构建说明](../../../../../docs/build-addon.md#排查脚本规则不一致)核对。

内联 JS 的单次入口和每个可识别的顶层 `ctx.every` / `ctx.after` 回调独立计 256，回调内按顺序相加和嵌套乘积计数。`Scheduler` 至少间隔 1 tick，未完成不重入，`after` 一次；周期调度完成 N 拍的静态计数循环上界为 `256 × N`，没有终身累计上限。`TimerOwner` 每实例 16 个资源位（含根监听），原生跟踪资源和受管调度全局共 64 个。此规则不计所有 JS 操作，不是运行时指令限额。

只读访问 `ctx.ownerName`、`ctx.request_id` 不影响识别。工作区通过 `@minecraft/agent` 引入的 `ctx` 来自 `__ctx`，注册位于 esbuild 的 IIFE 中，不能按内联顶层注册计量。真实工作区编译测试覆盖 `every` 与 `after`：回调内直接写计数循环时拒绝下发，诊断映射到 `nested/src/main.ts` 第 3 行第 3 列。
