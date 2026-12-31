# 动态 JS 与工作区复审

对照 [原始 Review](dynamic-js-workspace-review-20261219-original.md)，我检查了从 `b5df508` 到当前 `dev` 分支 `33b147e` 的代码变化，包括已经合入的 PR #52 和 #53，并重新运行了相关测试和针对性复现。

**总体判断：之前提出的核心问题大部分已经解决，修复质量整体不错，但工作区编译与导出仍然没有真正统一，部分过度设计也仍然存在。**

尤其值得注意的是，这次复审又发现了三个可以实际复现的问题，其中一个会导致**工作区运行的代码和最终导出的代码不一样**。

## 一、整体完成情况

| 审查项目 | 当前状态 | 实现质量 |
|---|---|---|
| P1-1 导出旧代码、遗漏依赖 | 🟡 原反例已修复，仍有一致性问题 | 一般 |
| P1-2 存储写满无法停用 | ✅ 已修复 | 优秀 |
| P1-3 清理失败导致 BUSY | ✅ 已修复 | 优秀 |
| P1-4 迟到回执影响新部署 | ✅ 已修复 | 良好 |
| P1-5 写锁缺少 token 仍能写入 | ✅ 已修复 | 优秀 |
| P1-6 清理误删当前导出 | ✅ 已修复 | 良好 |
| 导出依赖正则扫描 | 🟡 主要路径已替换 | 良好 |
| Minecraft 模块版本选择 | ✅ 已修复 | 良好 |
| 编译器可用性判断 | ✅ 已统一主要入口 | 良好 |
| 个人事件玩家识别 | 🟡 已改善，仍有遗漏 | 良好 |
| 列表截断信息丢失 | ✅ 已修复 | 优秀 |
| 取消订阅前全量查询 | ✅ 已删除 | 优秀 |
| 本地预检失败后远端清理 | ✅ 已删除 | 优秀 |
| Addon 重复 Guards | ✅ 已合并 | 良好 |
| 快照 IO 阻塞事件循环 | ✅ 主要操作已移出 | 良好 |
| 写锁租约逻辑分散 | ✅ 已明显收敛 | 良好 |
| Skill 展示条件过严 | ✅ 已修复主要场景 | 良好 |
| Skill 引用不存在的工具 | ✅ 已修复 | 良好 |
| 编译缓存是否保留 | ✅ 已测量并保留 | 值得重新评估 |
| Gateway 职责拆分 | 🟡 部分完成 | 一般 |
| 运行与导出共享源码处理 | 🟡 部分完成 | 仍需改进 |
| 工具返回状态冗余 | 🟡 仍然存在 | 一般 |
| 双玩家、世界重载、独立包实机验收 | ⬜ 未完成 | 未实机验证 |

### 本次实际测试结果

| 测试范围 | 结果 |
|---|---:|
| Python 动态 JS、工作区、编译导出、脚本反馈、Skill 与提示词相关测试 | 488 通过 |
| Addon eval 与脚本回放测试 | 187 通过 |
| **合计** | **675 通过** |

另外使用真实 esbuild、临时工作区和独立开发工程进行了额外复现。

---

# 二、仍然存在的正确性问题

## 🔴 P1：工作区运行和导出可能使用完全不同的源码

这是本次复审发现的最重要的问题。

相关代码：

- [workspace.py:289–306](../../../services/agent/workspace.py#L289)
- [export/compiler.py:299–315](../../../services/agent/export/compiler.py#L299)
- [script_preflight.py:140–158](../../../services/agent/script_preflight.py#L140)

目前虽然共享了部分源码后缀定义，但两条链路仍然采用不同的模块解析方式。

```text
运行：快照 → TypeScript 预检 → 复制可达源码 → esbuild

导出：快照 → esbuild 自行解析完整目录 → 读取依赖图
```

### 实际复现

创建三个文件：

```ts
// src/main.ts
import { x } from "./helper.js";
console.log(x);
```

```ts
// src/helper.ts
export const x = "from-TS";
```

```js
// src/helper.js
export const x = "from-JS";
```

真实编译结果：

| 操作 | 实际使用的源码 | 最终输出值 |
|---|---|---|
| 工作区运行目标编译 | `helper.ts` | `from-TS` |
| runtime 导出 | `helper.js` | `from-JS` |

**两个编译过程都成功，且没有报错。**

这意味着玩家可能先让 AI 在世界里调试好一个小游戏，确认运行正常，再要求导出，结果拿到的却是另一份逻辑。

这比单纯的缓存失效更值得优先解决，因为即使完全关闭缓存，问题仍然存在。

### 我的建议

统一两条路径对公共脚本依赖的解析结果，保留不同目标各自的编译策略。

短期可以先在检测到同名 `.ts`、`.js` 等造成实际解析歧义时，明确报错并指出冲突文件。

长期应该共享入口依赖解析，而不是只共享文件后缀常量。

同时保留：

- 关闭动态 JS 时仍可导出。
- dev 缺少 esbuild 时仍可交付源码。
- 工作区运行继续使用自己的 API Shim 和 Source Map。
- 导出继续支持运行端暂不支持的额外输入类型。

---

## 🟠 P2：编译缓存内容损坏后，仍然可能导出错误代码

相关代码：[export/compiler.py:159–207](../../../services/agent/export/compiler.py#L159)

这次修复已经正确覆盖了 JS、JSON、入口变化、编译器身份和调度适配器变化。

但是读取已有缓存时，核心逻辑仍然是：

```python
js = target.read_bytes()

if not js:
    return None
```

随后直接使用缓存内容，并沿用已有的 `compile_hash`。

### 实际复现

1. 工作区源码输出 `current`。
2. 首次 runtime 导出成功。
3. 将已有缓存目录中的 `main.js` 内容替换为输出 `stale` 的脚本，源码不变。
4. 再次导出。

结果：

```text
导出状态：exported
导出内容：console.log("stale");
```

也就是说，**完整的源码缓存键并不能保证缓存产物本身仍然正确。**

这需要缓存文件被修改或损坏才能触发，和原报告中正常修改源码就拿到旧包的问题不同，因此我将它列为 P2。

### 建议

如果继续保留持久缓存，需要让损坏的缓存自动失效并重新编译。

不过结合后面的性能分析，我更倾向于重新考虑持久缓存是否值得存在。

---

## 🟠 P2：其他玩家的无关声明文件仍可能导致 dev 工程无法构建

相关代码：

- [dev_project.py:50–66](../../../services/agent/export/dev_project.py#L50)
- [dev_project.py:176](../../../services/agent/export/dev_project.py#L176)

目前 dev 导出会复制整个工作区的脚本和 JSON，再生成：

```python
tsconfig["include"] = [
    f"scripts/{entry_rel}",
    "scripts/**/*.d.ts",
]
```

普通无关的 `.ts` 文件已经不再默认参与入口构建，但所有 `.d.ts` 仍然会参与。

### 实际复现

```text
src/main.ts
players/Zed/old.d.ts
```

其中 `main.ts` 是完全正常的独立脚本，未引用 Zed 的任何文件。

`old.d.ts` 中存在一条错误声明：

```ts
declare const old: ;
```

实际结果：

| 操作 | 结果 |
|---|---|
| dev 导出 | 成功 |
| 移走原工作区 | 成功 |
| 在导出目录运行 `npm run build` | **失败** |

错误：

```text
scripts/players/Zed/old.d.ts(1,20):
error TS1110: Type expected.
```

这说明目前实现解决了原报告中的部分反例，但没有完全实现工程隔离。

### 建议

明确区分两个概念：

- 导出当前入口对应的工程。
- 备份整个世界工作区。

我建议默认采用第一种。保留入口实际依赖的声明文件和必要的公共类型，不要让其他玩家的历史工程影响当前交付。

---

## 🟡 P2：个人事件订阅的玩家识别仍不完整

相关代码：[subscriptions.ts:95–141](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/subscriptions.ts#L95)

当前已经支持：

- `scriptEventReceive.sourceEntity`
- `entityHitEntity.damagingEntity`
- `entityHurt.damageSource.damagingEntity`
- `beforeEvents.entityItemPickup.entity`
- 一批玩家、物品和投射物相关事件。

也增加了 `filtered` 计数，这个改进是正确的。

但是对照仓库实际安装的 `@minecraft/server` 类型声明，仍存在以下遗漏：

| 事件 | 玩家候选字段 | 当前处理 |
|---|---|---|
| `world.beforeEvents.entityItemPickup` | `entity` | ✅ |
| `world.afterEvents.entityItemPickup` | `entity` | ❌ |
| `world.afterEvents.entityItemDrop` | `entity` | ❌ |

后两个事件没有进入对应的 `switch` 分支，也无法匹配默认的 `item*`、`player*` 规则。

根据当前代码，个人订阅遇到这些事件时，即使触发实体确实是本人，也会被过滤。这是静态代码与本地声明核对结果，尚未实机验证。

**不建议为此设计一个复杂的事件适配框架。** 补齐明确具有玩家归属语义的事件即可；其他无法确认来源的事件继续保守过滤。

---

# 三、哪些地方修得很好？

## 1. 持久化容量预算：实现得很漂亮

[deployments.ts:212](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts#L212)

现在发布时，不只是判断当前记录能不能放进去，而是计算每条记录停用后的最大空间需求。

同时处理了旧记录时间戳长度变化的问题。

对于已经写满的旧存档，也没有粗暴删除部署或伪造停用成功，而是明确告诉模型：

> 未能保存停用状态，原先运行的任务仍在运行。

这套设计：

- 没有新增存储系统。
- 没有增加后台维护任务。
- 保留写后读回和回滚。
- 在真正能解决问题的写入入口进行判断。

**这是我认为本次修复质量最高的部分之一。**

## 2. Watchdog 和 BUSY 修复：方向正确

[release.ts:4](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/release.ts#L4) · [execute.ts:357](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/execute.ts#L357)

一次性执行和持久工作区候选实例现在共用 `watchEntry()`。

核心机制是先让 watchdog 失效，再尝试清理底层定时器。

执行器还使用不可跳过的 `finally` 释放全局执行状态：

```ts
finally {
  activeExecutions.delete(requestId);
  running = false;
  unregisterCancellation?.();
}
```

即便底层清理失败，也不会让后续所有执行一直 BUSY。

复用了现有资源释放机制，没有另外造一套执行器恢复系统，值得保留。

## 3. 迟到停用回执：从根因解决竞态

[dynamic_code.py:798–848](../../../services/gateway/dynamic_code.py#L798) · [script_feedback.py:282](../../../services/agent/script_feedback.py#L282)

现在 Addon 返回：

```text
stopped_execution_id
```

Host 再按照实际被停止的执行记录结束跟踪，而不是直接根据 `deployment_id` 清除所有同名发布。

这正是原报告希望实现的方向。

**使用更准确的身份关联，比继续增加补查、超时和重试机制好得多。**

## 4. 写锁：已经基本达到预期

[workspace_lock.py:42](https://github.com/rice-awa/MCBE-AI-Agent/blob/33b147eaea62ea9c9b48a2c95baa94c49dd4791b/services/agent/workspace_lock.py#L42) · [workspace.py:197](../../../services/agent/workspace.py#L197)

目前写入授权统一依赖：

```python
bool(token)
and self.holder == player
and self.lease_token == token
and self.request_id == request_id
```

另外导出也已经具备独立续租和最终发布前复核。

现在的设计中：

- 玩家名用于判断持有人。
- token 和 request ID 用于判断实际写入授权。
- 过期续租不会重新抢占锁。
- 自动取得的锁和借用已有的锁有不同的释放行为。

这些复杂度都有实际用途，无需进一步削弱。

## 5. 删除多余远端请求：符合预期

[dynamic_code.py:117–155](../../../services/gateway/dynamic_code.py#L117) · [dynamic_code.py:876](../../../services/gateway/dynamic_code.py#L876)

取消订阅已经从：

```text
查询整个注册表 → 查找目标 → 删除
```

变成：

```text
按 owner + key 直接删除
```

同时，临时资源的清理登记移动到了预检成功、准备下发之后。

这两项改动既减少网络开销，也减少了状态竞态，是很好的减法。

---

# 四、目前还有没有过度设计？

**有。最明显的是编译缓存，其次是 Gateway 的状态处理和工具结果表达。**

## 1. 持久化编译缓存：我仍然倾向于简化

之前的任务已经实际进行过性能测量，记录在 [工作区导出验收证据](../../tasks/archive/2026-12/12-19-workspace-export/evidence.md)。

修复后的测量数据如下，单位为毫秒：

| 场景 | 快照 | 冷编译 | 缓存命中 | 命中节省 |
|---|---:|---:|---:|---:|
| 单工程 | 49.77 | 37.12 | 9.01 | 28.11 |
| 20 个工程 | 406.08 | 158.45 | 122.89 | 35.56 |

这些是仓库已有的基准结果，不是本次重新测量的数据。

缓存确实有效，但每次命中只节省约 28–36 ms。

为了这几十毫秒，现在需要维护：

- 全工作区内容摘要。
- 编译器身份与适配器版本。
- 产物摘要。
- 缓存元数据。
- 历史缓存目录扫描。
- 缓存命中与失效判断。
- 失败缓存回收。
- runtime 与 dev 共享缓存。
- 缓存内容完整性问题。

而且每次查找都需要遍历历史 `build/*/meta.json`，非入口文件变化也会导致缓存失效。

还有一个具体的冗余：`CompileArtifact.inputs` 已经记录了依赖输入列表，但当前导出模块没有利用它来选择源码或决定缓存是否有效。

**我的判断：当前缓存的工程复杂度与实际收益不太匹配。**

考虑到仓库已经明确约定 runtime/dev 复用缓存，我不建议未经确认直接删除现有行为。但如果允许调整这一契约，我会优先选择取消跨进程持久编译缓存，保留快照和真实编译。

如果确实需要连续导出两种模式，可以考虑更轻量的最近一次编译结果复用，不需要维护完整的历史缓存体系。

## 2. Gateway 拆分：拆了文件，但还没有完全拆开职责

原报告中的 Gateway 大约 1,850 行。

目前：

| 文件 | 当前行数 |
|---|---:|
| [dynamic_code.py](../../../services/gateway/dynamic_code.py) | 1,095 |
| [dynamic_transport.py](../../../services/gateway/dynamic_transport.py) | 791 |
| 合计 | 1,886 |

行数本身不代表质量下降。把 RPC、超时、取消观察集中起来是合理的。

但目前采用的是：

```python
class V2DynamicCodeGateway(DynamicCodeTransport):
```

而 `DynamicCodeTransport` 内部仍然包含：

- RPC 调用。
- 回执解析。
- 超时与失败转换。
- 取消任务管理。
- 审计写入。
- 部分业务错误解释。

其中 `_call()` 单个方法仍然超过 300 行。

与此同时，Gateway 仍然负责发布关联、故障补查、会话归属、权限检查和临时生命周期管理。

**这次拆分有价值，但更接近把部分方法搬到父类，而不是形成非常清晰的模块边界。**

我建议下一次整理时优先解决两件事：

1. 让传输模块专注于请求、取消、超时和原始回执。
2. 让发布关联与故障反馈围绕已有的 `ScriptRegistry` 收敛。

不必机械地拆成原报告建议的四个文件，更不需要引入新的事件总线或生命周期框架。

## 3. Host 同端仍存在重复 Guards

Addon 的重复检查已经删除，但 Host 仍然有两处：

- [workspace.py:383](../../../services/agent/workspace.py#L383)：工作区产物执行 `check_code()`。
- [dynamic_code.py:1044](../../../services/gateway/dynamic_code.py#L1044)：Gateway 对同一份代码再次执行 `check_code()`。

有意思的是，Gateway 已经能通过 `WorkspaceCode` 判断某份代码是来自已完成预检的工作区产物，从而复用 TypeScript 预检结果。

但是 Guards 还没有使用相同的复用机制。

这是一个可以继续优化的小问题。前提是能够确认使用相同的规则和不可变产物，不能因此放松普通 `execute_js` 的检查。

## 4. 工具返回结果仍然过于冗长

[contracts.py:200–223](../../../services/agent/contracts.py#L200) · [run_workspace.py:215](../../../services/agent/tools/run_workspace.py#L215)

例如一次工作区预检成功，模型可能同时拿到：

```json
{
  "ok": true,
  "status": "checked",
  "typecheck_status": "passed",
  "compile_status": "succeeded",
  "preflight_status": "succeeded",
  "run_status": "not_started",
  "execution_phase": "not_started",
  "side_effects": "none",
  "effect_verified": false,
  "persistent": false,
  "restore_on_reload": false
}
```

其中有些字段具有不同的业务含义，但对于一次仅预检的操作，大量信息已经可以由 `status: checked` 推导出来。

另外，`DynamicCodeOutcome.as_tool_result()` 还会将部分 `data` 内部字段再次复制到顶层。

这增加了模型的上下文消耗和理解成本。

### 建议

保留内部完整的结构化状态，精简面向模型的结果。

例如预检成功可以主要表达为：

```json
{
  "status": "checked",
  "code_bytes": 2461,
  "message": "编译和预检通过，尚未执行。"
}
```

当出现错误、部分副作用、存储未知或需要核对部署时，再提供必要的详细字段。

尤其要保留 `UNKNOWN`、副作用和持久化状态之间的区别，这些不是冗余信息。

## 5. 快照：已经改善，但仍有优化空间

当前通过 [workspace_io.py](../../../services/agent/workspace_io.py) 把主要磁盘操作移到了线程中，并处理了取消期间提前删除临时目录的问题。

已有性能记录显示，多工程场景下，并发聊天等待从：

```text
556.84 ms → 76.50 ms
```

这项优化很有价值。

但快照本身仍然需要多次遍历和读取工作区，多工程的快照时间甚至从 342.29 ms 增长到了 406.08 ms。

所以目前解决的是**阻塞其他请求的问题**，还没有解决**快照本身过重的问题**。

我建议继续保留快照，不要为了减少代码量直接删除一致性保护。等入口依赖解析真正统一后，再考虑减少重复读取。

---

# 五、哪些复杂设计应该继续保留？

并不是所有复杂度都需要消除。

| 设计 | 我的意见 |
|---|---|
| 默认关闭、管理员权限 | 必须保留 |
| Host 与 Addon 双端检查 | 保留 |
| TypeScript 语义预检 | 保留 |
| 世界级工作区写锁 | 保留 |
| 租约 token 和请求身份 | 保留 |
| 编译快照 | 保留 |
| 候选实例发布与旧实例保护 | 保留 |
| 持久化写后读回与回滚 | 保留 |
| 停用容量预留 | 保留 |
| UNKNOWN 与失败分离 | 保留 |
| 执行 ID、实例 ID、版本 ID | 保留 |
| Source Map 和异步故障反馈 | 保留 |
| 持久化编译缓存 | 建议重新评估 |
| 同端重复 Guards | 可以合并 |
| 重复的工具状态字段 | 建议精简 |
| Gateway 抽象父类 | 有进一步简化空间 |

---

# 六、对照原报告的五批改进计划

| 批次 | 完成情况 | 评价 |
|---|---|---|
| 第一批：正确性修复 | 🟢 基本完成 | 六个原始 P1 反例均已有对应修复，但发现新的导出一致性问题 |
| 第二批：删除无收益防御 | 🟢 基本完成 | 明显减少了多余请求和无效限制 |
| 第三批：统一工作区编译与导出 | 🟡 部分完成 | 版本、编译器、缓存输入和 IO 已改善，核心依赖解析仍未统一 |
| 第四批：改善模型使用体验 | 🟡 大部分完成 | Skill 和截断修复较好，事件覆盖与结果冗余仍需改善 |
| 第五批：整理架构 | 🟡 部分完成 | Watchdog 收敛良好，Gateway 拆分还不彻底 |

还有一个需要单独说明的地方：原报告是不可变的历史审查材料，里面的 `[ ]` 不能直接代表当前完成情况。后续 Trellis 任务已经记录了大量实施和离线验证证据。

目前明确尚未完成的是 [双玩家与世界实机验收](../../tasks/archive/2026-12/12-19-script-world-acceptance/prd.md)。

---

# 七、我建议下一步怎么做

不建议再启动一次覆盖整个动态 JS 系统的大规模重构。

按照实际收益，我会分成以下三批。

### 第一批：解决交付一致性

- [ ] 统一运行与导出的模块解析，解决同名 TS/JS 选取不同的问题。
- [ ] 解决无关 `.d.ts` 文件导致独立开发工程构建失败的问题。
- [ ] 解决缓存内容损坏后仍被当作有效产物的问题。
- [ ] 补齐个人事件 `entityItemPickup`、`entityItemDrop` 的玩家识别。

### 第二批：降低不必要的复杂度

- [ ] 决定是否取消持久化编译缓存。
- [ ] 减少 Host 同端重复 Guards。
- [ ] 精简模型工具返回的重复状态和提示。
- [ ] 减少运行和导出之间重复的源码读取与解析。

### 第三批：完成真实验收和必要的架构整理

- [ ] 完成双玩家身份与订阅隔离实机测试。
- [ ] 验证持久部署重载、停用、删除后不会复活。
- [ ] 验证 runtime 双包实际导入，与工作区运行效果一致。
- [ ] 验证 dev 工程在独立环境构建。
- [ ] 根据实际维护困难继续收敛 Gateway 职责。

---

**最终评价：这两轮修复是有效的，而且大部分没有走向过度工程化。** 尤其是容量预留、迟到回执、写锁、Watchdog 和取消订阅，都是针对根因的合理修改。

现在最大的技术债已经从动态 JS 执行生命周期，转移到了**工作区运行、编译、缓存和独立导出之间的一致性**。

我认为下一阶段最值得投入的工作，是让玩家能够真正相信：

> 在工作区中调试并验证通过的玩法，就是最终导出后运行的玩法。

这个目标比增加更多脚本能力、可靠性机制或抽象层都更重要。

本次仅进行了审查、离线测试和临时复现，没有修改仓库代码。**未实机验证。**
