---
name: dynamic-js
description: 一次性脚本、诊断和已有内联部署维护。可修改的玩法优先写工作区。
when_to_use: 需要临时订阅、退订或维护内联事件时，read_skill("dynamic-js") 在本轮解锁已配置的工具。
---

# dynamic-js

把玩家的一句话需求变成可在当前世界执行的 `@minecraft/server` 脚本。动态 JS 与附加包同权限，
没有沙箱，只在获得授权时使用。

## 按用途选工具

- “造一栋小屋”“放一次特效”用 `execute_js`，不传 `deployment_id`，直接 `return` 可核对的结果。查世界优先用现有只读工具。
- “每次用道具都放特效”“做个画板”按 `script-workspace` 写 TypeScript。允许持久部署时，新玩法默认用 `run_workspace` 显式传 `lifecycle="persistent"` 和稳定 ID，独立入口也适用。只有明确要临时试玩才新建 `lifecycle="schedule"`。文件冲突、权限拒绝或预检失败不改用内联脚本绕过。
- 只查状态用 `list_js_runtime()`，默认 `target="all"`，按 `data.world` 和 `data.schedule` 分别判断查询结果。只启用一个列表时用原名 `list_js_deployments`（世界）或 `list_js_subscriptions`（本人），不重新执行脚本。
- 临时订阅和退订默认隐藏，挂载工作区时也隐藏 `put_js_deployment`。`read_skill("dynamic-js")` 只在本轮展开已配置的工具。仅在本轮能触发并核对时用 `subscribe_js`，可用 `unsubscribe_js` 提前解绑，本轮结束自动清理。

每次下发前 Host 会用锁定的 TypeScript Compiler API 与匹配版本的 SAPI 声明做真实类型检查；`typecheck_status=failed` 时按诊断修源码，不会下发。`unavailable` / `timeout` 表示检查器不可用，不是通过：按 `typecheck_recovery` 准备检查器后重试。类型检查只证明源码符合声明，不证明事件触发或玩法有效。脚本超时或回执未知时，先查对应 ID 的状态和可区分的只读结果；不原样重放有副作用的脚本，也不另起 ID。

保存方块和类型的配对时用 `tiles.push({ block, type })`，再按对象解构。混合数组可能把方块推断为 `string | Block`。

## 工具结果与资料

1. 测执行器时，用一次只读 `execute_js` 返回玩家能辨认的值；取消订阅后确认目标 key 已解除。
2. 只查会改变实现的 API 疑点。优先复用本轮已核对且版本匹配的签名；不确定的成员才用 sapi-docs
   MCP 定向查符号/成员，需要时核对文档版本。信息足够就停，不猜高影响 API。
3. 订阅回调从 `__ev` 取触发者，没有 `player`、`dimension` 快捷变量或 `ctx.cmd`。临时监听只把能识别为
   当前玩家的事件交给回调。持久部署不会自动过滤玩家；个人玩法必须核对提问者身份，无法确认时不要写世界。
   只做一条满足请求的触发路径，不暗加备用入口。
4. 工具回执不等于业务效果；`ready` / `scheduled` 不等于已触发。玩家要求确认持续玩法时，再查触发记录、
   可区分的实际效果和部署版本；没有证据就说尚未验证。权限或策略拒绝后停止。
5. 只向玩家报告有证据的结果；源码、调用标识、版本和信号名留在审计。

## execute_js 注入与硬约束

可用全局与对象：

- `@minecraft/server` 的全部导出（`world`、`system`、`ItemStack`、`GameMode` 等）；
- `@minecraft/server-ui` 的全部导出（`ActionFormData`、`ModalFormData`、DDUI 的
  `CustomForm` / `ObservableString` / `ObservableNumber` / `ObservableBoolean` 等）；
  同名导出以 `@minecraft/server` 为准；
- `player`：当前提问玩家，可能为 `undefined`，使用前判空；
- `dimension`：玩家所在维度，缺省 `overworld`；
- `ctx.request_id`、`ctx.log(...)`、`ctx.repeat(n, fn)`、`ctx.after(ticks, fn)`、
  `ctx.grant(name)`，以及（允许命令时）`ctx.cmd(command)`。

硬约束：

- 禁止 `import` / `export`、`eval` / `Function`、`globalThis`、`process`、`require`、
  裸 `runCommand`、`while`、`do`。
- 计数循环用 `for(let i=0;i<8;i++){...}`：十进制安全整数边界，`<`/`<=` 配 `++` 或 `+=1`，
  `>`/`>=` 配 `--` 或 `-=1`。循环体必须加花括号，不改写任何层计数器。
  各层循环体累计最多 256 次（16 × 13 计 16 + 208），更多用 `ctx.batch`。
  内联 JS 顶层直接注册的 `ctx.every("key", 2, () => { ... })` 和 `ctx.after(2, () => { ... })`
  按单次回调另计 256 次。用正整数刻数字面量；不要在 `for...of`、普通回调或嵌套调度里写计数循环。
- 简单执行完成返回 `status=completed`；完整对象、数组见 `value`。登记后仍需核对运行状态。
- 同步有限重复用 `ctx.repeat(n, fn)`（`n` 最多 256），延时用 `ctx.after(ticks, fn)`；
  `for (const x of ...)` 允许。
- 结果 `value_preview` 最多 2048 B、整条结果最多 4096 B；日志最多 20 条 × 200 字符；
  栈最多 8 帧。返回大对象前先裁剪。
- 入口默认限时 3 秒，网关最多等 15 秒接收桥接回执。同步代码阻塞时无法保证强制停止。
- 明确影响范围；不要清空背包、循环填区块或做无界操作。

## 调度与部署的生命周期

### 维护已有内联脚本

内联脚本不会写入工作区或随整包导出。列表不含源码。更新时核对源码，沿用原类型、作用域和 `deployment_id`。迁入工作区或切换作用域时先查旧实例，按授权停旧并核对已停止，再发布，避免重复触发。

- 已有本人调度用 `execute_js` 传原 ID。只有同一玩家同 ID 成功登记受管资源才替换旧版。`#stop` 和 Host 断线不会自动停止个人调度，世界重载后不恢复。
- 已有 `kind="event"` 用 `put_js_deployment` 按原 ID 更新，正式玩法传 `purpose="gameplay"`。工作区未挂载且明确要求重载恢复时，可按授权新建内联事件。世界 ID 用 1–128 个 ASCII 字母、数字、下划线或连字符，不能覆盖 `kind="workspace"` 的持久工程。
- 停用和删除按原作用域指定 `target`。本人调度用 `schedule`，世界事件或持久工程用 `world`。停用世界部署保留记录，删除会移除记录。归属不清时先核实，不切换目标重试。

周期用 `ctx.every(key, ticks, step)`；一次延迟用 `ctx.after(ticks, step)`；施工用
`ctx.batch("court", blocks, (block, index) => place(block))`。单项工作要短，每刻可能处理多项。
注册后就返回，不等待任务跑完。本人调度用 `list_js_runtime(target="schedule")` 核对。

- 只登记监听器时，查 `instances` 中本次实例的 `waiting_event` 和 `listeners`，再触发目标事件验证。此时 `schedules` 可以为空。
- 有调度任务时，查 `schedules`。`scheduled` 只代表排程，检查 `last_success_tick`、`completed`、`total`、`error` 和实际效果。注册成功、事件命中、过滤通过、首拍成功是不同阶段；只有可区分的游戏状态变化才证明玩法生效。

### 测试与诊断

玩家说“没用”时，先看上次用了什么工具。`subscribe_js` 的 `active=true` 只在当时有效，
下轮列表为空符合预期，不能推断玩家退过世界。
本人列表的 `size` 和 `schedule_size` 分别是本人订阅和调度总数。
`truncated=true` 时即使返回空行也不能认定目标不存在。`filtered` 是未派给本人回调的次数。
重复解绑收到 `remote_receipt=true` 和 `NOT_FOUND`，表示附加包未找到本人的订阅，不是本地拒绝。

已有持久绑定就用 `list_js_runtime(target="world")` 查原 ID。比较同一版本、同一次加载内玩家操作前后的记录：

- `hits` 没增加：没观察到该事件，先核对触发动作和事件语义。缺少计数表示未知，不能当成零。
- `failures` 增加：看 `last_error`，修正原部署。其他事件能触发，不能证明这个事件也会触发。
- `successes` 增加：回调可能因玩家或物品不匹配而提前返回。再核对目标玩家和可区分的世界变化。
- `kind="workspace"` 的行来自工作区持久工程。要核对本地编译版本，用 `workspace_status(entry=...)` 对照相同入口的 `compile_hash`。运行情况看 `runtime_status`、`runtime.instance_id`、`listeners`、`active_tasks` 和 `last_success_tick`，与事件部署的 `hits`/`failures` 分开解读。恢复出的新实例沿用原版本与执行关联，旧版本实例的故障不应用于当前版本。

诊断用途 `purpose="diagnostic"` 禁止持久化，不要改标为正式功能重试。诊断优先只读；确需定时验证时用受管调度，不传 `deployment_id`，
设置有限次数和自停条件。需要玩家操作时，只保留正式绑定，给出一个动作和预期效果。

Host 收到 `script.runtime_error` 后，下一次相关模型请求会带当前实例的错误反馈。按原 key 或部署 ID 比对，过期实例的错误不应用于修复当前版本。`stage="cleanup"` 表示原实例解绑失败，`attempts` 是尝试次数，不代表新版回调出错。
查询工具不可用或列表截断且未找到目标时，说明无法核实，不能据此认定已停止或盲目重放。
活动实例的故障也可能在最后一次请求之后才到达：此时宿主会为发布者补一次**只读诊断**（不带工具、不写历史、每个发布请求最多一次，且仅限原对话与原发布者）。诊断里只说明位置、已停止的任务与建议，真实修复仍要等玩家授权后再动工具；不要声称已经改好了脚本，也不要要求玩家复述故障。

## 多玩家

同一世界可能有多个玩家。编写会写世界的脚本时：

- 限定影响范围（全服 / 指定玩家 / 当前位置）；
- 不要假设 `world.getAllPlayers()[0]` 就是提问者，优先使用注入的 `player`。

## 订阅 hard rules

- `signal` 接受 `world.beforeEvents.*`、`world.afterEvents.*` 与 `system.afterEvents.*`；
  `system.beforeEvents.*` 不支持（返回 `BEFORE_EVENTS_UNSUPPORTED`），不存在的事件名返回
  `UNKNOWN_SIGNAL`。`beforeEvents` 能真正拦截事件；`afterEvents` 只能观察已发生的结果。
- `beforeEvents` 回调在**受限执行阶段**运行：
  - 取消必须在回调返回前（首次 `await` 之前）同步设置 `__ev.cancel = true`；异步让出后再设置无效。
  - 直接调用改世界 API（如 `setBlock`、`spawnEntity`、`setDynamicProperty`、`sendMessage`）会抛错。
    先复制出需要的数据，再放进 `system.run(() => { ... })`，在下一可写阶段执行；不要指望
    `beforeEvents` 里的同步写入成功。
  - 退回订阅（`unsubscribe` / 停用部署 / 替换部署）若发生在受限阶段，引擎解绑会延后到可写阶段；
    不要依赖立即解绑后引擎不再派发。
- `afterEvents` 回调在可写阶段运行，可以直接改世界；它无法取消已经发生的事件。
- `key` 幂等：同 key 再次订阅会替换旧订阅；默认上限 32 个，满额时拒绝新键（`SUBSCRIPTION_LIMIT`），不会淘汰旧订阅。
- 临时订阅和持久事件部署的回调可用 `__ev`、`ctx` 与 `@minecraft/server`，不注入 `@minecraft/server-ui`。
- 回调/受管任务异常会记录为脚本运行时错误并关联当前执行与实例；由工具反馈给 Agent，修复原部署后再验证。不要用 `catch` 吞错或在 `catch` 中启动裸 `system.runInterval` 回退。
- 临时订阅归当前玩家所有，本轮结束、`playerLeave` 或重载都会清理。持久部署随世界恢复监听，
  恢复监听不代表已经触发，也不代表上一局会继续运行。
- `scriptEventReceive` 必须检查 `__ev.id`，需要时再核对 `__ev.sourceEntity`；
  不要让无关桥接事件启动循环。物品使用和方块交互的过滤见示例 5。
- 一次性延后写入可用 `system.run`。Addon 会把 `system.run`、`system.runTimeout`、`system.runInterval`
  和 `system.runJob` 的句柄登记到所属实例，替换或停用时一并清理。但原生句柄没有业务 key，
  每次事件都调用 `system.runInterval` 会叠加循环。持续任务用 `ctx.every`，同 key 重启会替换旧循环，
  可用 `ctx.status(key)` 查询、`ctx.stop(key)` 停止；不要用递归定时器模拟循环。

## 示例

### 1. 测试执行器：返回提问玩家的位置与维度

```js
if (!player) {
  return { ok: false, reason: "NO_PLAYER" };
}
const pos = player.location;
return {
  name: player.name,
  dimension: player.dimension.id,
  x: Math.floor(pos.x),
  y: Math.floor(pos.y),
  z: Math.floor(pos.z),
};
```

### 2. 把玩家视线命中的方块换成石头

```js
if (!player) {
  return { ok: false, reason: "NO_PLAYER" };
}
const hit = player.getBlockFromViewDirection({ maxDistance: 6 });
if (!hit || !hit.block) {
  return { ok: false, reason: "NO_BLOCK_IN_VIEW" };
}
hit.block.setType("minecraft:stone");
return { ok: true, x: hit.block.x, y: hit.block.y, z: hit.block.z };
```

### 3. 有界循环：列出在线玩家

```js
const names = [];
for (const each of world.getAllPlayers()) {
  names.push(each.name);
}
ctx.log("online", names.length);
return names;
```

### 4. 已有欢迎事件：区分首次加入和重生

`world.afterEvents.playerSpawn` 回调：

```js
const joined = __ev.player;
if (!__ev.initialSpawn) {
  return;
}
joined.sendMessage("欢迎来到这个世界，" + joined.name + "！");
```

### 5. 本轮诊断：过滤提问玩家的物品使用事件

仅在本轮能触发并核对时用 `subscribe_js` 观察 `world.afterEvents.itemUse`，
读取 `__ev.source` 和 `__ev.itemStack`。钻石可能没有可用的使用动作，不能承诺对空气右键就能触发。
只有玩家要求与方块交互时才选 `world.afterEvents.playerInteractWithBlock`，取 `__ev.player` 和
交互前的 `__ev.beforeItemStack`。它要求成功交互，不能把右键任意方块当作等价替代。

先通过只读玩家快照确认提问者名称，并将下面的 `OWNER_NAME` 替换为该确切名称。该过滤只
证明哪个玩家触发了已提供的事件，不证明物品支持使用事件，也不检测按住时长。
延时后执行不能证明玩家一直按住物品。需要验证长按时，先核实目标物品是否支持使用开始、
停止事件；若无法检测，改成点击或更换触发物品前先征求玩家同意。

```js
const used = __ev.itemStack;
const source = __ev.source;
if (!source || source.name !== "OWNER_NAME") {
  return;
}
if (!used || used.typeId !== "minecraft:diamond") {
  return;
}
source.sendMessage("检测到你使用了钻石");
```

### 6. 给提问玩家弹一个按钮表单

`execute_js` 已注入 `@minecraft/server-ui`，不需要（也不能）写 `import`。`show()` 是 Promise，
要用 `await`；玩家关闭表单时 `canceled` 为真，不要当成失败。

```js
if (!player) {
  return { ok: false, reason: "NO_PLAYER" };
}
const form = new ActionFormData()
  .title("传送")
  .body("选择目的地")
  .button("出生点")
  .button("上个位置");
const response = await form.show(player);
if (response.canceled) {
  return { ok: false, reason: "CANCELLED_BY_PLAYER" };
}
return { ok: true, choice: response.selection };
```

DDUI 的 `CustomForm` 是另一种形态：构造函数取 `(player, title)`，`show()` 返回
`DataDrivenScreenClosedReason`，组件用 Observable 绑定实时值。需要富表单时先查 SAPI
确认当前版本的构造签名与 Observable 类，不要凭记忆写。

### 7. 已有球场事件：只响应目标事件，并用受管循环重开

`system.afterEvents.scriptEventReceive` 回调：把 `OWNER_NAME` 与 `court:start` 换成实际值。
局末只停循环，保留监听以便下一局。

```js
if (__ev.id !== "court:start") {
  return;
}
const source = __ev.sourceEntity;
if (!(source instanceof Player) || source.name !== "OWNER_NAME") {
  return;
}
// 同一 key 再次启动会替换旧循环，不会叠加第二套。
let ticks = 0;
ctx.every("court-loop", 2, () => {
  ticks += 1;
  const score = world.scoreboard.getObjective("court")?.getScore(source);
  if (typeof score === "number" && score >= 11) {
    ctx.stop("court-loop");
  } else if (ticks >= 6000) {
    ctx.stop("court-loop");
  }
});
return { started: true };
```

### 8. 已有保护事件：拦截玩家破坏指定方块

`world.beforeEvents.playerBreakBlock` 回调：取消必须同步设置；改世界放进
`system.run`，在可写阶段执行。`OWNER_NAME` 替换为实际玩家名。

```js
const breaker = __ev.player;
const block = __ev.block;
if (!breaker || breaker.name !== "OWNER_NAME") {
  return;
}
if (!block || block.typeId !== "minecraft:diamond_block") {
  return;
}
__ev.cancel = true;
const name = breaker.name;
const pos = { x: block.x, y: block.y, z: block.z };
system.run(() => {
  world.setDynamicProperty("last_blocked", JSON.stringify({ name, pos }));
});
```

`beforeEvents.itemUse` 同样可取消，但必须先核对 `__ev.source` 与 `__ev.itemStack`；
不要把它当成 `afterEvents.itemUse` 的同步替代，也不要在回调里等待 Host 决策。

### 9. 回执未知后的只读核对

回执超时或查询失败时，先用原 `deployment_id` / key 核对，不要再部署一次。下面只读，
仅在已知目标方块操作前的状态和预期变化时，用它核对现场效果。

```js
const stage = dimension.getBlock({ x: 0, y: 64, z: 0 })?.typeId ?? "missing";
return {
  ok: true,
  stage,
  tick: system.currentTick,
  online: world.getAllPlayers().length,
};
```

读取方块不能区分未部署和已部署但未触发。仍无新证据时如实报告 unknown。

## 回执超时与未知

`status` 为 `unknown`、`reason` 为 `TIMEOUT` / `REQUEST_CLOSED`，或查询接口失败时，写操作
可能已经送达：

- 用 `list_js_runtime` 查原 `deployment_id` / key，或
  重载后再读；不要换名新建同用途部署（`brick1` / `brick2` 之类会并行写入）。
- 需要新的诊断时，每次只能有一个，且必须能区分至少两种可能原因（例如“未送达、没有
  执行”与“已执行、只是回执丢失”）；没有新增证据就停止同类试错。
- 如实报告 unknown 与已知状态（哪些调用有回执、哪些没有），给出下一步；不要宣称任务
  已运行、已停止或未执行，除非证据能区分。
- 玩家主动要求改方案时按新方案继续，不要为了保持原方案而无信息增量地重试。

## 失败与回报

- 先看 `ok`、`status`、`reason` 和脚本返回值；只有结果能证明目标效果时才报告完成。
- 明确未执行的语法或参数错误可按诊断修正后继续。`GUARD_REJECTED` 若提示循环边界不明，且 `execution_phase=not_started`、`side_effects=none`，可在原授权范围内补齐花括号、明确计数范围后再提交。
- 权限不足或操作被禁止时停止该操作，说明限制，不得绕过。
- `WORLD_NOT_READY` 只在确认脚本尚未执行、且世界状态允许时再尝试；先检查当前返回契约，不要把所有失败都当成可重试。
- 执行开始后抛错、取消、超时或 `UNKNOWN` 都可能已有部分副作用。如实说明不确定性，结合最新指令和重复执行的风险选择下一步。
- `DISABLED` / `UNAVAILABLE`：说明缺少的开关或世界能力，不改用其它工具绕过权限边界。
- 告诉玩家已确认的影响与下一步即可。日志、栈、请求号和版本留在审计，除非玩家主动要求排障细节。
