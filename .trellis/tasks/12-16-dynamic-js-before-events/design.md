# 设计：沿用现有订阅注册表和资源所有权

## 信号与类型

`subscribe_js` 和 `put_js_deployment` 共用 Gateway 的 `check_subscription_signal` → `check_js` → Addon 的 `registerSubscription`。只接受三段路径，末段为合法标识符；根与事件族配对为 world.beforeEvents、world.afterEvents、system.afterEvents。系统 before 仍报 `BEFORE_EVENTS_UNSUPPORTED`，其余非法或不存在的信号报 `UNKNOWN_SIGNAL`。动态注册发生在世界就绪后，无法补发启动事件。

复用 checker 对 subscribe 回调首参的类型推导，不手列事件或假定所有事件都有 cancel。更新两处 after-only 诊断。Addon 验证实际 signal 可订阅，部署恢复也走相同解析器；不改变 MCBEWS/2 消息。保留 owner、key、版本、临时请求关闭标记及原子换版顺序：候选休眠 → 持久化成功 → 旧实例失效 → 激活新版。

## 派发与释放

- 保持 `subscriptions.ts` 的 ownerOnly 过滤和同步 handler 调用。常用身份来自 player / source，缺失则个人订阅不派发。世界部署不自动绑定发布者。原生 JS 沿用现有显式过滤语义。
- 直接把原始事件交给脚本，取消发生在返回或首次异步让出之前；不等待 Host 决策。受限写操作先复制必要数据，再通过受管 `system.run` 延后。检查命中通知及健康上报是否触发受限写操作，必要时仅延后上报。保留异常、Promise 拒绝、业务失败统计。
- 将“停止派发”与“引擎解绑”分开。原生代理和根订阅共用幂等释放逻辑，保留准确的旧 callback / token。先让旧回调不可执行；通常立即解绑，受限阶段则在可写阶段解绑。不能只按被解绑的事件类型判断调用环境，before 回调也可能移除 after 监听。
- 待解绑操作不得依赖已取消的 TimerOwner 或占满的用户调度额度。按具体注册实例去重，直到成功或明确报告失败再结束跟踪。旧清理不得按 key 重新查找并移除新实例。调度或重试失败要可诊断且有界，不记录代码和玩家正文。

## 生命周期契约

| 来源 | 结束或保留条件 |
| --- | --- |
| 临时订阅 | 退订、同 owner/key 成功替换、轮末、玩家离开、Host 断开或重载清理 |
| 世界部署 | 跨轮、跨连接；禁用、删除、成功换版释放旧实例；重载只恢复已启用的有效部署 |
| execute_js / run_workspace 原生监听 | 无 ID 随本轮或 Host 清理；已发布的同玩家同 ID 调度跨轮、跨断线保留，显式停止、成功替换或重载释放，不从世界存储恢复 |
| 嵌套监听及延后工作 | 随所属实例失效；引擎解绑清理本身必须能独立完成 |

## 兼容与回退

Host 与产品 Addon 配套交付。回退到旧 Addon 前先停用新建的 before 世界部署，避免旧恢复逻辑将其标为失败；保留原存储和 after 部署。无需数据迁移。

## 验证依据

本仓库锁定的 `@minecraft/server 2.8.0` 类型声明与微软的[执行时序](https://learn.microsoft.com/en-us/minecraft/creator/documents/scripting/system-run-guide?view=minecraft-bedrock-stable)及[解绑限制](https://learn.microsoft.com/en-us/minecraft/creator/scriptapi/minecraft/server/playerbreakblockbeforeeventsignal?view=minecraft-bedrock-stable)：不能把取消推迟到 system.run，也不能在受限回调内直接调用该信号的 unsubscribe。
