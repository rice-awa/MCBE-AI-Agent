# 2026-12-13：游戏 tick 调度依据

通过项目配置的 [SAPI MCP](https://sapi.dogelake.cn/mcp) 调用 get_symbol（server / System）和 get_page（/server/classes/System）。[中文镜像](https://sapi.dogelake.cn/server/classes/System) 与 [Microsoft 官方 System 文档](https://learn.microsoft.com/en-us/minecraft/creator/scriptapi/minecraft/server/system?view=minecraft-bedrock-stable) 交叉核对。Context7 返回当前官方文档，没有 2.8.0 专属索引；以下签名另核对本仓库 manifest 和本地 @minecraft/server 2.8.0 的 index.d.ts:20413–20542。

脚本导入 `import { system } from "@minecraft/server";`。system 是实例，System 是类型。调度以游戏刻计，不使用浏览器或 Node 的 setTimeout / setInterval。

| 场景 | SAPI | 释放 |
|---|---|---|
| 球、球拍和碰撞每 N 刻更新 | system.runInterval(step, N) | system.clearRun(id) |
| 得分后延迟发球 | system.runTimeout(serve, ticks) | system.clearRun(id) |
| 尽快延后一次 | system.run(step)，不保证精确下一刻 | system.clearRun(id) |
| 批量铺场地 | system.runJob(generator)，按项 yield | system.clearJob(id) |

runJob 按时间片推进，不保证每刻只处理一项。每项必须足够小；不能靠调度器中断正在执行的同步阻塞代码。持续移动用周期任务，施工用有限作业，玩家输入优先使用可用的事件。

仓库现有 ctx.after 已封装 runTimeout；ctx.repeat 是同步有限重复。设计中的 every、batch 和按键停止是拟新增的项目接口，并非官方 API。更新 dynamic-js 和 script-workspace Skill 时分别示范动态注入与工作区导入，避免模型每轮重写调度器。
