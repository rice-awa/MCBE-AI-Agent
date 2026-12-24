# 验收记录｜离线验证与实机待验项

基线 `33b147e`；规划和复审原文单独提交在 `1f70b2b`。第一批 `d1c7093`、第二批 `643a2c2`、第三批 `73797e6`，复审修复 `a6cabbf`。复审观察列为原报告，实测列为本次复现和验证。

## 离线反例与对照

| 项 | 输入及复审观察 | 候选应观察到 | 实测 |
|---|---|---|---|
| A1 | main.ts 从 ./helper.js 引用 x；helper.ts 与 helper.js 分别导出 from-TS、from-JS。复审运行 TS、导出 JS | 三目标实际执行均输出 from-JS；移走 JS 后均为 from-TS；再删 TS 明确失败 | 原实现实测 from-TS / from-JS / from-JS。test_entry_graph_agrees 在移开工作区后运行 npm run build，三者输出均为 from-JS；改名后均为 from-TS，再删除 TS 则三者均失败。 |
| A1 变体 | 二级目录再导出、同名不同目录、无扩展名、显式引用两份、换入口 | 按每条引用确定目标，不全局替换；业务标记一致，不要求 IIFE 与 ESM 字节相同 | nested/index.ts 同时再导出 ../helper.js 和 ../helper，另放无关 nested/helper.ts，三者均输出 from-JS from-TS。test_resolution_changes 另验换入口、改名及删除。 |
| A2 | players/Zed/old.d.ts 写入 declare const old: ;。复审导出成功但 npm run build 报 TS1110 | 无关声明不入包，必要声明和数据可用；把错误移至必要声明应暴露诊断 | 旧工程构建报 TS1110。入口工程不含旧声明；test_dev_type_closure_and_missing_type 保留两层声明、传递 import type 和纯类型 UI，独立重建输出 ready；删除 schema.d.ts 后定位到 src/types.ts 的 ./schema。 |
| A3/B1 | 临时工作区预置匹配的旧 meta.json 和输出 stale 的 main.js。复审导出 stale | 两次导出及重启后均为 current；旧文件原样，无新增 build 缓存；错误源码不发布 | 基线真实导出 `console.log("stale");`。修复后跨两个 Python 进程依次 runtime、runtime、dev、runtime 均为 current，旧文件内容和集合未变。错误源码返回 COMPILE_FAILED，上一版仍在。相邻断言见 test_export_inputs、test_export_compiler、test_export_failures、test_export_lease。 |
| A4 | 每种 after 事件按本人、他人、非玩家、来源缺失各一次 | 每种 hits/filtered/successes/failures = 4/3/1/0，实际标记一次；失效实体另测 | 两个 after 修复前均为 4/4/0/0，修复后均 4/3/1/0，各写一次；实体失效后 5/4/1/0，没有追加写入。before 同步只取消本人；世界订阅可接收他人事件。Host 即时及脱敏历史保留计数。 |
| B2 | 同规则、换规则、无证明、直接 JS、非管理员 | 成功工作区同规则 Host 一次，Addon 另验；变化重检，拒绝零下发 | 基线仅预检一次、四种下发各两次；候选仅预检、无进度执行、带进度执行、调度、持久发布各扫描一次，规则变化重新扫描。普通 JS、替换报告和手工包装均走检查；撤权等拒绝不发执行或清理请求。test_workspace_admission 8 通过。 |
| B3/C1 | 成功、拒绝、partial、unknown、迟到停用、截断空行 | 逐例并排记录模型字段/字节、桥调用、进度、审计与历史；新实例继续收故障 | 见第二批模型输入对照及第三批生命周期记录。 |

### 第一批验证环境与命令

Linux x86_64，Node 22.23.5、pnpm 11.20.0、Vitest 4.1.10、@minecraft/server 2.8.0、SDK 0.4.4。Addon 运行 `node_modules/.bin/vitest run tests/bridge/eval tests/bridge/script-replay.test.ts` 191 通过，`pnpm test` 317 通过，`pnpm build` 含协议校验、TS 和打包通过。Host 的 test_list_history_private_once、test_list_subscriptions_filters_by_owner、test_registry_preserves_scoped_totals 共 15 通过。

### 第二批：模型输入与内部回执

用同一入口和 FakeBridge 脚本，在基线和候选分别经 FunctionModel 抓取下一请求的 ToolReturnPart。表中为顶层字段数和紧凑 JSON UTF-8 字节数（非 token 数），历史字节指 JSONL 重读后的工具内容。步骤审计列给出业务状态，桥方法均省略 eval_；每个非空方法只调用一次。第二批剔除执行 ID、耗时等变量后，桥调用、进度、步骤审计、动态 JS 审计和历史与基线一致。表中采用第三批复测值，回退消息和动态 JS 审计字段的变化见 C1。

| 场景 | 模型字段 | 模型字节 | 桥方法 | 进度 | 步骤审计 | 历史字节 |
|---|---:|---:|---|---|---|---:|
| 仅预检 | 20→3 | 726→134 | — | — | checked | 726 |
| 本地参数拒绝 | 12→12 | 482→482 | — | not_sent | rejected | 482 |
| 远端准入拒绝 | 32→21 | 1085→535 | deployment_put | failed | rejected | 1085 |
| 重复解绑 | 8→7 | 205→174 | unsubscribe | failed | rejected | 205 |
| 已保存未核验 | 32→22 | 1606→813 | deployment_put | acknowledged | executed | 1606 |
| 入口失败但已保存 | 32→22 | 1213→657 | deployment_put | partial | failed | 1206 |
| 存储未知 | 32→22 | 1268→726 | deployment_put | unknown | unknown | 1273 |
| 迟到停用 | 7→6 | 200→187 | deployment_disable | acknowledged | executed | 200 |
| 截断空行 | 8→6 | 225→195 | registry | — | executed | 141 |
| 过滤计数 | 8→6 | 312→282 | registry | — | executed | 228 |
| 登记调度 | 24→14 | 1133→627 | execute | acknowledged | executed | 1133 |

无告警的预检成功只给 status、code_bytes、message；拒绝保留原因，重复解绑保留远端 NOT_FOUND，入口失败保留已保存及可能副作用，存储未知不变成失败。列表在 data 中保留总数、truncated、filtered；历史去掉私有错误且工具 ID 配对。迟到停用仅核销旧执行，新实例仍接收故障。回归入口：test_script_model_view、test_script_feedback、test_workspace_execution。

### 性能对照（第二批候选）

复用[已有样本定义](../archive/2026-12/12-19-workspace-export/evidence.md)，每工程 25 个约 1 KiB 模块，入口只引用 x0；预热 1 次，至少 10 次取中位数。基线和候选同机同版本，改动 x0 与不改重复导出分列。无缓存后不把重复导出称为命中。

| 工程数 | 版本 | 快照/解析/编译 ms | 首次/重复导出 ms | 并发聊天 ms | 扫描/读取次数 |
|---|---|---|---|---|---|
| 1 | 33b147e | 39.33 / 71.95 / 39.64 | 106.53 / 44.56 | 60.23 | 3 / 105 |
| 1 | 候选 | 57.85 / 72.98 / 41.44 | 141.73 / 91.17 | 90.37 | 2 / 79 |
| 20 | 33b147e | 617.81 / 239.00 / 313.21 | 953.25 / 940.70 | 92.01 | 3 / 2081 |
| 20 | 候选 | 736.04 / 70.87 / 40.30 | 867.61 / 674.42 | 107.94 | 2 / 1561 |

20 工程的编译和预检耗时下降；单工程导出、两组快照和并发聊天在本轮更慢。共享机器另有并行测试，不能据此断言所有负载都提速。移除了缓存键遍历、旧 meta.json 搜索、正常 dev 全树收集和源码字符串扫描。仍保留复制前后两次一致性读取、快照复制、适配器及已安装模块版本读取。运行预检按需读取入口依赖，编译器仍需读取实际输入；dev 从同一次编译图补齐被擦除的类型。

快照受并发修改时仍拒绝交付；取消先等待复制线程或编译子进程退出，再清理快照。test_workspace_snapshot、test_cancel_reaps_compiler、test_cancel_waits_for_snapshot、test_snapshot_exit_preserves_cancellation 共 5 通过。

### 性能测量口径

从基线和候选各自的仓库根运行 `PYTHONPATH=.:tests <主树>/.venv/bin/python <主树>/.trellis/tasks/12-20-script-delivery-consistency/bench.py`。Linux 7.0.0-48 x86_64，Python 3.14.4，esbuild 0.27.7。首次指本轮修改 x0 后的 runtime 导出；重复指不修改源码立刻再导出。总耗时包含写锁、快照、编译、组包、发布、清理和审计。快照计至可读，编译含 esbuild 解析依赖图及基线缓存处理。工作区解析与 TS 语义预检在独立快照上单独测量，不计入导出。聊天是提交至 FunctionModel 终态。预热时统计一次 runtime 导出 Host 的 os.walk 次数和 .ts 读打开次数，不含编译器子进程或输出写入。

### 第三批：C1 传输与业务回执

- 基线 FakeBridge 在 Host 发出取消后暂停其回执，再让 SDK 超时：首个取消命中仍发了第二次；首个取消未命中时审计反而先记录 hit、再记录 miss。修复后同一请求先等首个回执，命中只发一次，明确未命中才按线 ID 补发（miss → hit），执行终态始终为 unknown。没有重发业务请求。
- 新增无效信封、发送前拒绝、业务失败和发布关联失败的审计对照。无消息的 ENTRY_FAILED / STORAGE_STATE_UNKNOWN 之前都被描述成“附加包拒绝了动态 JS 请求”，现分别为入口执行失败和结果无法确认，已保存与未知证据仍在。重复解绑和迟到停用的动态 JS 审计补上 rejected / executed 状态；旧停用不清新版。11 例的桥调用与进度分类不变。
- 第一轮网关、故障、进度和回放 195 通过；调整审计和只读补查后相关 44 通过；错误消息与持久化分支 10 通过。基线曾有一次 dev 回放打包超出 60 秒，候选的独立构建与双包回放已通过。具体断言见 test_cancel_in_flight_when_sdk_times_out、test_execute_audits_classified_outcome、test_audit_write_failure_does_not_change_the_result 和 test_script_feedback。

### 主代理复审与复测

在 `643a2c2` 上另构造两个入口，均复现了会影响交付的差异。

1. `package.json` 声明 `sideEffects:false`，入口只用 `import "./init"` 注册副作用。工作区打印 init、main，runtime 只打印 main，尽管编译清单仍列出 init。统一忽略裁剪标注后，两个目标均打印 init、main；独立工程也按相同选项打包。
2. 对同一 `./a.js` 同时导入值 x 和类型 T，类型文件 a.ts 的同名值为数字，a.js 的值为字符串。原实现按导入顺序选错类型或报引用冲突。现在分别跟踪类型、运行引用；`test_type_and_value_same_specifier` 的两种顺序在三目标均打印 init、from-JS；改 JS 为数字后，工作区报 TS2322。

复审还发现模型回执投影的类型范围包括框架专用工具发现与能力加载回执。限制为普通脚本工具结果后，`test_script_model_view.py` 5 通过。

### 最终候选回归

仓库根目录运行以下离线检查，前两组分别 197、404 通过，合计 **601 通过、无跳过**。Addon 复用上文同一版本完整 317 项与构建结果。Ruff 通过；mypy 检查变更的 15 个生产文件，仍返回非零，与 33b147e 逐行对照均为下游 8 个文件的相同 9 项既有错误，变更文件无新增报错（基线不含新增的 dynamic_receipts.py）。涉及 tools/audit/{store,span_mapping}、services/gateway/delivery、services/agent/{mcp,history,tools/export,application} 和 config/observability，未在本任务改动。

```bash
.venv/bin/python -m pytest -q tests/test_export*.py tests/test_workspace*.py tests/test_script_preflight.py tests/test_script_replay.py --tb=short --disable-warnings
.venv/bin/python -m pytest -q tests/test_dynamic_js*.py tests/test_script_feedback.py tests/test_script_model_view.py tests/test_agent_prompts.py tests/test_skills.py tests/test_progress*.py tests/test_agent_budget.py tests/test_audit_integration.py tests/test_audit_trajectory.py --tb=short
.venv/bin/ruff check $(git diff --name-only 33b147e -- '*.py')
.venv/bin/python -m mypy --explicit-package-bases $(git diff --name-only 33b147e -- 'services/*.py')
```

### PR #54 回放修复

首次全量 CI 的两条 Python 流程均在 `test_session_25_timeout_then_fill` 的两种分支失败：模型视图去重丢失了与取消请求关联的 `data.execution_id`。`execute_js` 改为只移除同值的顶层副本，不同值和原始回执均保留。原回放断言不变，另以 `test_execute_js_preserves_nested_execution_id` 覆盖去重和不同值场景。

## 实机记录｜未实机验证

按用户决定，实机项保留待验。沿用 [T12 原验收表](../12-19-script-world-acceptance/evidence.md)。测试负责人准备授权世界备份、两名独立玩家、匹配的 Host/Addon 与干净导入环境；记录客户端版本、候选提交、脱敏世界代号、包 UUID、版本和实例对应关系。无条件时停在此处，不推断通过。

| 项 | 操作与判定 | 现场证据 |
|---|---|---|
| C2 身份 | A/B 分别认证，同名 key 轮流拾取和丢弃，解绑再触发；仅本人派发，before 仅取消本人。重进世界两次并切另一个世界，文件、锁、进度和故障不串 | 待双端画面与计数 |
| C2 故障 | 首拍报错后同进程重连 resume，换版、切会话、撤权；仅原有效发布者收到一次，分别核对模型消费、私聊提交、可见次数 | 待脱敏回执与双端对照 |
| C3 生命周期 | 顶层计数、每 40 tick 计数和事件同时观测。启用重进只初始化一次；停用关 Host 重进、重建后删除重进均不复活；另测满额、迟到替换、异常清理后再次执行 | 待版本、实例、计数和重进顺序 |
| C4 runtime | 相同入口与数据，干净世界只导入 BP/RP，断开 Host；核对依赖 UUID、UI 文案、模块标记、一次交互和周期次数 | 待源世界与目标世界对照 |
| C5 dev | 移走原工作区及共享链接，在独立目录按导出 README 安装构建，加载后复做 C4；改标记重建确认可继续开发 | 独立安装和构建见下；待客户端加载、交互及画面 |
| C6 smoke | 按仓库发布清单核对 READY_V2、sender/source、双人 AI/@ai、会话切换与重连恢复、CJK/emoji 461 B、长响应、断线清理、拒绝旧端和无包 | 待逐项记录 |

同一候选的现场证据可引用已有有效记录，不重复执行。未知写入先停并核对，不自动重放。不可提交密码、令牌、原始聊天或真实玩家隐私。

### C4/C5 离线交付对照

在仓库外生成 runtime 和 dev，移走工作区。入口显式引用 helper.js（同目录有 helper.ts），使用 ActionFormData 和每 40 tick 的计数器，另放无关错误声明。Node 22.23.5、npm 10.9.9；工程无 node_modules 链接，按 README 执行 npm install（335 个包）、npm run build 通过。npm run lint 首次仅因测试入口的 Prettier 格式失败；用工程内 Prettier 格式化测试入口后 lint 通过。运行包和 dev 的 dist/scripts/main.js 在隔离 Node 模块中分别注入模拟 server 与 server-ui：各注册 1 个 40 tick 定时器和 1 个物品事件，调用两次计数为 1、2，一次交互得到标题 from-JS、正文 2、按钮 OK。将独立工程的 helper.js 标记改为 edited-JS，重建及相同检查通过，标题随之改变。此处没有客户端加载或真实游戏画面。

复审修复后在新的独立目录重做安装，实际使用 TypeScript 5.9.3、esbuild 0.27.7。runtime 和 dev 的宿主编译标识同为 `cefbf7b1cfcaaeab`；npm run lint、npm run build 通过，模拟交互与上述记录一致。更改标记后 npm run mcaddon 生成双包，npm run build:production 移除了测试用 dev 标签并产出 dist/debug/main.js.map，两次产物均重新验证到 edited-JS。未实机验证。
