# 动态 JS 复审：合并 #52 后，哪些问题还值得修

**建议先修两件事：让通过工作区预检的工程能在导出后独立构建；让管理员在停用失败时知道旧脚本仍在运行。** 前者会直接交付无法构建的工程，后者会让玩家误判世界状态。其余问题按触发条件处理，不建议为此重写 Gateway 或增加常驻检查。

审查对象：`dev` / `f292dd6dcc58c166c8bb09a5d7e3d101594a63cb`（2026-12-19，PR #52）。以第一父提交 `d9a77d9` 为基线，核对合并差异、[上次审查](dynamic-js-workspace-review-20261219.md)和[本次验收条件](../../../.trellis/tasks/12-19-script-workspace-repair/prd.md)。当前 HEAD 就是该合并提交。下文区分新回归、修复未覆盖的路径与既有问题。

## 上次的六项 P1，现在怎样了

| 上次问题 | 本次复核 |
| --- | --- |
| P1-1 旧包、缺源码 | 单改 JS / JSON、切换同名依赖、移走原工程后的样例构建已通过。显式导入 `.ts` 仍失败，见 R1。 |
| P1-2 满额后停不下来 | 新发布已预留停用空间，混合部署 24,576 B 边界测试通过；旧存档的失败原因未传到工具，见 R2。 |
| P1-3 清理抛错、旧超时回调误停新版 | 首次 `clearRun` 失败后可再次执行，旧回调重放不再取消已发布实例。保留当前做法。 |
| P1-4 迟到停用回执误伤新版 | 停用、删除和同 ID 重建的乱序测试通过；旧回执按原执行 ID 核销。 |
| P1-5 同名请求误获写权限 | 实际文件工具已校验请求和租约；导出续租、强制失效、取消与保留借用租约的测试通过。 |
| P1-6 同秒清理删掉本次产物 | 逆序 ID 与不同保留数量的测试通过。另一条退出快照时误报失败的路径见 S1。 |

## Spec｜影响功能和交付的发现

### R1 · P1 · 预检通过、两种导出都成功，dev 工程却无法构建

**T01 未覆盖的既有差异，真实构建复现。** 在同目录放两个文件：

```ts
// helper.ts
export const x = 42;
// main.ts
import { x } from "./helper.ts";
console.log(x);
```

`run_workspace(check_only=true)` 返回 `checked`，runtime 和 dev 导出均成功，dev 无警告。在导出目录复用 Addon 的本地依赖运行 `npm run build`，退出码 1：`scripts/src/main.ts(1,17): error TS5097`。失败发生在 TypeScript 检查阶段，源码并未漏拷。

[工作区预检](../../../services/agent/preflight/compiler.cjs#L33)允许显式 TS 扩展名；[dev 工程生成器](../../../services/agent/export/dev_project.py#L176)没有同步该选项，而[模板构建](../../../config/templates/addon/dev/just.config.ts#L46)先检查类型再打包。

**最小修复：** 模板已有 `noEmit: true`，在生成的配置中补齐 `allowImportingTsExtensions: true`。扩展[独立构建用例](../../../tests/test_export_inputs.py#L44)，要求移走原工作区后构建成功并核对产物。无需给每次导出强制增加一次完整构建。

### R2 · P1 · 旧存档停用失败，管理员看不到“仍在运行”

**T02 只修到了 Addon。** 旧存档已占满 24 KiB 时，停用要把状态写回；写不下就不能释放原监听或任务。[Addon](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts#L226)返回字符串 `error`，明确说明任务仍在运行并提示释放空间。[Host 解析器](../../../services/gateway/agent_gateway.py#L71)只读对象的 `error.message`，随后[传输层](../../../services/gateway/dynamic_transport.py#L413)又从结果数据中移除了 `error`。

用 Addon 这一实际信封通过 FakeBridge 调用停用：工具保留了 `STORAGE_BUDGET_EXCEEDED`，但消息只有“附加包拒绝了动态 JS 请求。” 当前没有误报停用成功，缺的是决定下一步的说明。

**最小修复：** 只在停用操作命中该原因时给出固定提示：“未能保存停用状态，原先运行的任务仍在运行。请先确认并删除不再需要的部署，释放空间后再停用。”用同一份回执验证 Addon 和 Host；不要自动删部署，也不要无条件透传底层异常。

### R3 · P2 · 个人拾取监听注册成功，本人拾取也被过滤

**T07 来源映射遗漏。** `world.beforeEvents.entityItemPickup` 的拾取者是 `entity`，不是 `item`。按项目锁定的 `@minecraft/server 2.8.0` 声明和[分派逻辑](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/subscriptions.ts#L95)核对：当前分支没有读取这个字段。

用 `__ev.cancel = true` 通过 Host 预检，调用真实 Addon 注册和回调函数，模拟同一玩家触发：

| 个人信号 | 注册 | hits / filtered / successes | 回调返回时 cancel |
| --- | --- | --- | --- |
| `entityItemPickup` | 成功 | 1 / 1 / 0 | false |
| `playerBreakBlock`（对照） | 成功 | 1 / 0 / 1 | true |

**最小修复：** 该拾取信号单独从 `entity` 取玩家，沿用已有玩家类型判断。补本人、旁人和非玩家三例。不要全局回退到任意 `entity`，否则受害者等非触发者也可能被认作操作者。

### R4 · P2 · 截断提示只活一轮，下一轮看到的是空列表

**T08 跨轮遗漏。** [即时查询](../../../services/gateway/dynamic_code.py#L953)已保留总数与截断标记，但[历史清洗](../../../services/agent/agent_core.py#L94)调用的[公开投影](../../../services/agent/dynamic_js/public.py#L67)只保留 `size` 和两组明细。

实测将“订阅数 0、调度数 1、调度明细被截断”和“订阅数与调度数都为 0”分别送入 `list_history`，两份结果的 `data` 完全相同：`{"size":0,"entries":[],"schedules":[]}`。下一轮模型无法从历史判断是否需要再查。未观察到宿主自动重放。

**最小修复：** 公开字段增加 `schedule_size`、`truncated`，保留原有私有字段过滤。跨轮测试同时断言两种结果可区分、实例 ID 和故障正文仍不可见。

### R5 · P2 · 带首尾空格的调度 ID 会让成功注册变成未知

**既有问题，限 `execute_js`。** [短脚本工具](../../../services/agent/tools/dynamic_js.py#L66)原样传 ID，[Addon](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/execute.ts#L186)去空格后注册，[Host 账本](../../../services/agent/script_feedback.py#L128)仍按原串匹配。用 `" 计时 "` 发起请求，FakeBridge 按 Addon 行为回传 `"计时"`，执行 ID 保持一致，工具返回 `unknown / UNCORRELATED_RUNTIME`。问题是首尾空格，不是中文。

**最小修复：** 和 `run_workspace` 一样，在登记与派发之前统一去掉首尾空格，仍拒绝纯空白。用同一个中文 ID 验证注册、列表、停用，别放宽实例匹配。

## Standards｜会改变实际操作结果的规范偏差

### S1 · P2 · 发布后清理快照失败，却提示“导出未开始”

**本次合并扩大了异常捕获范围。** [发布点](../../../services/agent/export/service.py#L536)已经执行 `staging.rename(final)`，退出[快照上下文](../../../services/agent/workspace_io.py#L44)时如果出现 `OSError`，仍会进入[创建失败分支](../../../services/agent/export/service.py#L315)。这与[外部状态处理约定](../../../.trellis/spec/backend/error-handling.md#L37)不符。

故障注入只让快照退出时报错：新目录中已有两份 manifest，工具却返回 `ok=false` 并建议重试。正常清理不受影响。**修复：** 区分创建和退出阶段；已发布则保留路径与原结果，清理失败另记警告。追加退出时报错的测试即可，无需引入事务系统。

### S2 · P2 · 取消不存在的订阅，进度把已收到的回执记为“未发送”

**本次改为直接取消后的新偏差。** 对同一 key 再取消一次，[Addon](../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/subscriptions.ts#L485)正常返回 `removed:false`。[Gateway](../../../services/gateway/dynamic_code.py#L895)新建 `NOT_FOUND` 结果时没有保留远端回执标志；实测[进度分类](../../../services/agent/progress/guard.py#L44)得到 `not_sent`。此前本地预查未命中时确实没有发送取消请求，现在已经发出一次。

**最小修复：** 保留工具的 `NOT_FOUND`，同时传递 `remote_receipt:true`，按既有规则记为远端失败。验证重复取消只发一次 `eval_unsubscribe`、未授权仍零请求。不要恢复全量预查。

## 防御设计：保留什么，哪些先不做

| 判断 | 理由 |
| --- | --- |
| **保留**执行 ID、UNKNOWN、停用空间预留、超时回调失效、发布前验租 | 都有真实失败路径或可重放的乱序、边界反例；删掉会误停新版、留下活动任务或错误发布。 |
| **不恢复**取消前全量查询，不给每次发布加事后轮询 | 列表可能截断，额外查询也不能保证查询与删除之间状态不变。直接操作并消费准确回执更可靠。 |
| **不因人工错包重做传输层** | FakeBridge 能构造“另一个 ID 却返回成功”，但未发现匹配版本 Addon 正常生成该回执的路径。可在改动相邻解析时补断言，不列为线上故障。 |
| **不扩建账本或增加常驻清扫** | 人工填满 512 条未退休记录能触发上限，但未证明正常负载会积累到该状态。先看实际拒绝频率和记录来源。 |
| **顺手修文案，不阻塞交付** | 禁用 `read_skill` 时，FunctionModel 实测工具列表已移除它，[execute_js 描述](../../../services/agent/tools/dynamic_js.py#L42)仍推荐调用。删掉静态推荐即可；无需为每种白名单生成一套工具。审计缺省值与规范文字的差异也不值得单独重构。 |

## 验证范围

- Python：`.venv/bin/python -m pytest -q tests/test_{dynamic_js,workspace,export,script,preflight}*.py tests/test_agent_{budget,prompts,minimal}.py tests/test_skills.py tests/test_mcp_wiring.py --tb=short`，**539 通过**。
- Addon 目录：`node_modules/.bin/vitest run tests/bridge/eval-*.test.ts tests/bridge/script-replay.test.ts`，**8 个文件，184 通过**。
- 上述数字只统计已有测试。正文反例来自独立临时工程、真实 esbuild 0.27.7、离线 FunctionModel、模拟桥回执及 Addon 回调；未把它们算进通过数。
- **未实机验证**：[T12 验收表](../../../.trellis/tasks/12-19-script-world-acceptance/evidence.md)中的双玩家行为、世界重载、独立包导入和发布 smoke 仍待授权测试世界验证。

**结论：** Spec 5 项，最影响交付的是 dev 工程构建失败；Standards 2 项，最容易诱发错误重试的是已发布却报告未开始。
