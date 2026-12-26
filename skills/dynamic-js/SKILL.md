---
name: dynamic-js
description: 管理员动态脚本的执行、临时订阅、跨轮调度与世界部署，按本轮工具权限操作或查询。
when_to_use: 管理员需要一段短小、当前世界即时执行的 JavaScript，或需要动态事件/周期行为，且相应动态 JS 工具本轮可用；普通世界查询优先用只读世界工具，多文件或需维护的 TypeScript 工程用工作区工具（若本轮提供）。
---

# dynamic-js

把玩家的一句话需求变成可在当前世界执行的 `@minecraft/server` 脚本。动态 JS 与附加包同权限，
没有沙箱，仅限管理员使用。

## 前置条件（缺一不可）

1. 当前玩家是管理员（`dev_mode` 或 `auth.admins`）。
2. 工具列表里有本次操作对应的入口。只有查询工具时只查状态，不执行或修改脚本。
3. 世界已加载且附加包支持 `script_eval`；否则工具返回 `UNAVAILABLE`，不要假装执行成功。

任一条件不满足就停下来说明原因，不要改用命令或其它工具绕过审批边界。

## 先选执行形态，再写代码

- **一次性、有限动作或只读核验**：用 `execute_js`，直接 `return` 可核对的结果。少量同步循环可用
  `for...of` 或 `ctx.repeat(n, fn)`；`ctx.repeat` 是同步有界重复，不是调度器。
- **玩家说“绑定”“每次使用”或要在回复后试**：直接用 `put_js_deployment`，正式功能指定 `purpose="gameplay"`。
  只有能在本轮内触发并核对的临时监听才用 `subscribe_js`，本轮结束自动清理。
- **时间驱动动作**：一次延迟用 `ctx.after`，周期用 `ctx.every`，分批施工用 `ctx.batch`。
  它们是受管任务；用稳定 key 替换/停止目标任务。不要用 `ctx.repeat` 模拟时间循环，也不要用
  裸计时器或递归调度。
- **多文件、需反复维护或编译的 TypeScript 工程**：用 `script-workspace` 的文件与运行工具；读取并
  修改现有项目，不要把工程反复压成一大段 `execute_js`。若本轮没有工作区运行工具，就说明当前能力
  不能在世界运行工程，不要用动态脚本重建一套工程。

每次下发前 Host 会用锁定的 TypeScript Compiler API 与匹配版本的 SAPI 声明做真实类型检查；`typecheck_status=failed` 时按诊断修源码，不会下发。`unavailable` / `timeout` 表示检查器不可用，不是通过：按 `typecheck_recovery` 准备检查器后重试。类型检查只证明源码符合声明，不证明事件触发或玩法有效。脚本超时或回执未知时，先查对应 ID 的状态和可区分的只读结果；不原样重放有副作用的脚本，也不另起 ID。

## 工具结果与资料

1. 测执行器时，用一次只读 `execute_js` 返回玩家能辨认的值；查已有订阅先列出，取消后确认目标 key 已解除。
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
  可嵌套两个边界明确的计数循环，不要把计数循环放进 `for...of` 或调用参数中的回调里。
  各层循环体累计最多 256 次（16 × 13 计 16 + 208），更多用 `ctx.batch`。
- 简单执行完成返回 `status=completed`；完整对象、数组见 `value`。登记后仍需核对运行状态。
- 同步有限重复用 `ctx.repeat(n, fn)`（`n` 最多 256），延时用 `ctx.after(ticks, fn)`；
  `for (const x of ...)` 允许。
- 结果 `value_preview` 最多 2048 B、整条结果最多 4096 B；日志最多 20 条 × 200 字符；
  栈最多 8 帧。返回大对象前先裁剪。
- 入口默认限时 3 秒，网关最多等 15 秒接收桥接回执。同步代码阻塞时无法保证强制停止。
- 明确影响范围；不要清空背包、循环填区块或做无界操作。

## 调度与部署的生命周期

### 正式玩法

需要回复后继续运行、跨轮保留的玩法，用 `put_js_deployment` 持久化事件部署；持续轮询用
`execute_js` 传固定 `deployment_id`（如 `pong-main`）。同玩家同 ID 成功注册后整体替换
旧版；只有注册回执才是替换证据。入口完成却没有受管资源不能算已登记；不要与持久事件部署重名。同一玩法的修复、重开和重启都沿用原
ID，不要用 `brick1` / `brick2` 之类的新名字重复部署同一用途。`#stop` 和 Host 断线都不会自动停止已登记的个人调度；世界重载后不恢复。

完整多文件 TypeScript 工程要离线持久化时，用 `run_workspace(lifecycle="persistent", deployment_id="…")`
（见 `script-workspace` Skill）；它保存到世界，加载就绪后无需 Host 即可恢复，列表里 `kind="workspace"`。
事件部署与工作区工程共用世界 ID，不能互相覆盖。ID 用 1–128 个 ASCII 字母、数字、下划线或连字符，如 `fireworks-1`。`list_js_deployments` 区分
`kind="event"` 与 `kind="workspace"`，记录版本、运行实例、监听数、活动任务和最近成功刻。

周期用 `ctx.every(key, ticks, step)`；一次延迟用 `ctx.after(ticks, step)`；施工用
`ctx.batch("court", blocks, (block, index) => place(block))`。单项工作要短，每刻可能处理多项。
注册后就返回，不等待任务跑完。用 `list_js_subscriptions` 核对：

- 只登记监听器时，查 `instances` 中本次实例的 `waiting_event` 和 `listeners`，再触发目标事件验证。此时 `schedules` 可以为空。
- 有调度任务时，查 `schedules`。`scheduled` 只代表排程，检查 `last_success_tick`、`completed`、`total`、`error` 和实际效果。注册成功、事件命中、过滤通过、首拍成功是不同阶段；只有可区分的游戏状态变化才证明玩法生效。

订阅事件中只在目标玩家与物品都匹配后启动循环；同一部署内用固定循环 key，开局前 `ctx.stop(key)` 再 `ctx.every(key, ...)` 可重开且不叠加。局末只停循环，保留事件订阅以便下一局。外部停止玩家调度用
`disable_js_deployment(deployment_id="pong-main", target="schedule")`。
停用和删除都必须指定 `target`：本人调度用 `schedule`，世界事件或持久工程用 `world`。已知来源就直接操作；确实分不清时先问玩家，不要切换目标重试。

### 测试与诊断

玩家说“没用”时，先看上次用了什么工具。`subscribe_js` 的 `active=true` 只在当时有效，
下轮列表为空符合预期，不能推断玩家退过世界。需要长期绑定时改用持久事件部署。
`list_js_subscriptions` 的 `data.size` 和 `data.schedule_size` 分别是本人订阅和调度总数；
`data.truncated=true` 时即使返回空行也不能认定目标不存在。`filtered` 是未派给本人回调的次数。
重复解绑收到 `remote_receipt=true` 和 `NOT_FOUND`，表示附加包未找到本人的订阅，不是本地拒绝。

已有持久绑定就用 `list_js_deployments` 查原 ID。比较同一版本、同一次加载内玩家操作前后的记录：

- `hits` 没增加：没观察到该事件，先核对触发动作和事件语义。缺少计数表示未知，不能当成零。
- `failures` 增加：看 `last_error`，修正原部署。其他事件能触发，不能证明这个事件也会触发。
- `successes` 增加：回调可能因玩家或物品不匹配而提前返回。再核对目标玩家和可区分的世界变化。
- `kind="workspace"` 的行来自工作区持久工程；看 `runtime_status`、`runtime.instance_id`、`listeners`、`active_tasks` 和 `last_success_tick`，与事件部署的 `hits`/`failures` 分开解读。恢复出的新实例沿用原版本与执行关联，旧版本实例的故障不应用于当前版本。

诊断用途 `purpose="diagnostic"` 禁止持久化，不要改标为正式功能重试。诊断优先只读；确需定时验证时用受管调度，不传 `deployment_id`，
设置有限次数和自停条件。需要玩家操作时，只保留正式绑定，给出一个动作和预期效果。

## 事件开局、停止与重开

例如“提问玩家使用钻石开局，结束后还能再玩”：用稳定 ID 的持久事件部署；过滤事件后只启动一个受管循环。

```js
const ev = __ev;
if (!ev.source || ev.source.name !== "OWNER_NAME" ||
    !ev.itemStack || ev.itemStack.typeId !== "minecraft:diamond") return;
ctx.stop("pong-step"); // 同一场新开前清除旧循环
let ticks = 0;
ctx.every("pong-step", 1, () => {
  ticks += 1;
  // 更新球与挡板；局末：ctx.stop("pong-step")，但不移除事件部署
});
```

首次验证世界部署时，用 `list_js_deployments` 记下 ID/version 和计数，做一次目标动作后再查；`hits` 未变说明尚未观察到事件，`failures` 增加先读 `last_error`，成功计数仍须核实目标效果。Host 收到 `script.runtime_error` 后，下一次相关模型请求会带当前实例的错误反馈。临时订阅和跨轮调度查 `list_js_subscriptions`，按原 key 或调度 ID 比对；过期实例的错误不应用于修复当前版本。`stage="cleanup"` 表示原实例解绑失败，`attempts` 是尝试次数，不代表新版回调出错。
查询工具不可用或列表截断且未找到目标时，说明无法核实，不能据此认定已停止或盲目重放。
活动实例的故障也可能在最后一次请求之后才到达：此时宿主会为发布者补一次**只读诊断**（不带工具、不写历史、每个发布请求最多一次，且仅限原对话与原发布者）。诊断里只说明位置、已停止的任务与建议，真实修复仍要等玩家授权后再动工具；不要声称已经改好了脚本，也不要要求玩家复述故障。

## 多玩家

同一世界可能有多个玩家。编写会写世界的脚本时：

- 限定影响范围（全服 / 指定玩家 / 当前位置）；
- 需要落盘的工作区文件按玩家分目录（例如 `players/<name>/`），共享上层才放根目录；
  具体结构由你按任务设计；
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
  不要让无关桥接事件启动循环。物品使用和方块交互的过滤见示例 7。
- 一次性延后写入可用 `system.run`。Addon 会把 `system.run`、`system.runTimeout`、`system.runInterval`
  和 `system.runJob` 的句柄登记到所属实例，替换或停用时一并清理。但原生句柄没有业务 key，
  每次事件都调用 `system.runInterval` 会叠加循环。持续任务用 `ctx.every`，同 key 重启会替换旧循环，
  可用 `ctx.status(key)` 查询、`ctx.stop(key)` 停止；不要用递归定时器模拟循环。

## 示例

### 1. 读取提问玩家的位置与维度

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

### 2. 在玩家旁边生成一只苦力怕

```js
if (!player) {
  return { ok: false, reason: "NO_PLAYER" };
}
const origin = player.location;
const spawned = dimension.spawnEntity("minecraft:creeper", {
  x: origin.x + 1,
  y: origin.y,
  z: origin.z,
});
return { ok: true, entity_id: spawned.id };
```

### 3. 把玩家视线命中的方块换成石头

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

### 4. 有界循环：列出在线玩家

```js
const names = [];
for (const each of world.getAllPlayers()) {
  names.push(each.name);
}
ctx.log("online", names.length);
return names;
```

### 5. 用 ctx.after 延迟执行（先确认写世界权限）

```js
if (!ctx.grant("world_write")) {
  return { ok: false, reason: "NO_WORLD_WRITE" };
}
ctx.after(20, () => {
  if (!player) {
    return;
  }
  dimension.spawnEntity("minecraft:creeper", player.location);
});
return { ok: true, scheduled_ticks: 20 };
```

### 6. 订阅玩家加入：向新玩家发送欢迎消息

欢迎后续加入的玩家用 `put_js_deployment`，signal：`world.afterEvents.playerSpawn`。

```js
const joined = __ev.player;
if (!__ev.initialSpawn) {
  return;
}
joined.sendMessage("欢迎来到这个世界，" + joined.name + "！");
```

### 7. 订阅提问玩家的物品使用事件

“使用钻石时触发”按物品使用处理：用 `put_js_deployment`，signal：`world.afterEvents.itemUse`，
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

### 8. 给提问玩家弹一个按钮表单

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

### 9. 事件部署：只响应目标事件，并用受管循环重开

signal：`system.afterEvents.scriptEventReceive`；用
`put_js_deployment(deployment_id="court-game", purpose="gameplay", ...)` 持久化。把 `OWNER_NAME` 与
`court:start` 换成实际值。同一 `deployment_id` 再次成功部署会整体替换旧版。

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

不要在回调里无条件 `system.runInterval`：桥接事件重复触发时会叠加出多套无法按 key
回收的循环。物品事件用 `__ev.source` 与 `__ev.itemStack` 过滤（见示例 7）。

### 10. beforeEvents：拦截玩家破坏指定方块

“玩家破坏钻石块时取消，并记录现场”：用 `put_js_deployment` 持久化，
signal：`world.beforeEvents.playerBreakBlock`。取消必须同步设置；改世界放进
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

### 11. 回执未知后的只读核对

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

- 用原 `deployment_id` / key 核对：`list_js_deployments`、`list_js_subscriptions`，或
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
