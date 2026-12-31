# 动态 JS 与工作区完整 Code Review

审查基线：`dev` / `b5df508`（已合入 PR #51）

这次审查覆盖了 Python Host、Agent 工具、Gateway、Addon 执行器、TypeScript 预检、工作区文件系统、写锁、编译导出、持久化部署、故障反馈，以及提供给模型的 Skill。

**我的总体判断：功能已经相当完整，但可靠性设计开始超过实际需要。部分防御逻辑不仅增加了维护成本，还引入了新的故障。**

尤其是三个地方：

- 动态 JS 的生命周期管理过于分散，同一个执行状态需要多处协调。
- 工作区的运行和导出维护了两套不完全一致的源码处理逻辑。
- 模型使用工具的限制越来越多，但有些限制没有提供实际保护，反而降低了可用性。

不建议推倒重写。现有架构值得保留，下一阶段应该以**修复正确性、合并重复逻辑、减少无效限制**为主。

---

## 一、审查结果概览

| 模块 | 评价 | 主要问题 |
|---|---|---|
| 动态 JS 权限管理 | 🟢 良好 | 个别重复校验 |
| JS Guards | 🟡 可简化 | 同一份代码重复检查，限制较硬 |
| TypeScript 预检 | 🟢 良好 | 与导出模块的源码识别不一致 |
| 一次性脚本执行 | 🔴 需要修复 | 清理异常可能导致执行器持续 BUSY |
| 临时事件订阅 | 🟡 需要优化 | 玩家识别不完整、取消订阅多余查询 |
| 跨轮调度 | 🟡 需要优化 | 状态查询截断、生命周期清理 |
| 世界持久化部署 | 🔴 需要修复 | 存储写满后可能无法停用 |
| 工作区文件系统 | 🟢 基本合理 | 快照成本较高 |
| 工作区写锁 | 🟡 需要修复 | 租约校验不严格 |
| 工作区运行 | 🟢 基本合理 | 编译、进度记录耦合 |
| Addon 导出 | 🔴 需要修复 | 缓存失效、依赖遗漏、产物误删除 |
| 故障反馈 | 🟡 需要修复 | 迟到回执影响新部署 |
| Agent Skill | 🟡 可简化 | 工具可用性和说明不一致 |

### 验证结果

| 测试 | 结果 |
|---|---:|
| Python 动态 JS、工作区、导出、预检及脚本相关测试 | 379 通过 |
| Addon eval 测试 | 171 通过 |
| Addon 脚本回放测试 | 1 通过 |
| **合计** | **551 通过** |

另外使用真实 esbuild、临时工作区、模拟游戏引擎和 FakeBridge 做了针对性复现。以下多个问题在现有测试全部通过的情况下仍然存在。

**未实机验证 MCBE 客户端行为。本次仅审查，没有修改项目代码。**

---

# 二、优先修复的正确性问题

## P1-1：工作区可能导出旧代码，却告诉玩家导出成功

这是我认为工作区目前最值得优先解决的问题。

**相关代码：**

- [export/compiler.py:48–57](../../../services/agent/export/compiler.py#L48)
- [export/compiler.py:382–390](../../../services/agent/export/compiler.py#L382)
- [script_preflight.py:139–149](../../../services/agent/script_preflight.py#L139)
- [export/dev_project.py:61](../../../services/agent/export/dev_project.py#L61)

目前三个环节识别的源码集合不同：

| 文件类型 | 工作区预检 | 导出缓存输入 | dev 源码复制 |
|---|---|---|---|
| `.ts` | ✅ | ✅ | ✅ |
| `.tsx` | ✅ | ✅ | ✅ |
| `.mts` | ✅ | ✅ | ✅ |
| `.js` | ✅ | ❌ | ❌ |
| `.mjs` | ✅ | ❌ | ❌ |
| `.jsx` | ✅ | ❌ | ❌ |
| `.json` | 未纳入 | ❌ | ❌ |

而真正负责导出编译的 esbuild 可以读取更多输入。

### 实际复现

创建一个简单的工作区：

```ts
import data from "./data.json";

console.log(data.title);
```

使用真实 esbuild 连续导出两次。

| 操作 | 预期产物 | 实际产物 |
|---|---|---|
| 设置 `title = "first"` 并导出 | first | first |
| 修改为 `title = "second"` 再导出 | second | **first** |
| 导出 dev 工程 | 包含 data.json | **缺少 data.json** |

三次操作均报告导出成功。

原因是缓存只计算了 TypeScript 文件变化，没有识别 JSON 变化。JS 模块也存在同类问题。

### 建议

统一工作区编译、依赖识别、缓存失效和源码复制使用的输入定义。

我甚至建议先评估**删除持久化编译缓存**。

当前工作区以小型玩法脚本为主，实际执行产物默认最多 16 KiB。为了避免一次 esbuild 编译，引入了：

- 源码摘要；
- 产物摘要；
- 缓存元数据；
- 历史缓存目录遍历；
- 缓存命中判断；
- 失败时的缓存回收；
- dev/runtime 缓存共享。

如果实际测量表明编译耗时很短，直接重新编译会是更可靠、更容易维护的方案。保留缓存则必须覆盖真实编译输入。

---

## P1-2：持久化空间写满后，部署可能无法停用

**相关代码：**

- [deployments.ts:223–226](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts#L223)
- [deployments.ts:647–665](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts#L647)
- [deployments.ts:694–710](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts#L694)

当前世界持久化记录共用 24 KiB 存储预算。

停用部署需要把：

```json
{
  "enabled": true,
  "status": "ready"
}
```

修改为：

```json
{
  "enabled": false,
  "status": "disabled"
}
```

这会增加 **4 字节**。

离线模拟将两份工作区部署写到恰好 24,576 字节后，尝试停用其中一份：

```text
STORAGE_BUDGET_EXCEEDED
```

原部署仍然保持：

```text
enabled: true
active_tasks: 1
```

事件部署也存在相同问题。

### 建议

发布时按照所有部署都能够转为停用状态所需的空间计算预算。

保留当前写入验证和失败回滚机制。问题出在容量预算没有考虑后续状态转换，而不是存储验证太严格。

---

## P1-3：一次清理失败，可能让后续动态 JS 全部 BUSY

**相关代码：**

[execute.ts:359–365](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/execute.ts#L359)

当前执行器的清理逻辑大致为：

```ts
finally {
  execution.system?.clearRun(watchdog);
  // 清理其他资源
  running = false;
  activeExecutions.delete(requestId);
}
```

问题在于前面的资源清理也可能抛出异常。

离线模拟第一次 `clearRun()` 抛错后：

- 当前执行异常结束；
- `activeExecutions` 仍有一条记录；
- `running` 没有复位；
- 后续请求返回 `BUSY`。

工作区持久化执行器也存在相关问题：[workspaceDeployments.ts:159–184](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/workspaceDeployments.ts#L159)。

它捕获了清理异常，但遗留的超时回调仍可能在稍后取消已经成功启动的工程。

### 建议

统一两个执行器的超时监视器生命周期：

1. 先把监视器标记为结束。
2. 再尝试取消底层定时器。
3. 即使底层清理失败，迟到的回调也不再执行。
4. 全局执行状态必须在不可跳过的 `finally` 中释放。

这里不需要再增加一层重试系统，只需要让清理操作具备幂等性，并保证状态释放。

---

## P1-4：迟到的停用回执会影响刚发布的新版本

**相关代码：**

- [dynamic_code.py:900–912](../../../services/gateway/dynamic_code.py#L900)
- [script_feedback.py:282–289](../../../services/agent/script_feedback.py#L282)

即使最近的 PR #51 已经修复了部分并发补查问题，停用和删除操作仍然存在另一条竞态路径。

例如：

```text
管理员 A：停用 game_v1
              ↓
游戏端已经停用，但回执尚未到达

管理员 B：重新部署 game_v1
              ↓
新版部署成功，Host 开始跟踪新版

管理员 A：旧停用回执到达
              ↓
Host 按 deployment_id 停止跟踪新版
```

离线 FakeBridge 已复现：新版发布记录的 `superseded` 从 `False` 变为 `True`。

实际游戏可能仍在运行，但新版本后续产生的异常不再正常反馈。

### 建议

停用回执只能结束它实际对应的发布实例。

优先让 Addon 返回被停用的执行 ID 或版本；至少要限定为请求发出前已经存在的发布记录。

**不要继续依靠增加超时、延迟或补查次数解决这一类问题。** 根本原因是操作对象没有精确绑定到实例。

---

## P1-5：工作区写锁存在租约校验漏洞

**相关代码：**

- [workspace_lock.py:173–184](https://github.com/rice-awa/MCBE-AI-Agent/blob/b5df5088c493930605a5cd597d308db7cfbac3ac/services/agent/workspace_lock.py#L173)
- [workspace.py:195–201](../../../services/agent/workspace.py#L195)

当前判断：

```python
self._holder == player and (
    lease_token is None
    or lease_token == self._lease_token
)
```

当 `lease_token` 为 `None` 时，只要玩家名相同就会被认为持有锁。

实际验证：

| 场景 | 结果 |
|---|---|
| 请求 A 使用 Alex 获取写锁 | 成功 |
| 请求 B 使用 Alex 申请同一把锁 | 失败 |
| 请求 B 使用 `held_by("Alex", None)` | **True** |

也就是说，申请锁时正确拒绝了第二个请求，但实际写文件时使用的检查却可能放行它。

这在同世界、多连接、相同玩家身份等情况下会破坏租约隔离。

### 建议

分开两个概念：

```python
is_holder(player)
```

用于展示状态。

```python
owns_lease(player, lease_token, request_id)
```

用于写入授权，必须严格匹配。

目前的 `workspace_status` 可以继续判断玩家名，但文件写入不应该使用这个宽松语义。

---

## P1-6：导出成功后，刚生成的产物可能被自己删除

**相关代码：**

[export/service.py:390–400](../../../services/agent/export/service.py#L390)、[630–651](../../../services/agent/export/service.py#L630)

导出 ID 格式为：

```text
20261219-121212-ffff
20261219-121212-aaaa
```

前半部分精确到秒，后半部分是随机值。

但清理旧导出时，当前代码按整个目录名称倒序排列，所以同一秒内的先后顺序实际上由随机数决定。

### 实际复现

设置：

```json
{
  "keep_exports": 1
}
```

连续生成上述两个 ID。

结果：

```text
第一次导出目录：存在
第二次导出目录：不存在
第二次导出结果：exported
```

### 建议

清理时明确排除本次成功生成的目录，再按真实创建顺序清理历史产物。

这是一个很小的修复，不需要引入额外的导出数据库。

---

# 三、其他需要优化的问题

## 1. 导出依赖识别依赖正则，存在漏判和误判

[export/compiler.py:119–155](../../../services/agent/export/compiler.py#L119)

目前通过正则扫描整个工作区中的 import。

已经复现三种问题：

- 两个 import 写在同一行，第二个 `@minecraft/server-ui` 没有进入 manifest。
- 注释中的旧 import 可能被认作真实第三方依赖。
- 一个入口完全没有引用的其他玩家旧工程，也可能阻止当前工程导出。

例如：

```text
src/main.ts                 ← 当前工程
players/Zed/old.ts          ← 另一个玩家以前的工程
```

只因为 `old.ts` 引用了一个第三方包，即使 `main.ts` 完全不使用它，当前工程也会导出失败。

**建议：** runtime 根据实际入口依赖图生成依赖清单；dev 模式则明确区分“导出当前工程”和“复制整个工作区”的语义。

不要让一个无关文件阻止整个世界的其他管理员交付项目。

---

## 2. 已安装的 Minecraft 模块版本实际上没有被正确使用

[workspace.py:87–141](../../../services/agent/workspace.py#L87)、[export/service.py:458](../../../services/agent/export/service.py#L458)、[templates.py:193–226](../../../services/agent/export/templates.py#L193)

这里存在一个逻辑矛盾：

1. 创建快照时明确排除 `node_modules`。
2. 导出时又试图从快照里的 `node_modules` 读取已安装版本。

实际验证：

```text
package.json 声明：^2.6.0
实际安装版本：2.8.0
导出 manifest：2.6.0
```

与项目约定的“已安装版本优先”不一致。

建议在创建快照时单独采集所需的版本元数据，不要复制整个 `node_modules`。

---

## 3. 导出绕过了工作区编译器的统一可用性判断

[workspace_compiler.py:55–86](../../../services/agent/workspace_compiler.py#L55)、[export/service.py:424–425](../../../services/agent/export/service.py#L424)

工作区编译器已经负责检查：

- 编译器是否存在；
- 版本是否可以识别；
- 是否位于工作区之外；
- 自动准备是否成功。

导出模块却又使用：

```python
esbuild = find_esbuild(path or config.esbuild_path)
```

即使统一编译器已经判定不可用，导出也可能重新选择原始配置路径。

建议运行和导出共同消费 `WorkspaceCompiler` 的准备结果。保留 dev 模式在没有编译器时仍可导出源码的能力。

---

## 4. 个人事件订阅并不总能正确识别提问玩家

[subscriptions.ts:359–376](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/subscriptions.ts#L359)

目前主要识别：

```ts
event.player
event.source
event.playerName
event.sourceName
```

但部分事件使用不同字段。

模拟以下事件时：

- `scriptEventReceive.sourceEntity`
- `entityHitEntity.damagingEntity`

均可能出现：

```text
注册成功
hits = 1
successes = 0
failures = 0
```

即玩家实际触发了自己的事件，但处理器没有执行。

建议按事件类型提取可信的触发玩家，并增加 `filtered` 计数。无法确认归属时仍然禁止个人订阅派发。

不要为了兼容更多事件直接删除玩家过滤。

---

## 5. 查询列表截断后，Host 可能错误地告诉模型没有任务

[eval/index.ts:25–51](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/index.ts#L25)、[dynamic_code.py:1050–1067](../../../services/gateway/dynamic_code.py#L1050)

Addon 对状态查询设置了 60 KiB 预算，并提供：

```json
{
  "truncated": true
}
```

但是 Host 重新组织结果时没有保留这个标记。

离线模拟：

```json
{
  "size": 3,
  "truncated": true,
  "entries": []
}
```

经过 Host 后变成：

```json
{
  "size": 0,
  "entries": []
}
```

模型可能因此认为任务已停止，再次执行脚本，造成重复部署。

建议保留截断标记，明确区分：

- 确定没有任务；
- 当前只获取到了部分任务；
- 无法确定某个任务是否存在。

---

# 四、有哪些不必要的过度防御设计？

这是本次 review 中我最希望项目调整的部分。

## 1. 取消订阅前先查询完整注册表 —— 建议直接删除

**这是目前最典型的过度防御。**

[dynamic_code.py:950–1024](../../../services/gateway/dynamic_code.py#L950)

现有流程：

```text
管理员校验
    ↓
请求 eval_registry
    ↓
遍历所有订阅
    ↓
判断是否属于当前玩家
    ↓
请求 eval_unsubscribe
    ↓
Addon 再根据 owner + key 删除
```

实际上 Addon 已经使用组合键准确删除：

[subscriptions.ts:449–453](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/subscriptions.ts#L449)

```ts
removeEntry(registryKey(owner, key))
```

前面的注册表查询没有提供新的权限保障，却：

- 增加一次网络往返；
- 需要传输无关订阅；
- 引入查询和删除之间的状态变化；
- 可能因为注册表截断而误报 `NOT_FOUND`。

模拟 160 个合法长中文订阅 key 时，列表只返回了149个，最后一个订阅实际存在，却无法通过现有查询流程取消。

### 推荐流程

```text
管理员校验
    ↓
Host 从当前玩家构造 owner
    ↓
eval_unsubscribe(owner, key)
    ↓
根据 removed 返回结果
```

更简单，也更正确。

---

## 2. 预检失败后仍然向游戏发送清理请求 —— 建议删除

[dynamic_code.py:544](../../../services/gateway/dynamic_code.py#L544)、[669](../../../services/gateway/dynamic_code.py#L669)

当前在真正完成预检之前，就登记了临时执行的清理需求。

这意味着：

```text
模型生成错误代码
    ↓
本地 TypeScript 预检失败
    ↓
没有任何脚本被下发
    ↓
本轮结束
    ↓
仍然向游戏发送 eval_cleanup
```

离线已复现。连接异常时，这个不必要的清理请求还可能额外等待约两秒。

建议在真正准备发送执行请求之前再登记清理。

已经发出但结果未知的请求，仍然必须保留清理逻辑。

---

## 3. 同一个 Addon 内重复执行 Guards —— 建议合并

目前工作区持久部署涉及：

```text
Host 工作区编译产物检查
    ↓
Host Gateway 准入检查
    ↓
Addon 部署入口检查
    ↓
Addon 工作区候选实例检查
```

其中 Addon 内：

- [deployments.ts:439–449](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts#L439)
- [workspaceDeployments.ts:110–117](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/workspaceDeployments.ts#L110)

对同一份不可变代码重复执行字节限制和 `checkCode()`。

建议将 Addon 侧工作区代码检查统一放到候选实例启动入口，保证新发布和恢复都经过该入口。

**Host 和 Addon 双端检查值得保留。** 双端属于不同的执行边界，而同一端内对相同输入重复执行相同规则没有必要。

---

## 4. 工作区快照的处理成本偏高

[workspace.py:90–141](../../../services/agent/workspace.py#L90)

目前创建快照：

```text
遍历整个工作区并读取文件计算摘要
    ↓
复制整个工作区
    ↓
再遍历整个工作区计算摘要
    ↓
预检器读取所有候选源码
    ↓
复制实际可达文件到编译目录
    ↓
esbuild 编译
```

这套设计确实解决了编译期间源码发生变化的问题。

但它对整个工作区做了多次同步磁盘操作，而且直接发生在异步调用路径中。工作区存在多个玩家项目、历史文件或较大资源时，会影响其他玩家的请求。

### 建议

第一阶段先把快照构建等批量磁盘操作移出事件循环，保持现有一致性保证。

第二阶段再考虑：

- 统一源码采集和输入选择；
- 明确运行、导出各自需要的文件范围；
- 减少重复读取；
- 根据实际性能数据决定是否保留双重全目录摘要。

**不建议直接删除快照。** 快照本身很有价值，应该优化的是快照实现成本。

---

## 5. 工作区写锁的保护逻辑过于分散

目前租约涉及：

- `WorkspaceLock`
- `WorkspaceToolsetGuard`
- `maintain_lease`
- `AgentDeps`
- `workspace_lock`
- `workspace_unlock`
- `WorkspaceExporter`
- `AgentApplication` 的最终清理
- 断线与玩家取消清理

问题不在于有锁，而在于同一份租约状态由太多调用点负责解释。

例如：

[export/service.py:361–371](../../../services/agent/export/service.py#L361)

导出检查租约时，先调用 `held_by()`，再调用 `status()`，最后又手动比较持有人、token 和 request ID。

这些判断完全可以放回 `WorkspaceLock` 内部，一次完成。

建议统一成：

```python
lock.acquire(...)
lock.renew(...)
lock.owns_lease(...)
lock.release(...)
lock.status()
```

所有调用者使用相同的租约判断，不再重复解析锁状态。

另外，导出自动取得的租约没有进入普通 `AgentDeps` 续期路径。如果配置的租约比编译耗时短，导出可能在租约失效后继续进行，需要一并处理。

---

## 6. Agent Skill 的展示条件过度严格

[skills.py:74–98](../../../services/agent/skills.py#L74)

当前动态 JS Skill 要求同时拥有：

```python
{
    "execute_js",
    "subscribe_js",
    "unsubscribe_js",
    "list_js_subscriptions",
}
```

否则整个 Skill 都不提供给模型。

实际验证：

| 已启用的工具 | Skill 结果 |
|---|---|
| `read_skill` + `execute_js` | 不显示 dynamic-js |
| `read_skill` + `run_workspace` | 不显示 script-workspace |
| `read_skill` + `export_workspace` | 不显示 addon-export |
| 仅 `workspace_status` | 可能提示调用未启用的 read_skill |

这个限制没有实际的权限保护作用。

模型已经只能调用本轮注册的工具，没有必要因为禁用了某个无关工具，就隐藏整个使用指导。

### 建议

根据真实可用能力决定展示：

```text
具备任意动态 JS 相关入口 → dynamic-js
具备工作区文件或运行能力 → script-workspace
具备导出能力 → addon-export
```

同时要求 `read_skill` 已启用，并保留管理员和世界身份检查。

---

## 7. Skill 指示模型调用了不存在的工具

涉及：

- [skills/dynamic-js/SKILL.md:125](../../../skills/dynamic-js/SKILL.md#L125)
- [skills/script-workspace/SKILL.md:19](../../../skills/script-workspace/SKILL.md#L19)

这些位置告诉模型可以调用 `eval_registry` 补查。

但 `eval_registry` 是 Gateway 内部协议能力，并不是模型工具。

模型实际可以使用的是：

```text
list_js_subscriptions
list_js_deployments
```

此外，工作区 Skill 还提及 `ctx.cmd` 离线不可用，但当前 `@minecraft/agent` 的公开 TypeScript 声明只提供调度能力，直接使用 `ctx.cmd` 在预检阶段就会报错。

建议清理这些内部实现细节，让 Skill 只描述模型实际可用的接口。

---

# 五、哪些看起来复杂，但我认为不应该删除？

不能因为项目代码量增加，就把所有保护都归为过度设计。

| 设计 | 建议 | 理由 |
|---|---|---|
| 默认关闭、管理员限制 | 保留 | 脚本拥有实际世界修改能力 |
| Host 与 Addon 双端准入检查 | 保留 | 两端承担不同职责 |
| TypeScript 语义预检 | 保留 | 能在下发前发现大量模型生成错误 |
| 玩家身份显式传递 | 保留 | 多人世界的基本正确性 |
| 世界级写锁 | 保留 | 同一工作区允许多个管理员协作 |
| 租约 token | 保留 | 避免旧请求释放新请求的锁 |
| 编译快照 | 保留 | 保证检查和执行的是同一份代码 |
| 发布候选实例 | 保留 | 新版本失败时不应中断旧版本 |
| 存储写后读回验证 | 保留 | 防止持久化状态与实际运行状态不一致 |
| UNKNOWN 与失败分离 | 保留 | 避免重复执行已产生副作用的脚本 |
| 运行实例 ID | 保留 | 区分旧部署、新部署、恢复实例 |
| Source Map | 保留 | 对模型定位多文件工程错误非常有价值 |
| 运行时故障反馈 | 保留 | 长期运行的玩法必须具备异步报错能力 |
| 持久化编译缓存 | 考虑删除 | 维护成本高，收益需要实际测量 |
| 取消订阅前全量查询 | 删除 | 重复且会导致错误 |
| 同端重复 Guards | 合并 | 相同输入重复处理 |

---

# 六、从架构层面看，项目哪里开始变重了？

当前部分核心模块的体积：

| 文件 | 约行数 |
|---|---:|
| `services/gateway/dynamic_code.py` | 1,850 |
| `eval/deployments.ts` | 1,107 |
| `export/service.py` | 719 |
| `eval/subscriptions.ts` | 576 |
| `workspace.py` | 508 |
| `export/compiler.py` | 468 |
| `eval/execute.ts` | 416 |
| `eval/workspaceDeployments.ts` | 324 |

文件长本身不是问题，真正的问题是**一个业务状态被多个模块分别维护**。

## 1. Gateway 承担了过多职责

`dynamic_code.py` 目前同时处理：

- 管理员校验；
- 代码准入；
- 静态预检；
- 远端 RPC；
- 超时与取消；
- 执行登记；
- 部署管理；
- 状态查询；
- 故障补查；
- 会话归属；
- 审计。

我建议按已有职责自然拆分，而不是引入新的框架：

```text
services/gateway/dynamic_code/
├── gateway.py       # 对 Agent 暴露的统一入口
├── transport.py     # RPC、超时、取消、回执
├── publications.py  # 发布关联、状态查询、故障补查
└── audit.py         # 审计与准入拒绝记录
```

保持现有公开接口不变，逐步迁移。

尤其是超时、取消和回执，应该由同一处负责完整生命周期，避免后续修复一个竞态又引入另一个竞态。

## 2. 工作区运行与导出应该共享源码处理流程

当前两条链路：

```text
工作区运行
  └─ 快照 → TS 预检 → 可达文件 → IIFE → Addon

工作区导出
  └─ 快照 → 正则扫描 → 缓存 → ESM → Addon 包
```

我建议变成：

```text
                 工作区源码快照
                       │
                 统一输入与依赖识别
                       │
             ┌─────────┴─────────┐
             ▼                   ▼
          运行目标              导出目标
          IIFE                 ESM
          API Shim             Manifest
          Source Map           BP / RP
             │                   │
             ▼                   ▼
         当前世界运行          独立 Addon
```

共享的是源码事实，而不是强行要求两个目标使用相同的编译策略。

特别要保留当前关闭动态 JS 时仍然允许导出，以及 dev 模式缺少 esbuild 仍可交付源码的能力。

## 3. 执行实例应该成为生命周期管理的核心

当前项目已经具备：

- `deployment_id`
- `execution_id`
- `request_id`
- `turn_id`
- `instance_id`
- `version`
- `generation`

这些标识的大部分都有合理用途，不建议粗暴合并。

但需要明确各自的职责：

| 标识 | 应负责的事情 |
|---|---|
| `deployment_id` | 用户希望管理的长期功能 |
| `version` | 持久部署的内容版本 |
| `execution_id` | 某一次真实执行 |
| `instance_id` | 当前实际运行实例 |
| `turn_id` | 当前 Agent 轮次与临时资源归属 |
| `generation` | 生命周期失效与并发隔离 |

**查询可以按部署 ID，修改运行状态必须尽量精确到实例。**

这比在不同地方持续增加防御性判断更有效。

---

# 七、我建议的后续改进顺序

不建议一次性开一个大规模重构 PR。按下面五批推进比较合适。

### 第一批：修复可能造成错误执行和错误交付的问题

- [ ] 修复持久化写满后无法停用。
- [ ] 修复执行器清理失败导致 BUSY。
- [ ] 修复过期 watchdog 误杀新实例。
- [ ] 修复迟到停用回执影响新部署。
- [ ] 修复工作区写锁缺少 token 仍可写入。
- [ ] 修复导出旧代码和缺少依赖。
- [ ] 修复导出清理误删当前产物。

### 第二批：删除明确无收益的防御逻辑

- [ ] 删除取消订阅前的注册表全量查询。
- [ ] 删除纯本地预检失败后的远端清理。
- [ ] 合并 Addon 内重复的代码准入检查。
- [ ] 统一写锁租约判断。
- [ ] 简化 Skill 展示条件。

### 第三批：统一工作区编译与导出

- [ ] 统一源码输入范围。
- [ ] 使用真实依赖信息替代正则扫描。
- [ ] 修复模块版本选择。
- [ ] 统一编译器可用性判断。
- [ ] 测量并决定是否移除编译缓存。
- [ ] 将批量快照 IO 移出事件循环。

### 第四批：改善模型使用体验

- [ ] 修正 Skill 中不存在的工具与 API。
- [ ] 保留列表截断信息。
- [ ] 完善不同事件的玩家识别。
- [ ] 区分事件触发、过滤、执行成功与实际效果。
- [ ] 减少工具返回结果中的重复状态说明。

### 第五批：整理架构

- [ ] 拆分 Gateway 的传输、发布关联和审计职责。
- [ ] 统一执行器的 watchdog 与资源释放逻辑。
- [ ] 减少跨模块维护同一生命周期状态的情况。

---

## 最终评价

这个项目现在最需要的不是继续增加动态 JS 能力，而是让已有能力更加可靠、自然、易维护。

尤其考虑到它的实际使用场景是 Minecraft 基岩版客户端托管的个人或多人世界，而不是一个需要同时运行数万份不可信脚本的公共云平台，很多设计都应该围绕实际游戏体验取舍。

**我的建议是：保留严格的权限边界和执行一致性，放松不必要的使用限制，删除不能提供额外保障的重复检查。**

下一阶段优先做前两批。它们可以直接降低故障概率、减少不必要的网络调用，并且有望在不损失功能的情况下减少代码量。
