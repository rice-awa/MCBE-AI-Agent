# 动态 JS 与工作区代码审查：执行可靠性与防御设计取舍

**审查日期**：2026-12-19 ｜ **基线**：`dev` / `b5df508`（含 PR #51）｜ **状态**：审查完成，修复待实施，未实机验证。

**建议先修复可能交付错误产物、无法停用脚本或丢失故障反馈的问题，再删减重复检查。** 保留管理员权限、世界隔离、受管资源清理和持久化写后验证。最值得直接删除的是取消订阅前的全量查询：它没有增加归属保护，反而让部分真实存在的订阅无法取消。

本次按完整功能审查，覆盖 Agent 工具与 Skill、Host Gateway、Addon 执行与持久化、故障反馈、工作区租约、TypeScript 预检、编译和两种导出模式。使用约定见[动态 JS 指南](../../../docs/dynamic-js.md)；[12 月 12 日的审查](dynamic-js-execution-review-20261212.md)记录的是更早的实现。

## 1. 优先修复的六类问题

| 编号 | 影响 | 证据 |
| --- | --- | --- |
| P1-1 | runtime 导出旧代码，dev 工程缺文件，均报告成功 | 真实 esbuild、临时工作区 |
| P1-2 | 持久化预算写满后无法停用运行中的部署 | 真实部署模块、模拟世界存储 |
| P1-3 | 清理异常使后续执行持续 BUSY，或迟到的超时回调误停工程 | 模拟引擎异常与定时器 |
| P1-4 | 旧停用回执使同 ID 新版失去故障跟踪 | FakeBridge 乱序回执 |
| P1-5 | 同名请求未拿到租约，写入检查却能通过 | 直接验证租约方法并核对写入调用点 |
| P1-6 | 导出清理可能删除刚返回给玩家的目录 | 临时导出目录、固定同秒 ID |

### P1-1　让缓存和 dev 工程覆盖真实编译输入

[工作区预检](../../../services/agent/script_preflight.py#L139)接收 TS、TSX、MTS、JS、MJS、JSX；[导出源码筛选](../../../services/agent/export/compiler.py#L48)仅包含前三种。这个筛选结果同时影响[缓存命中](../../../services/agent/export/compiler.py#L382)和[开发工程复制](../../../services/agent/export/dev_project.py#L61)。导出时 esbuild 还可以读取未被这两处统计的输入。

在临时工作区中，令 `src/main.ts` 为：

```ts
import data from "./data.json";
console.log(data.title);
```

| 操作 | 实际结果 |
| --- | --- |
| 将 title 设为 first，导出 runtime | 产物包含 first |
| 只将 title 改为 second，再次导出 runtime | 返回 exported，产物仍为 **first** |
| 导出 dev | 返回 exported，但工程中**没有 data.json** |

这是导出路径的复现，工作区运行预检本身不接收 JSON。对预检支持的 JS 也存在同类差异：入口引用的 `helper.js` 出现在预检文件列表中，却不在导出源码列表中。

**建议**：以入口实际依赖为准，确保参与编译的文件也纳入缓存失效和 dev 复制。明确不支持的输入应在导出前给出诊断。先测量典型工程冷编译与缓存命中的耗时；若收益很小，优先删除持久编译缓存。若保留，除源码外，还需覆盖影响产物的配置、编译器版本和适配代码。

**验收**：仅改依赖、入口不变时，runtime 产物反映修改；dev 工程离开原工作区后仍能独立构建。

### P1-2　发布时为停用状态预留存储空间

[存储写入](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts#L223)限制为 24 KiB。[事件停用](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts#L647)和[工作区停用](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts#L694)都先写入新记录，再释放旧实例。

当时间戳长度不变时，`true → false` 增加 1 字节，`ready → disabled` 增加 3 字节。模拟世界中两份工作区部署合计恰好 24,576 字节，停用返回 `STORAGE_BUDGET_EXCEEDED`，原记录仍为 `enabled: true`，活动任务数仍为 1。

**建议**：新增或替换部署时，按全部记录都能转为停用状态所需的序列化大小校验。对已经满额的旧存档，明确报告仍在运行，并提示先释放空间。不要在持久化失败时假报停用。

**验收**：边界容量下事件和工作区部署均可逐个停用；重载后已停用实例不恢复。

### P1-3　超时监视器失效与底层定时器解绑应分开

- [一次性执行收尾](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/execute.ts#L359)：模拟首次 `clearRun()` 抛错，后续释放语句被跳过，活动记录仍为 1，第二次执行返回 `BUSY`。
- [持久工程监视器](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/workspaceDeployments.ts#L159)：虽然捕获了解绑异常，但回调没有检查入口是否已经结束。模拟发布成功后触发遗留回调，已注册的周期任务被取消，记录仍为启用状态。

**建议**：共用一个轻量的监视器结束逻辑。先将回调标记为无效，再尝试解绑；迟到回调立即返回。执行器的全局占用和活动记录在不可跳过的 finally 中释放。

**验收**：解绑抛错后，下一次执行可启动；迟到回调既不会重新调度自己，也不会取消成功发布的实例。

### P1-4　停用和删除回执必须对应实际处理的实例

[Gateway 管理操作](../../../services/gateway/dynamic_code.py#L900)收到成功回执后按部署 ID 调用 [ScriptRegistry.stop](../../../services/agent/script_feedback.py#L282)。世界部署会匹配同 ID 的多位发布者。

复现顺序：A 停用旧版，游戏端处理完成但回执延迟；B 发布同 ID 新版并收到成功回执；最后 A 的回执抵达。此时 B 的记录被标为 `superseded`，新版仍可能运行，但 Host 不再正常跟踪它的故障。

**建议**：让 Addon 返回实际停用或删除的执行 ID、版本或实例标识，按该对象结束跟踪。若暂时不改契约，至少限定在发请求前已存在的记录中。不要靠延迟或增加补查次数推断操作顺序。

**验收**：覆盖两位管理员、同 ID 替换、旧停用和删除回执迟到；新版异常仍只投递给新发布者的原对话。

### P1-5　展示持有人和授权写入应采用不同判断

[WorkspaceLock.held_by](https://github.com/rice-awa/MCBE-AI-Agent/blob/b5df5088c493930605a5cd597d308db7cfbac3ac/services/agent/workspace_lock.py#L173)允许 token 为空时仅匹配玩家名；[文件写入入口](../../../services/agent/workspace.py#L195)也使用该方法。

同一世界中，请求 A 以 Alex 身份获得锁，请求 B 同名但 request ID 不同。B 申请锁返回失败，随后调用 `held_by("Alex", None)` 却返回 True。这里验证的是写入判定，不是两台真实客户端并发写盘。

**建议**：状态展示可以只看玩家名；实际写入用一次严格的 `owns_lease(player, token, request_id)`，缺少 token 即拒绝。让[导出租约检查](../../../services/agent/export/service.py#L361)复用该判断，删除先查 held_by、再查 status、再手动比较的重复逻辑。

**验收**：同名不同请求、空 token、过期 token 均不可写入；旧请求不能释放新租约，持有者可正常续期。

### P1-6　导出保留策略必须保护本次产物

[导出 ID](../../../services/agent/export/service.py#L390)由秒级时间戳和随机后缀组成，[历史清理](../../../services/agent/export/service.py#L630)却按名称倒序排列。

设 `keep_exports=1`，依次产生 `20261219-121212-ffff` 和 `20261219-121212-aaaa`。第二次返回 exported，但新目录已经被删除，旧目录反而保留。

**建议**：清理时排除本次已发布目录，剩余名额按实际生成顺序分配给历史产物。无需引入额外数据库。

**验收**：同秒连续导出时，最新回执指向的目录存在，保留数量符合配置。

## 2. 其他影响可用性和交付的问题

| 问题 | 观察与建议 |
| --- | --- |
| [导出依赖识别](../../../services/agent/export/compiler.py#L119) | 同一行第二个 import 未被识别，实测 JS 中存在 server-ui 而 manifest 缺少它。注释中的旧 import、另一玩家未被入口引用的旧工程也可能误阻断导出。runtime 按入口依赖图生成清单，dev 明确源码复制范围。 |
| [模块版本选择](../../../services/agent/export/service.py#L458) | [快照](../../../services/agent/workspace.py#L87)排除了 node_modules，[版本解析器](../../../services/agent/export/templates.py#L193)却从快照读取安装版本。实测声明 ^2.6.0、安装 2.8.0，manifest 写成 2.6.0。创建快照时单独采集所需版本元数据，不复制整棵依赖目录。 |
| [编译器选择](../../../services/agent/export/service.py#L424) | [统一编译器](../../../services/agent/workspace_compiler.py#L55)准备失败后，导出仍可能重新选择原始配置路径。生产路径应消费统一准备结果；缺少 esbuild 时保留 dev 源码导出和 warning。 |
| [导出期间的租约](../../../services/agent/export/service.py#L263) | 自动获取的 token 只存于导出函数局部变量，[常规续期](../../../services/agent/budgets.py#L23)读取的是 AgentDeps。短租约、长编译时可能在失去锁后继续导出。让自动获取的租约也覆盖完整导出周期，发布前验证仍属本次请求。 |
| [编译取消](../../../services/agent/export/compiler.py#L411) | 导出只在超时时终止子进程；[运行编译](../../../services/agent/workspace.py#L343)还处理了任务取消。统一取消时的进程结束与回收，取消继续向上传播。 |
| [个人订阅的触发玩家](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/subscriptions.ts#L359) | 模拟 scriptEventReceive.sourceEntity、entityHitEntity.damagingEntity 时，本人触发却只记 hits，成功和失败均为零。按信号提取可信玩家并单列 filtered；无法确认归属时继续拒绝个人派发。 |
| [列表截断](../../../services/gateway/dynamic_code.py#L1050) | [Addon](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/index.ts#L25)按 60 KiB 截断。模拟 size=3、truncated=true、entries=[]，Host 返回 size=0 且丢失截断标记。保留截断信息，区分本页数与本人总数，不能据缺项推断任务已停止。 |

## 3. 哪些防御可以删，哪些应保留

### 建议直接删减

1. **取消订阅前的全量查询。** [Host](../../../services/gateway/dynamic_code.py#L950)先读取整个注册表再判断归属，[Addon](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/subscriptions.ts#L449)已按 owner + key 精确删除。模拟 160 个长中文 key，列表只返回 149 个，最后一个实际存在但会被误判为 NOT_FOUND。保留 Host 管理员校验，由当前玩家构造 owner，直接删除一次，按 removed=false 返回 NOT_FOUND。回归测试应验证无法删除其他玩家的同名 key。
2. **纯本地预检失败后的远端清理。** [execute](../../../services/gateway/dynamic_code.py#L544) 和 [subscribe](../../../services/gateway/dynamic_code.py#L669) 在准入前就登记清理。仅有一次 SAPI_TYPE_ERROR 的轮次仍发出 eval_cleanup，收尾可能多等约 2 秒。把登记移到[真正派发前](../../../services/gateway/dynamic_code.py#L245)，已经发出但回执未知的操作仍要清理。
3. **Addon 内重复检查工作区候选代码。** [部署入口](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts#L439)和[候选启动](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/workspaceDeployments.ts#L110)检查同一份不可变代码。让新发布和恢复统一经过候选启动检查，避免遗漏其他部署类型的准入。
4. **Skill 目录对无关工具的依赖。** [可见性判断](../../../services/agent/skills.py#L74)要求同时拥有四个动态 JS 工具。实测管理员仅启用 read_skill 加 execute_js、run_workspace 或 export_workspace 时，相应 Skill 均未展示；只开 workspace_status 反而可能提示调用未启用的 read_skill。按实际可用入口展示，保留管理员与世界绑定要求。
5. **Skill 中不可调用的接口说明。** [动态 JS Skill](../../../skills/dynamic-js/SKILL.md#L125)和[工作区 Skill](../../../skills/script-workspace/SKILL.md#L19)提到了内部 eval_registry。模型应按生命周期使用 list_js_subscriptions 或 list_js_deployments。工作区公共类型只提供调度器，调用 ctx.cmd 在预检时即报 TS2339，应纠正文案而非扩张权限。

### 先测量再决定

[工作区快照](../../../services/agent/workspace.py#L90)对源码树做两遍摘要和一次完整复制，然后预检读取候选源码，运行编译再复制可达文件。同步磁盘操作位于异步调用路径上，大目录可能拖慢其他玩家请求。优先将批量磁盘操作移出事件循环；再用单项目、多玩家共享目录分别测量快照、预检、编译、缓存命中的耗时和聊天延迟。没有测量依据前，保留快照一致性检查。

### 应保留的保护

| 保护 | 保留理由 |
| --- | --- |
| 默认关闭、管理员权限、显式玩家身份 | 脚本具有行为包权限；同连接可能有多位玩家 |
| Host 与 Addon 双端准入、TS 语义预检 | 分属不同执行边界；预检可在改动世界前发现错误 |
| 世界级写锁、请求租约、稳定快照 | 防止不同请求互相覆盖，确保检查与执行对应同一份输入 |
| 候选实例、存储写后读回、失败回滚 | 替换失败时保留旧实例，避免存储与运行状态分离 |
| UNKNOWN 独立终态、执行与实例标识 | 超时不等于未执行，不能盲目重放有副作用的操作 |
| Source Map、运行时故障反馈 | 长期玩法可能在回复后才报错，需要定位到源码与原发布者 |

## 4. 架构调整与实施顺序

**先统一行为，再拆文件。** Gateway 的公开入口保持不变，逐步将传输与取消、发布与补查、审计分别交给明确的模块。管理目标可用 deployment_id；处理回执时则要识别具体的 execution_id、version 或 instance_id。turn_id 负责本轮资源归属，generation 负责生命周期失效，不能互相替代。

工作区应共享源码快照、输入识别与依赖信息，但保留两个编译目标：当前世界运行生成 IIFE、API 适配和 Source Map；独立导出生成 ESM、双包 manifest 或开发工程。导出不能因此新增“必须开启动态 JS”或“必须安装预检器”的条件。

| 批次 | 建议范围 | 完成依据 |
| --- | --- | --- |
| 1. 正确性 | P1-1 至 P1-6 | 各条复现转为回归测试，验证旧版、新版、失败和取消后的实际状态 |
| 2. 减少无效防御 | 直接取消订阅、推迟清理登记、合并同端 Guards 和租约判断 | 少发无效请求，跨玩家隔离、未知回执清理和恢复准入仍成立 |
| 3. 工作区交付 | 依赖图、版本、编译器、快照 IO、缓存取舍 | runtime 依赖齐全，dev 可独立构建，缺失编译器时按原约定降级 |
| 4. 模型体验 | Skill 可见性、事件归属、截断与过滤计数 | 精简白名单下仍能找到正确指导，模型可区分未运行、被过滤和未列全 |
| 5. 架构整理 | 分离 Gateway 职责，共用监视器收尾 | 保持现有工具名、配置开关、公开回执及调用条件 |

## 5. 验证记录与实机缺口

| 已运行的离线测试 | 结果 |
| --- | ---: |
| Python：dynamic_js、workspace、export、script、preflight 相关测试 | 379 通过 |
| Addon：eval 系列，7 个文件 | 171 通过 |
| Addon：script-replay | 1 通过 |
| **合计** | **551 通过** |

复跑命令（从仓库根目录执行，使用 Bash 或 Zsh）：

```bash
.venv/bin/python -m pytest -q tests/test_{dynamic_js,workspace,export,script,preflight}*.py
(cd MCBE-AI-Agent-addon && pnpm exec vitest run tests/bridge/eval tests/bridge/script-replay.test.ts)
```

以上计数来自审查基线的既有测试。额外复现使用真实 esbuild 0.27.7、临时目录、FakeBridge 和模拟引擎，未计入 551 项，也尚未加入仓库测试。

**未实机验证**：双人事件过滤与权限隔离、同 ID 并发替换后故障归属、满额停用与世界重载、异常清理后再次执行，以及导出双包在客户端内的实际加载和玩法效果。涉及游戏行为的修复发布前，仍需在隔离测试世界按仓库[实机验收要求](../../docs/testing.md#实机验收)核对。
