审查结论：**最近这批 Trellis 任务存在明显的提前验收、过度防御设计和跨模块集成缺陷，暂不建议合入 `master`。**

尤其是脚本故障主动诊断和工作区持久化，两项核心功能都有我实际复现的错误。现有测试虽然全部通过，但没有覆盖完整的生产调用链。

本次审查范围为 `732cd65...79b625a`，涉及 27 个提交、93 个文件，新增 6594 行、删除 445 行。

## 一、Trellis 任务执行情况

| 任务 | 记录状态 | 实际审查结果 |
|---|---|---|
| `12-16-persistent-world-identity` | completed | 🟡 补充了诊断和写入校验，但原始 UUID 变化问题尚未定位 |
| `12-16-dynamic-js-before-events` | completed | 🟢 离线实现相对完整，未实机验证 |
| `12-16-script-fault-followup` | completed | 🔴 主动诊断链路存在阻断性错误 |
| `12-16-workspace-persistence` | completed | 🔴 已停用的工程重载后仍会执行顶层代码 |
| `12-16-script-reliability` | completed | 🔴 两个子任务未达到验收条件，父任务提前完成 |

5 个任务的 `task.json` 全部标记为 `completed`，但 PRD 合计还有 **7 个未勾选验收项**。

更严重的是，部分已经勾选的离线验收项也不成立。

## 二、Spec：功能正确性问题

### 🔴 P1：已停用的工程，世界重载后仍然执行代码

这是我认为最应该优先修复的问题。

[deployments.ts:936-1025](MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts#L936)

当前恢复顺序是：

1. 读取持久化工程。
2. 调用 `startWorkspaceCandidate()`，执行工程顶层代码。
3. 检查工程是否启用、版本是否匹配。
4. 如果已经停用，则释放候选实例。

**检查发生得太晚了。** 释放监听器和定时器无法撤销已经执行的世界修改。

我额外构造了一个离线测试，让工程在初始化时写入世界属性，然后停用、清空运行时、模拟重载。

| 检查项 | 实际结果 |
|---|---|
| 部署显示 disabled | 正确 |
| 活跃定时器数量 | 0 |
| 顶层代码是否重新执行 | **是，错误** |

现有测试只检查了定时器数量和部署状态，因此没有发现这个问题。

建议在执行候选代码之前就确认记录仍然启用，执行后的并发状态复核继续保留。

### 🔴 P1：主动诊断回调接线错误

涉及：

- [server.py:150](services/gateway/server.py#L150)
- [dynamic_code.py:321-335](services/gateway/dynamic_code.py#L321)
- [script_feedback.py:364-366](services/agent/script_feedback.py#L364)

服务器注册的回调需要两个参数：

```python
def _notify_script_faults(self, connection_id, player_name):
```

但账本实际调用的是：

```python
self._fault_listener()
```

我使用真实 `HostGatewayServer` 和 Gateway 业务入口离线复现，得到：

```text
TypeError: HostGatewayServer._notify_script_faults()
missing 2 required positional arguments:
'connection_id' and 'player_name'
```

故障已经进入账本，但唤醒次数为 0。回执之前到达的故障，在确认后同样没有唤醒诊断。

现有 [test_script_feedback.py:233](tests/test_script_feedback.py#L233) 直接手动调用了 `app.notify_script_fault()`，恰好绕过了出错的部分。

### 🔴 P1：最后一次模型请求期间到达的故障仍然会丢失

[application.py:1611-1644](services/agent/application.py#L1611)

存在两个问题：

```python
if self._fault_deferred.discard(player_key):
```

Python 的 `set.discard()` 返回 `None`，这个条件永远不成立。

另外，发现玩家轮次仍在运行时：

```python
if self._pending.get(player_key, 0) > 0:
    return
```

直接返回，没有登记轮次结束后的复查。

我模拟了模型正在生成最终回答时发生脚本异常：

- 原聊天正常完成；
- 模型调用次数为 1；
- 未触发补充诊断；
- 故障仍留在待处理列表。

这正是该 Trellis 任务最初要解决的场景。

### 🔴 P1：模型诊断完成，不代表玩家收到了消息

[application.py:1753-1800](services/agent/application.py#L1753)  
[delivery.py:200-206](services/gateway/delivery.py#L200)

诊断路径向 `TextDelivery` 发送了文本增量，却没有发送 `RunCompleted` 来刷新剩余文本。

使用真实 `TextDelivery` 离线复现：

```text
模型输出：球已停
账本 delivered：True
tellraw 发送次数：0
剩余缓冲区：球已停
```

短文本、没有句末标点的回答以及最后一段未刷新的文本，都可能丢失。

### 🔴 P1：故障归属和重连恢复不完整

[dynamic_code.py:731-737](services/gateway/dynamic_code.py#L731) 在列举部署和订阅时，只按世界和玩家提取故障，没有过滤当前对话。

[application.py:1358](services/agent/application.py#L1358) 在恢复对话时直接安排故障检查，却没有先解析新连接的世界身份。

两项均已离线复现：

- 同一玩家切换到新对话后，查询订阅仍然能看到旧对话的故障正文。
- 断线重连后直接 `resume` 成功，但世界身份解析次数和补查次数均为 0。

### 🔴 P1：工具回执错误描述外部副作用

[run_workspace.py:275-293](services/agent/tools/run_workspace.py#L275)

临时执行超时时，Gateway 正确返回：

```text
status = unknown
side_effects = possible
```

工具层却将消息重新覆盖为：

> 本轮临时执行未确认成功；它不是世界持久部署，也不会写入世界。

**不持久化和不会修改世界完全是两回事。** 这种提示可能诱导模型重复执行已经部分生效的操作。

另外，持久工程顶层执行失败时，`ENTRY_FAILED` 也可能被错误记录为 `not_started / none / not_sent`。

### 🟠 P2：关闭主动诊断，同时关闭了自然注入

[application.py:1560-1566](services/agent/application.py#L1560)

关闭 `fault_feedback.enabled` 后，故障预算被直接设置为 0，而自然请求也使用同一预算。

实际复现结果是模型没有收到故障，故障继续留在账本。

这与配置文档和 PRD 要求的“仅关闭主动诊断，保留自然注入”相反。

---

## 三、Standards：代码质量与过度防御设计

**确实引入了过度防御，而且部分防御已经造成实际回归。**

### 1. 不必要地收紧旧接口的输入条件

[run_workspace.py:86-108](services/agent/tools/run_workspace.py#L86)

新增了：

```python
_DEPLOYMENT_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
```

这个规则本来用于世界持久部署，却被无差别应用到了原有跨轮调度。

实测：

| 输入 | 原执行路径 | 新工作区路径 |
|---|---|---|
| `ball` | 正常 | 正常 |
| `球场.v1` | 正常 | `INVALID_DEPLOYMENT_ID` |

旧 Gateway 和 Addon 对跨轮调度只要求非空且不超过 128 个字符。

**建议：** 新能力的限制只作用于 `persistent`，不要改变已有 `schedule` 的契约。

### 2. 为不存在的兼容需求增加双层 fallback

[run_workspace.py:239-257](services/agent/tools/run_workspace.py#L239) 和 [contracts.py:455-472](services/agent/contracts.py#L455) 都存在类似逻辑：

```python
put = getattr(gateway, "put_workspace_deployment", None)
if callable(put):
    ...
else:
    await gateway.put_deployment(kind="workspace", ...)
```

但实际 Gateway 的 `put_workspace_deployment()` 本身又只是调用 `put_deployment(kind="workspace")`。

相当于为同一能力维护了两套入口、两层能力探测，最终调用同一个实现。

**建议直接保留一条明确的类型化调用链。** 测试替身应当满足正式接口，而不是生产代码为了适应替身进行运行时探测。

### 3. 故障通知机制重复建设

目前同时存在：

- `ScriptRegistry._fault_listener`
- `V2DynamicCodeGateway._fault_listener`
- `revision`
- `_suppress_faults`
- `_notify_faults`
- `_fault_deferred`
- `_fault_tasks`
- `_fault_cooldown`

其中两个监听器甚至没有正确连接起来。

本意是避免重复通知、递归补查和请求风暴，最终却让正常通知无法送达。

我建议简化为：

```text
账本确认新增故障
    ↓
唯一的带类型通知入口
    ↓
玩家当前忙碌？
    ├─ 是：登记轮末复查
    └─ 否：安排一次诊断
```

去重和额度归账本管理，调度归 `AgentApplication` 管理，Gateway 不再维护第二套通知状态。

### 4. 持久化执行 ID 没有贯穿调用链

[progress/guard.py:162-163](services/agent/progress/guard.py#L162) 已经分配了执行 ID，但持久化调用没有传递它，[dynamic_code.py:668](services/gateway/dynamic_code.py#L668) 又生成了新的 ID。

我实际捕获了发送参数，持久化路径的进度执行 ID 与实际下发 ID 不一致。

这违反了仓库已有的[执行关联规范](../../../../spec/backend/session-and-identity.md#L107)，也会使未知回执的后续核对更加困难。

### 5. 核心模块职责开始膨胀

本批次几个值得关注的文件：

| 文件 | 本批次变更规模 | 判断 |
|---|---:|---|
| `deployments.ts` | 1055 行变更 | 存储、事务、启动、恢复、管理职责集中 |
| `application.py` | 398 行变更 | 玩家调度之外又增加了一套诊断运行流程 |
| `workspaceDeployments.ts` | 新增 309 行 | 存在独立的执行与超时管理逻辑 |
| `script_feedback.py` | 276 行变更 | 归属、认领、通知、渲染预算混合 |

这里真正的问题不是行数，而是相同状态存在多个管理入口，修改一个行为需要同时理解多个模块。

不建议现在进行大规模拆文件重构。应该先消除重复状态和重复调用路径，再决定哪些职责需要独立。

## 四、哪些防御应该保留？

也有一些保护设计是合理的，不应该为了精简而删除。

| 设计 | 判断 |
|---|---|
| 世界 UUID 写入后回读确认 | ✅ 必要，已有真实故障背景 |
| 世界身份未知时拒绝挂载工作区 | ✅ 必要，避免数据串世界 |
| 持久化写入失败回滚 | ✅ 必要，保护旧部署 |
| 存储状态未知时停止盲目重试 | ✅ 必要，避免覆盖真实数据 |
| beforeEvents 立即失效、延后解绑 | ✅ 必要，有明确引擎限制和复现依据 |
| 故障诊断禁用写工具 | ✅ 必要，防止自主执行扩大副作用 |
| 旧调度强制使用持久部署 ID 白名单 | ❌ 过度防御 |
| 双层 `getattr` 兼容回退 | ❌ 推测性设计 |
| 多套故障监听与通知状态 | ❌ 重复设计 |

## 五、验证结果

本次进行了只读审查，并使用临时隔离的测试场景补充复现。

| 验证项 | 结果 |
|---|---|
| 涉及本批任务的 18 个 Python 测试模块 | 464 passed |
| Addon 完整测试 | 278 passed |
| `git diff --check` | 通过 |
| 真实 Gateway 通知接线复现 | 失败 |
| 最终回答期间异常补发 | 失败 |
| 私聊短文本交付 | 失败 |
| 停用工程重载后的顶层执行检查 | 失败 |
| 重连与跨对话故障隔离 | 失败 |
| MCBE 实机 | 未实机验证 |

值得注意的是，**742 个现有测试全部通过，依然存在这些核心功能错误。** 当前最需要改善的是测试覆盖的边界，而不是继续增加大量局部单元测试。

## 六、我的建议

按以下顺序处理：

1. **优先修复世界持久化安全性**：禁止停用工程执行顶层代码，修正错误副作用回执。
2. **简化并修复主动诊断链路**：统一通知入口，补齐轮末复查、私聊终态、重连身份和会话隔离。
3. **清理过度防御**：恢复旧调度契约、删除重复 fallback、统一执行 ID。
4. **重新核对 Trellis 验收状态**：将错误勾选的验收项重新打开，区分离线完成和实机完成。

**总体评价：功能方向合理，但这一批实现明显存在为了保障可靠性而不断叠加状态和保护分支的倾向，反而降低了可靠性。下一轮应该以修复和减法为主，暂缓新增脚本运行能力。**

本次仅完成审查和复现，未修改仓库代码或任务记录。
