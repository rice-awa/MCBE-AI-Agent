# A · 数据来源与展示优先级

## 复用现有证据

本机 pnpm store 的 `@deepseek-ai/dsh` 0.2.2-rc.1 中，`dsh-experimental-session-inspector` 提供原始数据与对话分组、Node/Turn/Step 关联和分片子行；`dsh-session-projection` 按已提交事件派生状态，`dsh-session-persistence-jsonl`、`dsh-session-telemetry-otel`、`dsh-session-stats` 分担持久化、遥测、统计。借鉴视图分离，不引入其依赖、日志上传或第二套事件库。逐请求差异是本项目需求。

| 证据 | 使用位置 | 不可替代的边界 |
| --- | --- | --- |
| `chat` span 的 `gen_ai.input.messages`、`gen_ai.system_instructions`、`gen_ai.tool.definitions` | 本次模型请求详情 | 首先用离线捕获逐项核对仪表化的覆盖范围；只称框架观测输入，不声称是 HTTP 原文或服务端已读取 |
| `budgets._model_content`、`dynamic_js/public.py` 及最终 ToolReturnPart | 工具处理后的候选结果 | 未见后续输入时只能标「已生成，未确认送入模型」；后续多次出现按所选请求展示 |
| `execute_tool` span、步骤事件、阶段计时 | 原始执行详情 | 不覆盖模型结果；原始也须脱敏。工具总耗时与子阶段口径分列，不累加重叠时段 |
| `agent_core` 历史、整轮 `input_messages_json` | 历史与旧轨迹 | 不重放今天的精简逻辑还原昨天的输入 |

`tools/audit/trajectory.py` 当前取 span 参数与结果覆盖 entry。拆分为调用参数、模型结果及来源、内部执行详情，保留已有 API 字段语义并同步 `server.py` 与 web 类型。以请求 ID 和工具调用 ID 配对，模型请求另以 trace/span 标识并按实际时间排序；并行按 ID，重试按尝试区分，辅助压缩请求单列。含糊时明确未关联，不能按工具名猜。流式未完成与真正缺失分开。先核对 `span_mapping.py`、`store.py` 截断和脱敏；只有证据缺口才补采集，沿用审计开关和容量限制。详情按需读取，避免列表返回整轮所有重复上下文。

## 回执边界与交互

- `services/agent/tools/workspace.py` 去掉「不要等待，先做只读工作或说明情况。」及租约倒计时建议；B 落地后不再保留手动锁成功消息。`FILE_CHANGED` 保留相对路径。
- schedule 保留 `deployment_id`、lifecycle、执行阶段和必要的状态；列表保留计数、截断、故障；去掉「请用 list…核对」「它不是世界持久部署」等固定说明。持久部署保留保存、注册、触发的事实差异。诊断保留文件、行列、错误码、具体原因、真实类型和预期类型（可得时）。保留 unknown、可能有副作用及关联取消所需 ID。
- 默认时间线的工具卡按参数、模型结果、折叠执行详情排列。内部事件分列预检、编译、排队、执行、往返、传输估算、冲突、取消、重试、超时和可用 ID。样本 `355758fb` 往返 884.19 ms、排队 1 ms、执行 0 ms、传输估算 883.19 ms；0 不等于缺失。
- 差异只比较同一轮相邻模型请求的已观测内容，按角色、part 顺序及调用 ID 对齐；截断不能显示为删除。提醒保持独立，补充只在实际送达时出现。旧版可退回原时间线，不迁移改写历史。
