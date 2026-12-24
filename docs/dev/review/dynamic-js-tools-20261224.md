# 动态 JS 工具复审：先防止停错部署，再减少无效调用

2026-12-24 初审 · 2026-12-25 复审 · `dev@d87b3dc` · 以下是建议，尚未改动运行代码。

**保留 8 个公开工具。** 先修停用和删除的默认目标，再过滤无权工具、把必然失败的请求挡在编译前。进度记录只修已复现的错漏。现有提示词和 Skill 已说明临时监听、个人调度与世界部署的区别，无需再加一张路由表。

## 1. 停用、删除：模型必须明确指定目标

个人调度和世界部署可以都叫 `ball`。[停用和删除工具](../../../services/agent/tools/dynamic_js.py)允许省略 `target`。用模拟桥调用 `disable_js_deployment(deployment_id="ball")`，实际发出的是 `eval_deployment_disable(target="world")`。即使玩家想停自己的调度，漏一个参数就可能停掉全世界的玩法。

让**模型调用**显式选择 `schedule`（本人调度）或 `world`（世界事件或持久工程）。已知来源直接操作；确实分不清时问玩家，不固定先查两张列表，也不在失败后换目标重试。保留现有 Python 调用省略 `target` 时的 `world` 默认值。

**验收**：在[现有默认值测试](../../../tests/test_dynamic_js_tools.py)之外，走模型工具入口验证：漏传不发桥请求，显式传入只操作指定目标。只改描述、实际仍能漏传，不算修好。

## 2. 向普通玩家的模型隐藏 9 个不可用工具

用[聊天测试夹具](../../../tests/test_agent_prompts.py)和 `FunctionModel`，让 Alice（管理员）和 Bob（普通玩家）分别发送「你好」。关闭工作区和 MCP，使用默认工具名单，检查首个请求的 `info.function_tools`：

| 动态 JS | 玩家 | 当前工具数 | 建议工具数 |
|---|---|---:|---:|
| 开 | Alice | 17 | 17 |
| 开 | Bob | 17 | 8 |
| 关 | 两人各自 | 9 | 8 |

[AgentApplication](../../../services/agent/application.py) 让未绑定工作区的管理员和普通玩家共用 `_chat_tools`。Bob 收到 8 个会被网关拒绝的 JS 工具，外加没有指南可读的 `read_skill`。关闭动态 JS 后，两人都还有空的 `read_skill`。

**现在只做可见性过滤**：从已启用工具里按本轮现有权限筛选，目录和可读正文用同一份结果；没有可读指南就隐藏 `read_skill`。保留网关执行鉴权和拒绝审计。验收看模型实际收到的工具，尤其要覆盖管理员未绑定工作区、撤权后的下一轮。

以后接入类似 LuckPerms 的权限节点时，按操作判断权限。例如，同一个停用工具可以允许停本人调度、禁止停世界部署，不能只按工具名放行。现在不建新角色、权限缓存或节点配置。

## 3. 把确定的错误放在编译前返回

| 已复现的输入 | 当前路径 | 建议与验收 |
|---|---|---|
| `put_js_deployment(deployment_id="烟花", …)` | 模拟类型检查通过后，仍发出一次 `eval_deployment_put`；[Addon](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts) 拒绝该 ID | 在 [Host](../../../services/gateway/dynamic_code.py) 进入 `_publish` 前复用工作区的世界 ID 规则 `[A-Za-z0-9_-]{1,128}`，报错给出 `fireworks-1` 示例。类型检查和桥请求均为 0；个人调度仍可叫 `烟花`。 |
| `run_workspace(lifecycle="persistent")` 缺 ID，或带合法 ID 但持久化被禁用 | [ProgressGuard](../../../services/agent/progress/guard.py) 两种情况各调用一次编译器；模拟编译失败时都只得到 `COMPILE_FAILED` | 在预检前复用[工具已有校验](../../../services/agent/tools/run_workspace.py)，分别返回 `DEPLOYMENT_ID_REQUIRED`、`PERSISTENCE_DISABLED`。两种情况均不编译、不下发。 |

正常工作区执行已经复用编译产物。只需补测经过 `ProgressGuard` 的错误路径，无需编译缓存或额外的 `check_only` 调用。

## 4. 进度只修三处记录错误

在[进度记录](../../../services/agent/progress/guard.py)中复现了三个问题：

- 订阅和退订传 `key="join"`，记录却为空。直接读 `key`，不读不存在的 `subscription_id`。
- 停用 `schedule/foo` 和 `world/foo` 都只显示 `foo`。在进度里把作用域和 ID 一起显示。
- 个人调度 `a  b`（中间两个空格）被展示摘要压成 `a b`。即使原执行已有成功 tick，状态仍是 `unknown`。记录调度 ID 时只去掉首尾空白，保留内部空格。若脱敏改变了 ID，就不能用脱敏后的文字确认另一个调度。

沿用[现有回执测试](../../../tests/test_progress.py)对玩家、轮次、执行 ID、调度 ID 和运行状态的核对。补一个双空格正例和一个单空格反例即可，不另存 ID 指纹、不加新账本。证据不足仍为未知，不自动重放。

## 验证范围

初审离线回归 218 项通过：`.venv/bin/python -m pytest -q tests/test_{dynamic_js_tools,dynamic_js_gateway,tool_manager,skills,agent_prompts,progress}.py`。复审用临时目录、`FunctionModel`、模拟桥和模拟编译器复现上述现状。表中建议值是改动后的验收目标。未调用真实模型，未实机验证。
