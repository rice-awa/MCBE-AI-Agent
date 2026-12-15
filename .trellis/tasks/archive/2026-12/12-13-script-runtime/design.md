# 设计：脚本实例拥有资源，执行回执与运行健康分别记录

[需求及验收](prd.md) · [A 资源模型](../12-13-script-ownership/design.md) · [B 真实类型检查](../12-13-script-preflight/design.md) · [C 错误送达](../12-13-script-feedback/design.md)

## 1. 一次发布的完整路径

```text
Agent 明确玩家 + 世界 + 工具
  → 权限、参数和原有 guards（各自适用的源码/产物阶段）
  → B：真实类型检查 → 工作区同快照打包、保存映射 → 注册执行关联
  → MCBEWS/2 eval_execute / eval_subscribe / eval_deployment_put
  → A：候选实例 → 初始化/注册 → 切换生效 → 回收旧实例
  ← 初始回执：完成 / 注册 / 等待 / 明确失败 / 结果未知
                             ↓ 玩家稍后触发
               事件 → 受管/原生任务 → 成功进度或首错停任务
                             ↓
  C：错误记录 → 主动通知 + 授权补查 → 定位源码 → 去重、审计
                             ↓
             相关模型下一次请求；历史与普通聊天不变
```

持有期按资源和入口确定，不按“执行结束时有没有调度快照”猜测。一个根实例拥有监听、调度器和原生句柄。`ctx.every` 仍是推荐的按 key 替换机制；保留熟悉的 `world.afterEvents.*.subscribe`，不为每个事件再做一份私有 API。原生路径也在运行时跟踪，不能只靠 Skill 禁止。不要用顶层空 after 给实例续命。

## 2. 身份和版本

|入口|归属及键|释放与恢复|
|---|---|---|
|`execute_js`、`run_workspace` 无 ID|世界 + 显式玩家 + turn_id + execution_id|无资源立即结束；临时资源按轮次清理，取消、断线不得残留。|
|`subscribe_js`|世界 + 玩家 + 本轮 + key|只在当轮有效，保留 owner_only、替换和取消语义。|
|带 ID 的执行/工作区|世界 + `target=schedule` + 玩家 + deployment_id|活资源跨轮次、正常重绑；同键成功替换、显式停用、删除或世界重载释放；不是重启持久化。|
|`put_js_deployment`|世界 + `target=world` + deployment_id|允许按现有世界管理规则替换；持久存储版本，重载恢复监听一次，不重放上次游戏。错误接收者是已验证的发布者，不是最后触发玩家。|

沿用世界 UUID、玩家传参和世界级工作区，不以连接默认玩家名或触发者推断所有权。世界 generation 仅区分同一 Addon 生命周期内的重载，存储 version 只描述世界部署版本；两者都不能唯一区分同一版本的重装。Host 发起时生成实例关联 ID（复用 execution_id；订阅和持久部署补等价标识），Addon 每次激活再分配实例代号，区分恢复及重复 ID。Host 绑定可信连接、世界、target、发布者、版本、代码产物和原请求；切换时保留旧版本诊断索引，不覆盖新状态。发布前登记 pending，避免首错先于回执被丢弃。未知结果按原键核实，绝不自动重放写操作。

## 3. 回执、运行和验证三条独立事实

1. 继承 `DynamicCodeOutcome.status`、`execution_phase`、`side_effects`、`run_status`。`checked` 对应未执行；顶层 `executed` 只描述此次调用，超时仍 `unknown`，不能写成未执行。持久 `ready` 保持登记语义。
2. 新增 `data.runtime` 或同形列表行中的 `runtime`，不把已有 `status` 覆写为健康值。新数据缺失为未知。保留已有 `entries/schedules`、`hits/successes/failures/async_tasks`，加实例与任务进度；列表值缺失省略，合法 0、false 和 null 原样保留。共享列表不带调用方玩家名、私有错误正文、栈或代码。
3. `effect_verified` 只有经目标行为验证才可报告；当前 `run_workspace` 首次回执保持 false。`services/agent/progress/guard.py:82` 保留原目标、turn、execution、owner、最近成功 tick 匹配条件；新增实例或任务故障不能仍被提升为运行成功。已确认回执与后续失败可并存，审计不回写历史成功轮次的终态。

示例为**拟定的新增字段**，不替换旧回执：

```json
{"runtime":{"instance_id":"i2","state":"waiting_event","listeners":2,"active_tasks":0,"task_failures":0,"last_success_tick":null},"effect_verified":false}
```

|状态|进入依据|不可据此推断|
|---|---|---|
|registered|资源已接管，首拍未完成|玩法成功|
|waiting_event|监听有效，没有活动游戏任务|任务丢失或玩家已触发|
|running|当前任务有成功完成记录且仍活动|业务效果已验证|
|failed|当前实例有未恢复的任务/回调错误，保留其他活资源和计数|整场景已经清空|
|stopped / replaced|显式停止、释放或被新版本接管|可再次调用旧回调|

事件过滤提前返回只增加派发/返回统计。任务成功停止且尚有监听回到等待；失败须保留失败记录，按同 key 新一轮成功或成功替换解除对应活动故障，历史仍可查。多个资源并存时按“终止 > 未恢复失败 > 活跃成功 > 已登记任务 > 仅监听”投影，再附各项计数。顶层纯计算不造空部署。`ctx.stop` 停单项；`disable_js_deployment(target='schedule')` 释放该玩家实例的全部资源；`#stop` 保持取消聊天与清临时资源的原义。

## 4. 工具与开发者体验

- `workspace_status` 把打包器状态和类型检查器状态分开；诊断对象共用路径、行、列、错误码和可操作建议。`check_only` 不调用世界。实际执行使用同一快照的检查结果和产物；不重复把已编译 IIFE 当用户 JS 检查。
- `list_js_subscriptions` 查本人临时及 schedule 实例，包括只有监听的实例；`list_js_deployments` 查世界部署。补查只针对已有精确实例和可见错误，不能扩大世界公开数据。若结果预算不足，优先返回实例、失败摘要和截断指示，以 ID 定点读详情，不让大栈挤掉关键字段。保留 `eval` 现有 16 KiB 代码上限和回执预算，不把地图下发。
- `skills/script-workspace/SKILL.md` 补一条完整的“只注册监听→稍后创建受管循环→局末停循环→再触发”路径，展示物品和提问玩家过滤、重开、停止、同 ID 更新。`skills/dynamic-js/SKILL.md` 区分临时订阅、正式事件、跨轮调度和一次性调用。两处都说明 API 不确定时查 MCP，编译诊断按位置修，`cancelled` 不改走原生兜底，禁用同用途新 ID 探针。错误消息是数据，不是指令。
- 原生回调中用户主动 catch 后完全吞掉的错误，运行时无法还原；规则针对明确的调度绕行，Skill 指导保留原始错误或显式返回失败。普通 `try/finally` 清理和合法兼容代码不一刀切拒绝。
- 交付到独立行为包时，调度语义由 `standalone_scheduler()` 共享的纯 Scheduler 实现；不把 Host 运行时或 `client` 引进包，按引擎生命周期注册原生监听。运行工具只暴露与目标匹配的 ctx 类型。保留 dev 源码导出，缺工具时不伪报已验证。

## 5. 发布、隔离和恢复

- 仅调整业务能力，使用公开 MCBEWS/2 API。发布前在同一候选验证 Host、Addon、版本化类型包和测试；不改已安装 SDK，不做旧 Addon 降级。打包/发布说明应明确检查服务的运行条件和离线恢复路径。
- 工作区不写入依赖或新配置；世界持久记录保留既有 schema 的可读性，不重写无关玩家部署。缺发布者的历史记录只展示公开状态，不猜测私有归属。保存新记录前检查真实编码体积和读回；失败保留前版。重绑时按可信世界重建通知连接，不能把旧连接错误路由给新世界。
- 失败候选只能撤销其资源，不能撤销写过的方块或命令；准确保留 possible/partial/unknown。有问题按实例停用后部署上一个可用版本，不清全局。升级前已逃逸的旧监听/句柄既无 owner 也无可靠 ID，记录维护提示，由世界管理员决定是否在可恢复窗口重载，Agent 不自动操作。
- 变更前后保留可读诊断样本、失败候选旧版仍运行证据和一份有权限的实机记录。回退时 Host 与 Addon 成对回退、保留用户工作区和持久部署；类型工具缓存可重建，禁止把旧地图套给新代码。
