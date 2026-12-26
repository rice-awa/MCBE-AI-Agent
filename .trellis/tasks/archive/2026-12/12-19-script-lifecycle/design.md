# 脚本执行、停用与回执：设计边界

遵循[父任务的跨层约定](../../../12-19-script-workspace-repair/design.md)。若实际入口已变化，按函数职责重新定位，保留基线证据。

## T02 · 满额存储仍能停用事件与工作区工程

**基线入口（b5df508）**

- [MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts:223,439,647,694](../../../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts#L223)
- [MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/workspaceDeployments.ts:110](../../../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/workspaceDeployments.ts#L110)

1. 按实际 UTF-8 序列化计算新写入和所有启用项可停用的上界。容量准入只约束新增、替换及启用，不阻断旧存档缩容操作。
2. 保留读回、回滚、未知状态、同 ID 版本复核和候选失效；容量拒绝不接管旧实例，不承诺撤销已发生的入口副作用。
3. 工作区新发布及恢复共用候选执行前检查，去掉同端同输入重复扫描；事件路径和 Host/Addon 双端检查不删。

**回退**：保留已有记录格式；预算不相容时拒绝新写入，不清空属性。

## T03 · 超时监视器失效与执行占用释放

**基线入口（b5df508）**

- [MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/execute.ts:254,359](../../../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/execute.ts#L254)
- [MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/workspaceDeployments.ts:159,209](../../../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/workspaceDeployments.ts#L159)
- [MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/release.ts:1](../../../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/release.ts#L1)

1. 先使监视器逻辑失效，再尽力解绑。每次回调在重排和取消前确认本次入口仍有效；区分入口结束与跨轮资源所有权。
2. 保证清理某一项抛错也释放本次 running、活动表和取消监听。复用现有释放机制，不加后台重试或新的常驻定时器。

**回退**：如共用实现改变计时，保留两端独立计时策略，只共享结束与解绑顺序。

## T04 · 按实例处理迟到停用和删除回执

**基线入口（b5df508）**

- [services/gateway/dynamic_code.py:900](../../../../../services/gateway/dynamic_code.py#L900)
- [services/agent/script_feedback.py:282](../../../../../services/agent/script_feedback.py#L282)
- [MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts:647](../../../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts#L647)
- [MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/index.ts:139](../../../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/index.ts#L139)

1. 优先采用 Addon 实际处理的执行或实例关联，结合世界、目标、部署 ID；玩家调度还要绑定 owner。不能只按可复用版本号匹配删除后重建的实例。
2. 若现有协议只能提供有限信息，最多处理发请求前确定的旧记录，并按现有定向查询复核；不猜测停止新版。保留 MCBEWS/2，SDK 契约不足单独提依赖。

**回退**：若涉及字段变化，Host 和 Addon 同批交付；证据不充分时不按同 ID 全量退休。
