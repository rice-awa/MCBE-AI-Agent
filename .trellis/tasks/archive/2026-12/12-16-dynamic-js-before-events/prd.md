# 补齐动态 JS 的 beforeEvents 订阅与生命周期管理

## 目标

管理员能在动作发生前阻止它，例如只禁止指定玩家破坏保护区方块。本轮验证用 `subscribe_js`，需要回复后仍生效、世界重载后恢复的规则用 `put_js_deployment`。停用后既要立即停止拦截，也要释放引擎监听器。

## 现状和要求

- **R1 信号准入。** Host（`services/agent/dynamic_js/guards.py:182`）、预检（`services/agent/preflight/checker.cjs:30`）和 Addon（`eval/subscriptions.ts:85`）均拒绝 before 信号。两种订阅入口要接受目标版本存在的 `world.beforeEvents.*`，保留两类 after 信号及原有管理员门禁、限额、审计。未知成员、非法路径、`system.beforeEvents.*` 必须明确拒绝。
- **R2 时序和范围。** 可取消的事件必须能在当前回调内同步取消。修改世界的动作由脚本延后执行，不自动延迟整个回调。个人订阅只交付能识别为当前玩家的事件，世界部署由脚本自行限定范围。失败必须可诊断，不中断后续派发。
- **R3 清理与恢复。** `eval/native.ts:67-96,183` 已代理原生 before 事件。高优先级缺陷：`eval/timers.ts:42-46` 先删除记录再吞掉解绑错误。离线模拟受限阶段自解绑后，第二次派发不再执行业务，但引擎仍有 1 个监听。修复此问题并覆盖根订阅、原生监听和派生任务；沿用各入口的临时、跨轮和持久化边界。
- **R4 可用性。** 工具说明、Skill 和指南明确区分事件取消、延后写世界、退订及实际生效时长。Addon 路径中的 `eval/` 指 `MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/`。

## Acceptance Criteria

- [x] R1：两入口均可注册 `world.beforeEvents.playerBreakBlock` 和 `itemUse`，预检识别真实事件字段；错误字段、未知事件和系统 before 有针对性的诊断，Host 拒绝时不下发。原 after 订阅回归通过。
- [x] R2：同世界 Alice 的临时监听可同步取消自己的操作，不拦截 Bob 或身份不明的事件。世界规则可按脚本筛选目标；延后工作不在受限阶段执行，错误可查询。
- [x] R3：自解绑立即失效，离开受限阶段后原生监听数回到基线；重复解绑、替换、取消和清理交错不误删新版。持续解绑失败可观察，不无限重试。
- [x] R3：轮次结束、玩家离开、Host 断线、停用、删除及重载按各入口约定清理；失败换版保留旧版，启用的世界规则重载后仅一份，禁用或删除的不复活。
- [x] R4：两入口说明、Skill、指南与示例一致，示例通过实际 guards 和 SAPI 预检；相邻 Python / Addon 测试和 Addon 构建通过。
- [ ] R2/R3 实机：双玩家验证同步取消、延后操作、停用及重载恢复。未实机验证，需接入真实 MCBE 世界。

## 范围外

不新增启动期注册机制，不为 `system.beforeEvents.startup/shutdown` 提供声明式部署，不额外封禁已有原生 JS 能力。不改变跨轮调度的离线保留策略，不让它自动持久化；不改 SDK、线协议或存储格式。

**后续校准**：此路径与恢复共用清理逻辑，离线回归检查没有替代双玩家实机验收。 见[12-17 离线复核](../../../12-17-script-reliability-fixes/evidence.md)。以上历史勾选保留当时语境，未实机项保持开放。
