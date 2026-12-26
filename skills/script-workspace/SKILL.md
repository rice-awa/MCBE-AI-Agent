---
name: script-workspace
description: 在管理员工作区能力可用时，读取、修改和维护多文件 TypeScript 工程，并按需要编译、运行或交付。
when_to_use: 玩家要求维护现有脚本工程、拆分模块、处理编译错误或在当前世界运行工作区代码，且本轮提供相应工作区工具。
---

# script-workspace

## 先确认本轮能力

只使用工具列表中实际出现的工作区文件工具与运行入口。工作区共享同一根目录，个人项目放在
`players/<玩家名>/`，共享资源放根目录。普通读取不加锁；写入前取得工作区写锁，写完后释放。
工具不可用或权限拒绝时停止，不通过动态 JS 或命令工具绕过。

## 编辑与验证

- `workspace_status` 可查看入口（默认 `src/main.ts`）及预检器准备状态。Host 使用锁定的 TypeScript Compiler API 与项目锁定的 Bedrock SAPI 声明对源码做语义检查；这不是仅打包。若预检器未准备，读取 `typecheck_recovery` 并按指引恢复，不能把 unavailable 当通过或绕过检查。按需查看已有代码，保留项目约定。
- 只改满足请求所需的文件。写入遇到版本冲突时，合并当前文件的改动，不用旧快照覆盖新内容。
- `run_workspace(check_only=true)` 返回 `status="checked"` 和编译产物大小 `code_bytes`，只表示预检通过，未下发执行、未写世界、未分配版本。预检失败时先按诊断修正源码。
- 执行后分别核实事件等待、过滤命中、首拍成功和实际玩法效果。超时、取消或收到 `script.runtime_error` 时，按原 ID 和实例核对：跨轮调度查 `list_js_subscriptions`，世界部署查 `list_js_deployments`。查询工具不可用或列表截断且未找到目标时，说明无法核实，不换 ID、不盲目重放。
- 要在当前世界游玩时验证实际行为；要交付工程时参照 addon-export 指南。

## 模块与运行

- TypeScript 模块由入口显式导入。新增文件后检查入口引用和相对路径大小写。
- 运行前确认目标入口、源码快照和编译结果对应同一版本。编译失败不得声称已下发或运行。
- 个人事件功能按事件对象过滤提问玩家。订阅创建者只决定谁可管理订阅，不会自动限制触发者。
- 更新长期行为时替换对应功能，不叠加重复回调；先检查已有状态，再决定更新或清理。
- 若当前工具只支持文件编辑而没有工作区运行入口，说明代码仍未在当前世界运行。

## 工作区调度

用命名导入获得调度器，别写浏览器定时器、递归计时或手动维护 SAPI 句柄。

```ts
import { ctx } from "@minecraft/agent";
import { updateBall, serve, place, blocks } from "./court";

ctx.every("ball", 1, updateBall);
ctx.after(20, serve);
ctx.batch("floor", blocks, (block) => place(block));
```

这里只示范三种用法；分批施工完成、核实场地后再启动游戏。每项保持短小，用
`ctx.status("floor")` 查看进度，`ctx.stop("ball")` 停指定循环。单次延迟和周期的单位是游戏刻。
正式游戏用 `run_workspace` 传稳定 `deployment_id`，成功注册后整体替换该部署；事件触发后再启动受管循环，局末停止循环但保留监听，以允许下一局重开。临时任务随整轮清理。
这只属于本人跨轮 schedule，不是世界持久工程，`#stop` 和 Host 断线都不会自动停掉已登记的个人调度，世界重载后不恢复。用 `list_js_subscriptions` 查 `schedules` 的最近成功 tick；仅登记监听器时查 `instances` 的 `waiting_event` 和监听数，再触发目标事件验证。
停用该调度用 `disable_js_deployment` 并显式指定 `target="schedule"`。
没有留下受管资源时，`completed` 仅表示入口完成，未替换同名旧调度。旧调度 ID（如 `球场.v1`）继续有效。注册成功不代表游戏已可玩。

## 世界持久工程

只有玩家明确要求“部署到世界，离线/重开世界也能运行”时，才用
`run_workspace(lifecycle="persistent", deployment_id="<稳定 ID>")`。省略 `lifecycle` 不保存部署记录，但入口仍可能改变世界；
`persistent` 必须提供稳定 ID，只能用 1–128 个 ASCII 字母、数字、下划线或连字符。持久写入沿用 `put_js_deployment` 的工具开关，被禁用时会拒绝。

- 保存的是通过工作区预检的同一份编译产物，支持多文件导入、顶层 `ctx.every` / `ctx.after` / `ctx.batch`
  和事件触发后再启动循环。世界加载就绪后无需 Host、工作区磁盘或玩家即可恢复。
  工作区 `@minecraft/agent` 的 `ctx` 只提供调度能力，不提供普通动态 JS 的命令接口。
- 顶层初始化按幂等编写（重载或替换会重新执行顶层代码；替换先运行候选入口，写入验证后才切换受管资源）。每个启用版本只启动一份；
  同 ID 更新先验证保存再替换，只有确实回读到旧值时才能确认旧记录仍在；存储未知时先核对。顶层已经产生的世界修改无法回滚。
- 用 `list_js_deployments` 核对 `kind="workspace"` 记录的 `version`、`runtime_status`、`runtime.instance_id`、
  `listeners`、`active_tasks` 和 `last_success_tick`。回执中的 `persistent=true` 只表示本次保存已确认，
  `restore_on_reload` 只表示已安排恢复；两者都不证明首拍、事件触发或实际效果。
- 入口失败仍可能已保存新版本或部分改动世界；`side_effects="possible"` 或回执 `unknown` 时先用原 `deployment_id` 和版本核对列表，不要换 ID 或盲目重放。恢复后的实例异常
  沿用原发布账本与版本进入诊断；用 `disable_js_deployment` 或 `delete_js_deployment` 时必须指定
  `target="world"`。停用或删除成功后，重载不会恢复该工程。

最小多文件示例（`src/main.ts` 与 `src/tick.ts`）：

```ts
// src/tick.ts
import { world } from "@minecraft/server";

let ticks = 0;
export function step(): void {
  ticks += 1;
  if (ticks % 10 === 0) {
    world.setDynamicProperty("workspace_ticks", String(ticks));
  }
}
```

```ts
// src/main.ts
import { ctx } from "@minecraft/agent";
import { step } from "./tick";

ctx.every("workspace-loop", 40, step);
```

顶层只注册受管任务，不写依赖 Host 的命令或一次性世界改动。

导出时调度器随包交付，不需要宿主或安装名为 `@minecraft/agent` 的依赖。

## 报告

优先告诉玩家功能代码现在处于什么状态，以及如何触发和观察结果。仅在玩家询问时展开文件布局、
代码或编译诊断。外部效果无法确认时明确说结果未知。
