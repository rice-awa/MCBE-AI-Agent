---
name: script-workspace
description: 新建或修改小游戏、反复触发的道具能力等可复用玩法，单文件也优先写入工作区。
when_to_use: 独立试玩用个人入口；要合入整包时再接入主入口。
---

# script-workspace

## 一个世界维护一套 Addon

仅使用本轮提供的工具。工作区未挂载时不能读写或运行工程；只有文件工具时交付源码，说明未运行。

1. 个人玩法可放在 `players/<玩家名>/`。独立试玩用 `run_workspace(entry="players/Alex/pong.ts", lifecycle="schedule", deployment_id="pong")`，无需改主入口。更新时沿用本人的 ID。
2. 修改已有文件前先读。文件工具保存本轮草稿；运行、导出或本轮正常结束时成组提交。发生 `FILE_CHANGED` 时重读对应文件，合并他人的改动。运行失败不会撤销已提交的源码。
3. 要接入整包时，先读 `workspace_status` 指出的主入口（默认 `src/main.ts`）和相关源码。只补缺少的引用，检查相对路径和大小写。每个模块只初始化一次；如果已有显式初始化函数，
   沿用原调用方式，不要又在导入时启动一遍。

例如默认入口已接入乒乓球，Alex 新增画板时只加第二行。两个模块都在导入时注册各自的监听：

```ts
// src/main.ts
import "../players/Alex/pong";
import "../players/Alex/paint";
```

后来要改球速或改成钻石开局，读完入口和 `players/Alex/pong.ts` 后只改 `pong.ts`，保留画板。
先核实钻石能否触发所需事件，不能擅自把使用物品改成点击方块。一次性搭场、发物品不要放在
模块顶层；整包更新或重载会重新执行初始化。查状态和预检不提交源码；导出会提交源码，但不部署到游戏。导出见 `addon-export`。

## 更新整包或切换部署

- 核对个人试玩实例，切换到整包前按授权停用，避免重复触发。核对原发布者、作用域和整包的 `deployment_id`。沿用原作用域和 ID 更新，不为画板另跑一份整包。
  同一玩家同 ID 才能替换个人调度，另一位管理员用相同 ID 会另开一份。归属不明时先只改源码；
  切换作用域、迁移已有内联事件或可能重置进行中的对局时，先确认切换时机，避免两份同时触发。
- 新建时默认用本人跨轮调度，例如 `run_workspace(deployment_id="world-games")`，只监听事件也适用。
  省略 ID 和生命周期则只在本轮有效。
  只有成功登记受管资源才替换旧调度，`completed` 可能只是入口执行完毕。`#stop` 和 Host 断线
  都不会自动停止个人调度，世界重载后不恢复。停用本人调度须指定 `target="schedule"`。
- 只有玩家明确要求离线或重开世界仍运行，才新建世界持久工程：
  `run_workspace(lifecycle="persistent", deployment_id="world-games")`。世界 ID 仅限 1–128 个
  ASCII 字母、数字、下划线或连字符，不能覆盖同名世界事件。持久化受 `put_js_deployment` 开关控制。
  保存的是预检过的编译产物，世界就绪后无需 Host、工作区磁盘或玩家即可恢复。停用或删除须指定
  `target="world"`，成功后不再恢复。

## 事件与循环

个人玩法按事件对象核对目标玩家和物品，发布者身份不会自动限制触发者。每个功能用独立的循环 key。
例如在 `players/Alex/pong.ts` 中，开局事件匹配后调用 `start`，局末只停循环，保留监听以便重开：

```ts
import { ctx } from "@minecraft/agent";
import { updateBall } from "./court";

function start() {
  ctx.every("pong-ball", 1, updateBall);
}

function finish() {
  ctx.stop("pong-ball");
}
```

同 key 重启会替换原循环。周期和一次延迟（`ctx.after`）以游戏刻计。分批施工用 `ctx.batch("pong-floor", blocks, place)`，
单项工作保持短小，用 `ctx.status("pong-floor")` 核对完成后再开局。工作区 `ctx` 只提供调度能力，
不用浏览器计时器或递归调度。工作区回调不适用内联脚本的单拍计数例外，遍历集合用 `for...of`。导出时调度器随包交付，无需另装 `@minecraft/agent`。

## 从预检到效果

- 正常运行自带编译、类型检查和准入预检，无需先调一次
  `run_workspace(check_only=true)`。仅要求检查时才用它；`status="checked"` 和 `code_bytes`
  表示预检通过和产物大小，未下发、未写世界、未分配版本。
- 预检失败按诊断修源码，检查器不可用时按 `typecheck_recovery` 恢复。`SIZE_EXCEEDED` 时说明整包超出
  `max_code_bytes`，不擅自拆包或丢掉功能。运行和导出分别判断。权限拒绝、文件冲突或预检失败都不改用
  内联脚本或命令绕过。
- 本人调度查 `list_js_subscriptions`：仅监听时看 `instances` 的 `waiting_event` 和监听数，
  周期任务看 `schedules` 的 `last_success_tick`。世界工程查 `list_js_deployments` 中 `kind="workspace"`
  的 `version`、`runtime_status`、`runtime.instance_id`、`listeners`、`active_tasks` 和 `last_success_tick`。
  `persistent=true` 只证明已保存，`restore_on_reload` 只表示安排恢复。分别核实注册、触发、过滤命中、
  首拍和实际效果；需要玩家操作时给出一个动作和预期结果。
- 候选入口在切换前就可能改动世界，失败也不能假定已回滚。超时、取消、`unknown`、`side_effects="possible"`
  或 `script.runtime_error` 时按原 ID、版本和实例核对。查询工具不可用或列表截断且未找到目标时，
  说明无法核实，不换 ID、不盲目重放。
