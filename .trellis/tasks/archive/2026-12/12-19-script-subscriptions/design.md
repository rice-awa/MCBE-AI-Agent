# 个人订阅、查询与工具提示：设计边界

遵循[父任务的跨层约定](../../../12-19-script-workspace-repair/design.md)。若实际入口已变化，按函数职责重新定位，保留基线证据。

## T07 · 按信号识别个人事件并精确取消订阅

**基线入口（b5df508）**

- [MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/subscriptions.ts:359,449](../../../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/subscriptions.ts#L359)
- [services/gateway/dynamic_code.py:950](../../../../../services/gateway/dynamic_code.py#L950)
- [MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/index.ts:25](../../../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/index.ts#L25)

1. 按信号与项目锁定的声明选择可信触发玩家，不能把受害者或任意有 name 的实体当作触发者。owner_only 无法确认身份时拒绝派发；世界规则仍由脚本限定。
2. Host 校验管理员并从显式 player_name 构造 owner，仅发送一次 owner + key 的精确取消。根据 removed 判定结果，缺失不能误退休新实例。

**回退**：信号身份不能证明时继续过滤，不能退回全员派发。

## T08 · 保留查询截断语义，按真实派发安排清理

**基线入口（b5df508）**

- [MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/index.ts:25](../../../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/index.ts#L25)
- [services/gateway/dynamic_code.py:245,544,669,1050](../../../../../services/gateway/dynamic_code.py#L245)
- [services/agent/application.py:923](../../../../../services/agent/application.py#L923)
- [services/agent/progress/guard.py:90](../../../../../services/agent/progress/guard.py#L90)

1. 区分本次返回数、可信的本人总量和是否截断；不泄漏世界总数或其他玩家详情。缺项不作为停止或重放证据，保留定向补查。
2. 在本地准入及账本登记成功、实际派发前登记临时清理。按轮次归并；后续预检拒绝不能抹去该轮先前已发的清理责任。

**回退**：保留原有清理超时和未知语义；不以缺少回执推断未发送。

## T10 · 让精简白名单下的 Skill 对应实际可用工具

**基线入口（b5df508）**

- [services/agent/skills.py:74,110](../../../../../services/agent/skills.py#L74)
- [services/agent/application.py:534,583](../../../../../services/agent/application.py#L534)
- [skills/dynamic-js/SKILL.md:125](../../../../../skills/dynamic-js/SKILL.md#L125)
- [skills/script-workspace/SKILL.md:19,59](../../../../../skills/script-workspace/SKILL.md#L19)
- [skills/addon-export/SKILL.md:1](../../../../../skills/addon-export/SKILL.md#L1)

1. 以本轮最终工具可用性决定目录和正文资格。保留管理员、世界绑定、功能开关和 read_skill 门禁；展示指导不授予任何新权限。
2. 按临时订阅/跨轮调度与世界部署区分公开查询入口，缺少查询工具时说明无法核实。工作区 @minecraft/agent 只描述公开调度能力；区分普通动态 JS 的命令能力。

**回退**：指导与能力不一致时隐藏不可用入口，不为示例新增工具。
