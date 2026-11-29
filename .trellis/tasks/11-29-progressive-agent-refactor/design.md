# 设计：协议、应用与 Agent 各自拥有状态

[完整调研与分阶段设计](../../../docs/review/2026-11-29-progressive-refactor-plan.md)包含当前路径、SDK 接入表、依赖断点和旧代码处置清单。本文件记录各模块需要共同遵守的接口与切换约束。

## 数据流与接口

```text
原生聊天 / DDUI ←→ MCBEWS/2 Gateway ←→ AgentApplication
本地 CLI / 测试                  ←→ AgentApplication
AgentApplication ←→ Agent 执行 → 玩家绑定的世界能力 → SDK / 假世界
```

- **Gateway** 管连接和登录、接收实际事件中的 `sender` / `player_name`，验证当前玩家对会话和审批的归属；负责 SDK 路由、交付和分片，不在钩子里长时间等待模型或人工审批。产品 Addon 消费连接级下行流，即使 DDUI 面板关闭也要继续；断线重绑，不重放旧请求。
- **应用模块** 立即返回接单、繁忙或拒绝。它持有历史、同玩家串行、待审批和取消状态，并产生类型化增量和唯一终态；历史 revision 不替代清空、切换或恢复使用的失效 epoch。稳定 `run_id` 表示同一逻辑运行，恢复使用新 `attempt_id`，最终审批决定与成功接手续跑必须关联。
- **Agent 执行** 接受玩家/对话、模型配置及必要的玩家绑定能力，不接 SDK 对象或 DDUI DTO。先让 LegacyAdapter 走同一应用接口，再换成 Pydantic AI Core 的 `Agent.run_stream_events()`；早到文本或工具事件不等同成功。首版只提供 `get_player_snapshot`，由宿主绑定本人，不向模型暴露可选玩家参数。

## 提示与观测

稳定行为用短 `instructions`，玩家输入、历史与世界观察作为数据，模型只见本轮实际启用工具的一份 schema 说明。试验用确定性模型测试循环，再用固定模型和玩家用例评估工具选择；有证据后才考虑引入单项 Pydantic AI Harness 能力。

在入口集中配置 Logfire 原生 instrumentation，只补队列等待、审批、结构化业务失败与下行等缺失信号。用 `run_id` 跨 attempt 关联，不发送玩家实名、正文、工具原始数据或凭据；审批状态和可否重试由应用记录决定。新路径可用且脱敏检查通过后，再移除旧 writer、诊断命令与 `web/trace/`。

## 兼容和回退

协议阶段不改存档 schema、DDUI 数据键或产品 Addon UUID。发布固定 Host、wheel、TS SDK 源与 Addon 的配套版本；失败时回退 Host、SDK 和 Addon 整套工件。Core 切换前验证旧档继续对话，如需新格式要使用独立路径或版本，不能覆盖原档。待审批项在进程或协议切换时明确过期，不自动重放。
