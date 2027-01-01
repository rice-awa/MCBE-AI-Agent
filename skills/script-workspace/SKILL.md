---
name: script-workspace
description: 可反复触发、以后要改的玩法，单文件也优先写工作区 TypeScript。
when_to_use: 独立入口和整包都可直接持久部署，整包用主入口。明确临时试玩才新建个人调度。
---

# script-workspace

## 按玩家目的选择入口和生命周期

- “做个能反复玩的乒乓球”可以独立发布，不用改主入口。新玩法默认显式持久化，使用稳定 ID，例如 `run_workspace(entry="players/Alex/pong.ts", lifecycle="persistent", deployment_id="alex-pong")`。世界就绪后会恢复编译产物，无需 Host 或玩家在线。
- “只想临时试玩，别存到世界”才新建个人调度，例如 `run_workspace(entry="players/Alex/pong.ts", lifecycle="schedule", deployment_id="alex-pong")`。它能跨轮监听，`#stop` 和 Host 断线不会自动停止，世界重载后不恢复。
- “只检查一下”用 `run_workspace(entry="players/Alex/pong.ts", check_only=true)`。`status="checked"` 只表示预检通过。正常运行自带预检，无需另查。只有文件工具时交付源码，说明未运行。

更新已有玩法沿用原作用域、入口和 ID。世界 ID 用 1–128 个 ASCII 字母、数字、下划线或连字符，不能覆盖同名世界事件。个人调度只有同一玩家同 ID 成功登记受管资源才替换旧版。另一位管理员用相同 ID 会另开一份。

## 从独立玩法并入整包

工作区由同世界玩家共享。修改前读目标文件，遇到 `FILE_CHANGED` 重读并合并。运行、导出或本轮正常结束时成组提交草稿，运行失败不会撤销已提交的源码。导出见 `addon-export`。

并入整包时读 `workspace_status()` 指出的主入口和相关源码。沿用现有初始化方式，每个模块只启动一次。假设画板已接入，加入乒乓球只需补第二行。

```ts
// src/main.ts
import "../players/Alex/paint";
import "../players/Alex/pong";
```

切换入口或作用域前查旧实例和主入口引用，确认切换已获授权。按原 ID 用 `disable_js_deployment` 停旧，个人调度指定 `target="schedule"`，世界部署指定 `target="world"`。核对已停止再发布，避免同一动作触发两次。归属不清或停用结果未知时，不另开一份。

整包省略 `entry`，例如用原 ID 更新整包 `run_workspace(lifecycle="persistent", deployment_id="world-games")`。以后只改球速就改 `pong.ts` 并更新原整包，保留画板。一次性搭场、发物品用 `execute_js`，放在模块顶层会随更新或重载重复执行。

## 事件与循环

可重复使用的玩法默认对所有玩家开放。按事件取实际触发者、核对物品；轮询时逐个处理符合条件的玩家。只有需求限定对象时才核对身份，不从文件路径或部署者推断。

用玩家 ID 区分表单、冷却和播放进度，退出或结束时只清理本人的临时状态和循环。共享场地按场次管理，避免一人重开或退出打断其他场次。

例如 `players/Alex/pong.ts` 不限 Alex 开局。每场用独立的循环 key，局末只停本场循环，保留监听以便重开：

```ts
import { ctx } from "@minecraft/agent";
import { updateBall } from "./court";

function start(matchId: string) {
  ctx.every(`pong-ball-${matchId}`, 1, () => updateBall(matchId));
}

function finish(matchId: string) {
  ctx.stop(`pong-ball-${matchId}`);
}
```

同 key 重启会替换原循环。周期和一次延迟（`ctx.after`）以游戏刻计。分批施工用 `ctx.batch("pong-floor", blocks, place)`，
单项工作保持短小，用 `ctx.status("pong-floor")` 核对完成后再开局。工作区 `ctx` 只提供调度能力，
不用浏览器计时器或递归调度。工作区回调不适用内联脚本的单拍计数例外，遍历集合用 `for...of`。导出时调度器随包交付，无需另装 `@minecraft/agent`。

## 按回执判断运行效果

`list_js_runtime()` 默认查全部。只启用一个列表时用对应的 `list_js_deployments`（世界）或 `list_js_subscriptions`（本人）。

- `list_js_runtime(target="world")` 中找 `kind="workspace"` 的原 ID。要核对版本，给 `workspace_status` 传实际部署入口，例如独立玩法用 `workspace_status(entry="players/Alex/pong.ts")`，整包用主入口路径。按原 ID 看 `source_changed`，它比较 `compile_hash`，`false` 表示产物一致，`null` 表示未知。不能凭 `version` 或文件时间推断。
- `persistent=true` 只证明已保存，`restore_on_reload` 只表示安排恢复。看 `runtime_status`、`runtime.instance_id`、`listeners`、`active_tasks` 和 `last_success_tick`。本人试玩查 `list_js_runtime(target="schedule")`，只监听时看 `instances` 的 `waiting_event`，周期任务看 `schedules`。需要玩家触发时给出一个动作和可观察的预期效果。
- 预检失败按诊断修源码。`typecheck_status=unavailable` 表示跳过了类型检查，按编译和运行回执判断结果。`SIZE_EXCEEDED` 对照单个产物的 `code_bytes` 与 `max_code_bytes`。持久化受 `put_js_deployment` 配置控制。权限不足、容量不足或预检失败时不擅自清理、拆包或改用个人调度、内联脚本和命令。
- `STORAGE_BUDGET_EXCEEDED` 是世界部署共用空间不足。查 `list_js_runtime(target="world")`，按回执说明当前占用、`storage_remaining_bytes`、含停用预留的整表 `storage_required_bytes` 和缺口 `storage_shortfall_bytes`；没有读数不估算，顶层 `storage_bytes` 是引擎总占用。停用不释放记录，停用因容量不足失败时原任务仍在运行。删除须单独授权。
- 分开说明 `source_published`（源码已保存）、`execution_phase` 和 `persistent`。`not_started` 表示未启动；`completed` 后保存失败仍可能改过世界。已保存但激活失败先查版本；`STORAGE_STATE_UNKNOWN` 时停止写入，重载世界后核对，不盲目重试。
- 候选入口失败也可能已改动世界。超时、取消、`unknown`、`side_effects="possible"` 或 `script.runtime_error` 时按原 ID、版本和实例核对。查询工具不可用或列表截断且未找到目标时，说明无法核实，不换 ID、不盲目重放。
