# 个人订阅、查询与工具提示

[父任务](../../../12-19-script-workspace-repair/prd.md) · [审查依据](../../../../../.trellis/archive/reviews/dynamic-js-workspace-review-20261219.md) · 前置：[脚本生命周期中的 T04 停用回执](../12-19-script-lifecycle/prd.md)

按玩家隔离事件，让模型区分列表截断与真实空结果，只提示当前可用的工具。

## 验收条件（Acceptance Criteria）

### T07 · 按信号识别个人事件并精确取消订阅

P2 · §2 个人订阅、§3 取消订阅。本人触发 sourceEntity 或 damagingEntity 时只增加 hits；160 个长中文 key 只列出 149 个，末项被误判不存在。

- [x] 覆盖本人、他人、非玩家、缺失来源，检查 hits、filtered、成功、失败和实际副作用；beforeEvents 仍同步取消且不影响旁人。
- [x] 超出列表预算的末项可直接删除；同名其他玩家订阅不变，重复取消为 NOT_FOUND，未授权零请求。
- [x] 取消不预查注册表；过滤计数可由模型查看且不泄漏触发者私有信息。

### T08 · 保留查询截断语义，按真实派发安排清理

P2 · §2 列表截断、§3 本地拒绝。size=3、truncated=true、entries=[] 变成 size=0；本地 SAPI_TYPE_ERROR 后仍发送 eval_cleanup。

- [x] 完全空、部分返回、条目为空但被截断、调度被挤出四种结果可区分；工具与进度层不推断已停用。
- [x] 类型错误、检查器不可用、账本拒绝且本轮未下发时，执行与收尾均零桥调用。
- [x] 临时执行与订阅混合、超时、取消和结果未知保留必要清理；收尾不清除长期 schedule。

### T10 · 让精简白名单下的 Skill 对应实际可用工具

P2 · §3 Skill 目录与公共接口。read_skill 分别配 execute_js、run_workspace、export_workspace 时对应目录为空；单开 workspace_status 却可能提示调用 read_skill。

- [x] 三组最小白名单分别能读到对应正文；禁用 read_skill 时不提示调用，非管理员和未绑定工作区不会看到越权指导。
- [x] Skill 不再要求模型调用 eval_registry 或工作区 ctx.cmd；按目标选择 list_js_subscriptions 或 list_js_deployments，截断时不鼓励盲目重放。
- [x] 仅允许状态查询、仅允许导出或禁止持久化时，不新增模型工具或绕过原开关。

以上各项以可重复的离线证据验收。客户端行为由 [双玩家实机、重载与独立双包验收](../../../12-19-script-world-acceptance/prd.md) 确认。
