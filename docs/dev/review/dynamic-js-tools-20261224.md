# 动态 JS 工具审查：先减少无效选择，再压缩调用链

2026-12-24 · `dev@d87b3dc` · 只读审查，以下建议尚未实施。

**保留 8 个公开工具。** 对普通玩家，最有用的简化是让模型看不到无权调用的工具；对管理员，最重要的是分清个人调度和世界部署。建议先修下面前三项，再据评测决定是否缩短 Skill。

## 1. 普通玩家的模型仍收到全部动态 JS 工具

按 `tests/test_agent_prompts.py:229` 的夹具，用临时目录、`FunctionModel` 和同一个 `AgentApplication` 分别提交「你好」。`dev_mode=false`，仅 Alice 为管理员，动态 JS 开启，工作区、MCP 关闭，默认工具名单。首个请求的 `info.function_tools` 和指令如下：

| 玩家 | 工具总数 | 动态 JS | Skill 目录 |
|---|---:|---:|---|
| Alice | 17 | 8 | 有 |
| Bob | 17 | 8 | 无 |

`services/agent/application.py:160,245,563–600` 中未绑定工作区的管理员和普通玩家共用 `_chat_tools`，只剔除工作区工具；Skill 则按权限过滤。`services/gateway/dynamic_code.py:1003` 仍会拒绝非管理员，问题在模型选择而非越权执行。8 项 `[工具名, 描述, 参数 schema]` 用紧凑 UTF-8 JSON 逐项序列化共 6,918 字节，不等同于供应商请求大小或 token 数。

**优先改动**：用实际权限与已启用工具的交集生成本轮工具清单、Skill 目录和可读正文。普通玩家移除动态 JS；没有任何可读 Skill 时隐藏 `read_skill`（同步调整目前允许调用后返回空列表的测试）。按权限复用稳定的工具集合，不依玩家措辞逐请求变动。保留 Gateway 鉴权及拒绝审计。管理员未绑定工作区仍可使用原有 JS 工具。

## 2. 同一个 deployment_id 有两套规则，停错目标的后果不同

- `services/agent/tools/dynamic_js.py:183–219` 的事件部署 ID 在实际 schema 中只有 `string` 和稳定 ID 说明。Host 在 `services/gateway/dynamic_code.py:702` 只检查非空和长度；Addon `scripts/bridge/capabilities/eval/deployments.ts:70,380` 限制为 `[A-Za-z0-9_-]{1,128}`。例如 `烟花` 可作个人调度名，但用作世界事件 ID 会到远端才失败。工作区在 `services/agent/tools/run_workspace.py:86–110` 已区分两种规则。
- 停用和删除都默认 `world`。Addon `scripts/bridge/capabilities/eval/index.ts:142–152` 对 `schedule` 都调用 `stopSchedule`，对 `world` 分别停用与删除。若两边都有 `ball`，想停本人调度却漏传 `target` 会操作世界部署。`tests/test_dynamic_js_tools.py:207` 固定了现有默认值。

**建议**：Python 共用按作用域区分的 ID 校验，参数说明直接给出世界 ID 格式和例子，非法输入本地返回可纠正的原因。保留 Addon 在恢复和写入时的独立检查。明确世界事件和工作区共享 ID 空间、异类不能覆盖。模型停用和删除时显式传 `target`，保留现有调用默认值；回执把作用域和 ID 放在一起。只有来源不明才查列表，同名且意图不明先问玩家，禁止尝试另一作用域兜底。

## 3. 进度记录丢失了后续核对所需的目标

离线调用 `services/agent/progress/guard.py:35` 的 `_intent`：

| 输入 | 实际记录的 target | 后果 |
|---|---|---|
| `subscribe_js` 或 `unsubscribe_js`，`key="join"` | 空串 | 读取的是不存在的 `subscription_id`，未决操作看不出订阅键 |
| `disable_js_deployment`，两种 target，ID 均为 `foo` | 均为 `foo` | 进度视图无法区分个人和世界 |
| `execute_js`，ID 为 `a  b`（两个空格） | `a b` | 展示摘要折叠空格，`_observe:97` 却拿它与原 ID 精确比较，可能无法确认已运行 |

`progress/store.py:27` 的摘要还会脱敏、截断。保留脱敏展示，另记作用域；订阅读 `key`。核对时使用稳定执行关联，不依赖展示文本，也不能只靠同名 ID。可在同一受信范围内对两端规范化 ID 做不可逆匹配，保留玩家、轮次、执行 ID 和成功 tick 条件。扩展 `tests/test_progress.py::test_unknown_schedule_requires_matching_evidence`，覆盖双空格、同名异作用域和旧轮迟到；旧数据缺证据时保持未知，不自动重放。

## 4. 哪些重复值得删

| 位置 | 判断与建议 |
|---|---|
| `tools/manager.py:77,104`、`skills.py:74` | 8 个名字分别用于注册、开关、Skill 入口。用同一组函数生成注册顺序和名称集，Skill 引用该集合；不把进度读写分类也当作权限。 |
| `application.py:584–600`、`skills.py:84–123` | 已得到 `run_skills`，生成目录又调用 `available_model_skills` 渲染一次正文。目录复用已筛选的名称；菜单无需再次生成正文。 |
| `progress/guard.py:156–169`、`tools/run_workspace.py:192–219` | 有进度、非 `check_only` 时先编译才校验生命周期和持久权限。错误参数可能先得到编译错误。将纯参数与权限校验前移到预检前，复用已校验计划。正常执行已复用 `WorkspaceCode`，不是重复编译；保留无进度和只检查路径。 |
| `tools/dynamic_js.py:234–264`、`gateway/dynamic_code.py:801–875` | 停用和删除包装相似，但网关已共用 `_deployment_action`。只提取相同校验，不合并公开动作。临时订阅按玩家过滤并自动清理，持久事件不自动过滤，不能互换。 |
| `dynamic_js/public.py`、`agent_core.py:90–150` | 即时回执与跨轮历史的可见范围不同，保留历史白名单。相同且仍授权的 Skill 正文可进入后续上下文；重复读取时才有重复成本。先测再决定是否按主题读取，保留完整读取入口和撤权清理。 |

## 5. 模型应怎样少走弯路

把以下分流信息放在相关工具的首句与参数说明，长示例留在 Skill，避免再把整张表塞进系统提示。

| 玩家意图 | 首选调用 | 什么时候才追加调用 |
|---|---|---|
| 看背包、准星方块 | `get_inventory_snapshot`、`get_look_block` | 已有快照能回答就结束，不先读 JS 指南 |
| 一次性自定义计算 | `execute_js`，不带 ID，直接返回可核验值 | 仅缺影响实现的 API 信息时查文档 |
| 本轮可触发的监听 | `subscribe_js(key=…)` | 本轮核验，提前解除用 `unsubscribe_js(key=…)` |
| 回复后每隔一段时间执行 | `execute_js` + 稳定 ID + `ctx.every` | 需要证明首拍时查 `list_js_subscriptions`；停止用 `disable_js_deployment(target="schedule", …)` |
| 玩家稍后触发的世界事件 | `put_js_deployment(purpose="gameplay", …)` | `ready` 只报已登记；玩家反馈无效先 `list_js_deployments`，比同版本触发和失败计数，不直接重发 |
| 已有多文件工程，重开世界仍运行 | 读现有工程；具备权限后 `run_workspace(lifecycle="persistent", deployment_id=…)` | 执行自带预检，不固定串联 `check_only`；只需检查时才单独检查 |

回执未知先按原作用域核对，截断列表缺项不证明已停止。`purpose="diagnostic"` 仍须拒绝持久化，不允许改标重试。不能靠一律少查一次来换取更低调用数。

**验收建议**：固定上述六类输入，再加普通玩家、只开列表、同名停用、非法世界 ID、未知回执、截断列表。离线断言工具可见性、桥请求数、错误前编译次数、终态与回执关联；错误作用域写入、无权桥请求和未知后自动重放均须为零。若另行授权真实模型对照，同一模型和配置、同一批改写问法对比首个业务工具正确率、首调参数有效率、每个成功任务的调用数中位数及 P95、误报效果次数。`FunctionModel` 只能验证契约，不能证明真实模型准确率提升。

## 离线回归

`.venv/bin/python -m pytest -q tests/test_{dynamic_js_tools,dynamic_js_gateway,tool_manager,skills,agent_prompts,progress}.py`：218 项通过。上面的工具可见性和 `_intent` 反例来自额外离线探针。未实机验证。
