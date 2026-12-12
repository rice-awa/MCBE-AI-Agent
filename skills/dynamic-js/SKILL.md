---
name: dynamic-js
description: 在管理员启用 agent.dynamic_js 后，用 execute_js 与 subscribe_js 安全地编写、执行和订阅 @minecraft/server 动态脚本；强调先查 SAPI 文档、遵守准入规则与结果上限。
when_to_use: 玩家要求“写个脚本 / 做个小功能 / 监听某个事件 / 长按某物品触发效果”，且当前是管理员并已开启动态 JS；普通世界查询优先用 get_player_snapshot、get_look_block、find_entities 等只读工具。
---

# dynamic-js

把玩家的一句话需求变成可在当前世界执行的 `@minecraft/server` 脚本。动态 JS 与附加包同权限，
没有沙箱；管理员身份是唯一授权边界，写世界前必须说明影响。

## 前置条件（缺一不可）

1. 当前玩家是管理员（`dev_mode` 或 `auth.admins`）。
2. `agent.dynamic_js.enabled=true`，工具列表里能看到 `execute_js` / `subscribe_js`。
3. 世界已加载且附加包支持 `script_eval`；否则工具返回 `UNAVAILABLE`，不要假装执行成功。

任一条件不满足就停下来说明原因，不要改用命令或其它工具绕过审批边界。

## 工作顺序

1. **先查 SAPI，不要凭记忆写 API。** 用 sapi-docs MCP 的工具核对当前游戏版本（工具名都带
   `mcp_` 前缀，以工具列表里的实际名字为准）：
   - `mcp_resolve_versions` / `mcp_get_versions`：确认当前版本对应的 `@minecraft/server` 文档版本；
   - `mcp_search_docs`：按关键词找 API 页；`mcp_get_page` 读取页面正文；
   - `mcp_list_modules` / `mcp_list_symbols` / `mcp_get_symbol`：确认对象、方法、事件字段名与签名；
   - `mcp_search_by_tag` / `mcp_get_examples`：需要时按标签检索或找官方示例。
   查不到时明确说“未确认”，用最小、保守的
   API 写代码，并在结果里注明假设。
2. 需要一次性结果（读取位置、生成实体、放置方块）用 `execute_js`。
3. 需要持续行为（玩家加入、使用物品、定时效果）用 `subscribe_js`；订阅不持久化，
   `/reload` 或重连后失效。
4. 用 `ctx.log` 记录关键分支，把可读结果 `return` 出来。
5. 失败时按 `reason` 处理：`GUARD_REJECTED` 改代码，`WORLD_NOT_READY` 稍后再试，
   `UNKNOWN` 表示可能已执行，**不要自动重试有副作用的代码**。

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
- 循环用 `ctx.repeat(n, fn)`（`n` 最多 256），延时用 `ctx.after(ticks, fn)`；
  `for (const x of ...)` 允许。
- 结果 `value_preview` 最多 2048 B、整条结果最多 4096 B；日志最多 20 条 × 200 字符；
  栈最多 8 帧。返回大对象前先裁剪。
- 工具调用超时由宿主截止；阻塞代码可能卡死托管客户端，没有可调 watchdog。
- 写世界前先说明会影响哪些玩家或方块；不要清空背包、循环填区块或做无界操作。

## 多玩家

同一世界可能有多个玩家。编写会写世界的脚本时：

- 先说明影响范围（全服 / 指定玩家 / 当前位置）；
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

### 7. 订阅物品使用（先查 SAPI；钻石可能没有使用行为）

signal：`world.afterEvents.itemUse`

```js
const used = __ev.itemStack;
const source = __ev.source;
if (!used || used.typeId !== "minecraft:diamond") {
  return;
}
ctx.after(20, () => {
  source.dimension.spawnEntity("minecraft:creeper", source.location);
});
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

## 失败与回报

- `EXECUTED`：把 `value_preview` 转述给玩家；日志只挑关键一条。
- `REJECTED`：说明是哪条准入规则，改写后重试；不要绕过 guards。
- `DISABLED` / `UNAVAILABLE`：说明动态 JS 或世界能力不可用。
- `UNKNOWN`：可能已经执行；先说明状态，不要自动重跑有副作用的代码。
