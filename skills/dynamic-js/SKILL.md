---
name: dynamic-js
description: 在管理员启用 agent.dynamic_js 后，用 execute_js 与 subscribe_js 编写、执行和订阅 @minecraft/server 动态脚本；遵守准入、玩家隔离与结果约束，只核对会改变实现的 API 疑点。
when_to_use: 玩家要求“写个脚本 / 做个小功能 / 监听某个事件 / 长按某物品触发效果”，且当前是管理员并已开启动态 JS；普通世界查询优先用 get_player_snapshot、get_look_block、find_entities 等只读工具。
---

# dynamic-js

把玩家的一句话需求变成可在当前世界执行的 `@minecraft/server` 脚本。动态 JS 与附加包同权限，
没有沙箱，仅限管理员使用。

## 前置条件（缺一不可）

1. 当前玩家是管理员（`dev_mode` 或 `auth.admins`）。
2. `agent.dynamic_js.enabled=true`，工具列表里能看到 `execute_js` / `subscribe_js`。
3. 世界已加载且附加包支持 `script_eval`；否则工具返回 `UNAVAILABLE`，不要假装执行成功。

任一条件不满足就停下来说明原因，不要改用命令或其它工具绕过审批边界。

## 工具选择与结果判断

1. **选最短的验证路径。** 测执行器时，用一次只读 `execute_js` 返回一个玩家能认出的值。
   查已有订阅就直接列出；取消时按目标 key 解除并确认结果。目标已完成就停，不顺手测试
   其它功能。
2. **只查会改变实现的 API 疑点。** 先复用当前上下文中已核对且版本匹配的签名和示例；不确定
   的成员再用 sapi-docs MCP 定向核对。其工具名带 `mcp_` 前缀，以本轮工具列表为准：已知名称
   时直接查符号/成员（如 `mcp_get_symbol`），不知道名称才用 `mcp_search_docs` 搜索；需要时
   用 `mcp_get_versions` 确认文档版本。信息足够就停；仍无法确认时说明限制，并用最小只读
   验证或停止，不猜测高影响 API。
3. **只做一条满足需求的触发路径。** 一次性行为用 `execute_js`，持续行为用 `subscribe_js`。
   回调只有 `__ev`，没有 `player`、`dimension` 快捷变量或 `ctx.cmd`。从对应事件取触发者，
   与已确认的提问者比对；订阅 owner 只决定谁能管理订阅，不会自动限制谁能触发回调。若无法
   确定个人归属，不要注册会对全服生效的写入。先验证核心交互，再做装饰和奖励；不要暗中
   增加备用触发入口。
4. **根据回执判断效果。** 工具成功不等于脚本业务成功，注册成功也不等于脚本已运行；
   按下面的「状态分层」核对。权限或策略拒绝后停止。
5. **只返回玩家需要的事实。** 日志、调用标识、版本和信号名留在审计。

## 状态分层：注册不等于生效

按顺序核对，前一层成立不代表后一层。报告时说明实际停在哪一层：

1. **已持久化**：`put_js_deployment` 返回正的 `version`，`list_js_deployments` 能看到同
   `deployment_id`、同 `version` 的条目。只说明写入了世界存储。
2. **已注册**：`subscribe_js` 返回 `active: true`，或持久部署的 `runtime_status` 为
   `ready`。只说明回调挂上了，不代表事件发生过。
3. **已触发**：订阅出现 `hits > 0`、`last_trigger_tick`；调度出现非空
   `last_success_tick` 或 `completed > 0`。`scheduled`、`completed: 0`、
   `last_success_tick: null` 都只说明尚未运行。
4. **实际效果**：目标出现可与其它原因区分的变化（数量、位置、类型变化，或带明确计数
   的回执）。重复写入同种方块、探测目标本来相同、只看到注册回执都不算效果。
5. **重载恢复**：`/reload` 或重新进入世界后，同一 `deployment_id` 的 `runtime_status`
   重新为 `ready`，`version` 仍是最后持久化的版本，并且没有自动重开玩家玩法。

只到第 1、2 层时，说“已注册，尚未验证触发与效果”；不要写成“游戏已运行”“功能已完成”
或“测试通过”。第 4、5 层缺少证据时如实保留待验证。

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
  裸 `runCommand`、`while`、`do` 与 C 风格 `for`。
- 同步有限重复用 `ctx.repeat(n, fn)`（`n` 最多 256），延时用 `ctx.after(ticks, fn)`；
  `for (const x of ...)` 允许。
- 结果 `value_preview` 最多 2048 B、整条结果最多 4096 B；日志最多 20 条 × 200 字符；
  栈最多 8 帧。返回大对象前先裁剪。
- 脚本执行最多 3000 ms，传输等待另计；无法抢占阻塞的同步代码。
- 明确影响范围；不要清空背包、循环填区块或做无界操作。

## 调度与部署的生命周期

### 正式玩法

需要回复后继续运行、跨轮保留的玩法，用 `put_js_deployment` 持久化事件部署；持续轮询用
`execute_js` 传固定 `deployment_id`（如 `pong-main`）。同玩家同 ID 成功注册后整体替换
旧版，不会叠加第二个循环；不要与持久事件部署重名。同一玩法的修复、重开和重启都沿用原
ID，不要用 `brick1` / `brick2` 之类的新名字重复部署同一用途。

周期用 `ctx.every(key, ticks, step)`；一次延迟用 `ctx.after(ticks, step)`；施工用
`ctx.batch("court", blocks, (block, index) => place(block))`。单项工作要短，每刻可能处理多项。
只注册后返回，不等待已部署任务跑完。用 `list_js_subscriptions` 查看 `schedules`：
`scheduled` 只代表排程，检查 `last_success_tick`、`completed`、`total`、`error` 和实际效果。
脚本内可按键 `ctx.stop(key)`。外部停止玩家调度用
`disable_js_deployment(deployment_id="pong-main", target="schedule")`。
停用或删除时省略 `target` 表示世界持久事件部署；找不到调度时不要切换目标重试。

### 测试与诊断

测试/诊断默认只读：读取方块、实体或返回计数值，不写世界。确需调度才能验证时：

- 不要传 `deployment_id`，这样的作业在本轮结束时由宿主清理；
- 用 `ctx.every` / `ctx.after` / `ctx.batch` 受管调度，不用裸 `system.runInterval`；
- 设置有限次数与自停条件，不能让诊断变成无期限的世界写入；
- 用可区分的读数验证，不要把“注册成功”或“重复写入原值”当作回调已执行。

```js
// 诊断：每 10 tick 计数一次，5 次后自停；不传 deployment_id。
let runs = 0;
ctx.every("diag-loop", 10, () => {
  runs += 1;
  if (runs >= 5) {
    ctx.stop("diag-loop");
  }
});
return { ok: true, key: "diag-loop", planned: 5 };
```

正式跨轮任务才需要 `deployment_id`，不要为了保留诊断而升级它。

## 多玩家

同一世界可能有多个玩家。编写会写世界的脚本时：

- 限定影响范围（全服 / 指定玩家 / 当前位置）；
- 需要落盘的工作区文件按玩家分目录（例如 `players/<name>/`），共享上层才放根目录；
  具体结构由你按任务设计；
- 不要假设 `world.getAllPlayers()[0]` 就是提问者，优先使用注入的 `player`。

## 订阅 hard rules

- `signal` 只接受 `world.afterEvents.*` 与 `system.afterEvents.*`；`beforeEvents` 不支持。
- `key` 幂等：同 key 再次订阅会替换旧订阅；上限 32 个，超出淘汰最老。
- 回调里事件对象是 `__ev`；注入与 `execute_js` 相同，但没有 `player` / `dimension` 快捷变量。
- 回调异常会被吞掉并计数，不影响其它事件；重活放到 `ctx.after(0, ...)`。
- 订阅归当前玩家所有，`playerLeave` 时自动清理；`/reload` 后全部失效。
- 事件是否触发由游戏版本决定。例如 `world.afterEvents.itemUse` 对没有使用行为的物品
  （如钻石）可能不触发；不确定时先查 SAPI，再考虑自定义物品组件等静态方案。
- 事件部署必须过滤目标：`scriptEventReceive` 检查 `__ev.id`，物品事件检查
  `__ev.source`，需要时再比对 `__ev.sourceEntity` 的玩家名与物品类型。任何桥接事件都
  直接启动循环，会让无关事件重复开局。
- 需要持续循环就用 `ctx.every`：同一 key 再次启动会替换旧循环，状态可用 `ctx.status`
  读取。订阅回调里的裸 `system.run` / `system.runInterval` 会随订阅回收，但 `execute_js`
  里的裸句柄不受部署管理，替换、停用和清理都回收不到。
- 同一玩法重开先替换自己的 key / `deployment_id`，不要靠换名避免冲突。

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

signal：`world.afterEvents.playerSpawn`

```js
const joined = __ev.player;
if (!__ev.initialSpawn) {
  return;
}
joined.sendMessage("欢迎来到这个世界，" + joined.name + "！");
```

### 7. 订阅提问玩家的物品使用事件

signal：`world.afterEvents.itemUse`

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
ctx.log("owner_item_use", used.typeId);
```

### 8. 给提问玩家弹一个按钮表单

`@minecraft/server-ui` 已注入，不需要（也不能）写 `import`。`show()` 是 Promise，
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
`put_js_deployment(deployment_id="court-game", ...)` 持久化。把 `OWNER_NAME` 与
`court:start` 换成实际值。同一 `deployment_id` 再次成功部署会整体替换旧版。

```js
if (__ev.id !== "court:start") {
  return;
}
const source = __ev.sourceEntity;
if (!source || source.name !== "OWNER_NAME") {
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

### 10. 回执未知后的只读核对

回执超时或查询失败时，先用原 `deployment_id` / key 核对，不要再部署一次。下面只读，
返回可用于区分“未部署”“已部署但未触发”的现场读数。

```js
const stage = dimension.getBlock({ x: 0, y: 64, z: 0 })?.typeId ?? "missing";
return {
  ok: true,
  stage,
  tick: system.currentTick,
  online: world.getAllPlayers().length,
};
```

这一步不能证明玩法在运行；它只能区分两种状态。仍无新证据时如实报告 unknown。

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
- 明确未执行的语法/参数错误可做最小修正后重试；`GUARD_REJECTED`、权限或策略拒绝时说明限制并停止，不得绕过。
- `WORLD_NOT_READY` 只在确认脚本尚未执行、且世界状态允许时再尝试；先检查当前返回契约，不要把所有失败都当成可重试。
- 执行开始后抛错、取消、超时或 `UNKNOWN` 都可能已有部分副作用。如实说明不确定性，结合最新指令和重复执行的风险选择下一步。
- `DISABLED` / `UNAVAILABLE`：说明缺少的开关或世界能力，不改用其它工具绕过权限边界。
- 告诉玩家已确认的影响与下一步即可。日志、栈、请求号和版本留在审计，除非玩家主动要求排障细节。
