# 执行计划、复现与验收

当前为实施/审查候选，逐项离线结果见 [evidence.md](evidence.md)；审查阶段在 `79b625a` 上的观察见 [research.md](research.md)，不能作为修复后的验收结果。要求编号见 [prd.md](prd.md)，处理边界与回执矩阵见 [design.md](design.md)。

## 0. 开始条件

- [x] 计划获确认后再启动任务。先看 `git status --short`、`git worktree list`、最新 `origin/dev` 与审查基线差异；从最新 dev 建 `fix/script-reliability`，优先隔离到已忽略的 worktree。确保任务文档在实施工作树可读，检查当前 Trellis 任务归属。
- [x] 检查 Python 环境、Addon 依赖、同版 SDK 与工作区预检环境。离线用 FunctionModel、FakeBridge、临时会话目录、测试专用世界属性；不请求真实付费模型、不使用私人工作区、不操作生产存档。
- [ ] 部分基线反例在独立检出回放，未逐批先红后改。原计划：每批先将下述反例放到相邻测试，确认在实施基线确实失败，记录观测值再改代码。若上游已修复，保留能够证明的测试和提交定位，不重复实现。

## 1. W1：先阻止停用工程执行

**复现位置**：`MCBE-AI-Agent-addon/tests/bridge/eval-workspace-deployments.test.ts`。复用文件内 `values`、`LOOP_CODE`、fake timers 和重载夹具。原用例只看资源数量，需用顶层属性写入证明是否进入 runner。

```ts
const code = 'world.setDynamicProperty("started", "yes");' + LOOP_CODE;
expect(await deployWorkspaceDeployment({ deployment_id: "project", code }))
  .toMatchObject({ ok: true });
expect(values.get("started")).toBe("yes"); // 正对照：入口确实执行过
expect(await setWorldDeploymentEnabled("project", false))
  .toMatchObject({ ok: true, enabled: false });
resetSubscriptionsForTests(); // 保留持久记录，丢弃运行时
values.delete("started");
await restoreWorldDeployments();
expect(vi.getTimerCount()).toBe(0);
expect(await listWorldDeployments()).toMatchObject({
  deployments: [{ enabled: false, status: "disabled" }],
});
expect(values.get("started")).toBeUndefined(); // 审查时实际为 "yes"
```

- [x] 让最后一条断言在修复前失败。另用递增计数验证启用版本重复恢复只进入一次；加 failed、删除及旧快照对照，检查监听和定时器。
- [x] 在 `restoreWorkspaceRecord` 执行用户入口前核实最新记录。保留候选激活及失败写回前的复核。用可控 Promise 阻塞前一个工程，停用快照中尚未启动的后一个工程，放行后断言后者没有顶层写入。
- [x] 入口已启动后再停用、删除或替换：检查操作能在屏障释放前完成；放行旧候选后，新版仍有效、旧版不再派发。复跑旧事件注册、受限解绑、写后读回不一致及回滚失败用例。

**批次出口**：记录“列表状态、顶层写入计数、活动监听、活动任务”四列。不可只依据 disabled 或零定时器核销 W1。

## 2. W2：纠正回执，防止错误重放

**复现位置**：`tests/test_dynamic_js_gateway.py` 的 FakeBridge、`tests/test_workspace_execution.py` 的工作区夹具和 `tests/test_progress.py`。至少一条链路使用真实 `ProgressGuard → run_workspace → DynamicCodeBinding → V2DynamicCodeGateway`，仅替换网络端。不要只在工具测试中预制一个已经正确的 Outcome。

- [x] 模拟 `{ok:false, reason:"EXECUTION_TIMEOUT", phase:"running", side_effects:"possible"}`，不带 ID 调用。基线状态 unknown，文案却声称不会写入世界；修复后保留风险与禁止盲重放说明，实际请求仅一次。
- [x] 带 ID 模拟 `{ok:true, phase:"completed"}` 且无 runtime/schedules，对照真实注册成功回执。无资源时不能声称新调度已登记；有资源时不能声称首拍或重载已验证。
- [x] Addon 用顶层“写测试属性后抛异常”产生真实 ENTRY_FAILED，捕获出站业务字段，再用相同形状驱动 Host。基线进度 not_sent，修复后必须能区分已运行与入口前拒绝。另测入口返回业务失败、入口超时、保存失败但旧值回读成功、存储无法确认。
- [x] 按设计矩阵同步 Addon、Gateway、工具原文和进度分类。核对新版本未保存时旧版继续运行，未知时不重放。同步受影响的工具说明、Skill、指南与开发规范，不改无关操作的历史状态。

## 3. F1 / F2：让真实通知触发一次处理

**夹具选择**：在 `tests/test_gateway_v2.py` 复用 HostGatewayServer 组装方式，在 `tests/test_script_feedback.py` 复用离线模型、`fault()` 和临时目录。使用真实注册的 HostBusiness 处理器与网关账本。先建立会话、可信世界、认证管理员 Alex 和原对话；样例故障为 `target=schedule, deployment_id=court, execution_id=e1, instance_id=i1, seq=1`。

- [x] 确认发布后从 `host.script.runtime_error` 入口投递。审查基线抛 TypeError、pending=1、唤醒=0。另将相同故障提前到发布回执之前，确认前不得投递，确认后必须唤醒。重复包、错误版本、被停用实例为反例。整链测试禁止手动调用 `app.notify_script_fault` 补上缺口。
- [x] 收敛到一个带类型的通知入口，覆盖 receive、confirm 和定向补查。两名玩家同时收错，一人正在补查不能抑制另一人的实时信号；检查没有递归补查和全连接重复唤醒。
- [x] 在 FunctionModel 的工具请求、最后一次请求、诊断流和玩家轮次收尾处设置事件屏障。分别注入首错，等对应信号处理后再放行。不要以固定 sleep 断言已经处理。
- [x] 修正忙碌、冷却、诊断结束和取消的复查标记。覆盖同请求多次发布、相同错误累计、不同原请求第二条故障、冷却中玩家抢先输入、队列满、#stop、断线和切换对话。检查任务结束后无遗留任务或旧代复活。

| 时机 | 模型输入与次数 | 原玩家请求 |
| --- | --- | --- |
| 工具返回后仍有自然请求 | 下一次实际请求仅新增一次故障，额外调用 0 | 正常收尾 |
| 最终回答生成中或收尾后 | 原请求结束后额外 1 次；无需玩家追问 | 终态 1 次、历史 1 轮 |
| 同一错误重复上报 | 更新次数，不追加诊断 | 不变 |
| 诊断中有新发布请求的首错 | 收尾再检查，按新请求自身额度决定 | 不挤占玩家输入 |
| #stop、撤权或连接失效 | 无旧任务自动重启，无越权文本 | 不改写此前成功结果 |

## 4. F3 / F4 / F5：验证最后一段文本和每一个接收者

- [x] **交付**：保留 Gateway 真实私聊交付器，只在发送边界抓取目标和文本。模型分别返回“球已停”、多句加无标点尾段、CJK/emoji 长文和仅终态有正文的结果。对照审查基线 `delivered=True, tellraw=[], buffer="球已停"`。断言目标只有 Alex、拼接后逐字相同、没有重复前缀或尾段；无额外广播、DDUI 流或 JSONL 轮次。
- [x] **失败**：模拟发送前切会话、撤权、连接消失和发送异常；对照审计开启/关闭。核对模型消费与发送结果分开，失败不误报成功，不重复调用模型，不记录未脱敏故障正文。
- [x] **重连**：在世界 A 的对话 C1 发布，断开旧连接，保留同一进程账本。用新连接登录，第一项操作为 `resume` C1，不调用 submit，不预填新连接的世界缓存。记录身份解析次数、补查请求、模型输入和私聊目标。审查基线恢复成功但前两项均为 0；修复后核实同世界才允许处理。对照世界 B、身份查询失败、另一玩家和 C2。
- [x] **列表**：Alex 在 C2 分别调用 `list_js_subscriptions` 与 `list_js_deployments`，不能看到 C1 的错误正文、私有定位或关联详情；恢复 C1 后正对照可查。不得连带隐藏原本允许查看的公共状态。
- [x] **预算**：主动模式开/关分别使用普通提醒预算 400 和 2048；复现约 357 tokens 普通提醒与约 107 tokens 故障并存。按项目估算核对实际模型输入，另测长消息、小窗口、上轮失败提醒、取消及预算不足。关闭时不能有主动调用，但下一次自然请求仍有首错。
- [x] **集成**：同版本重载后用新实例制造首错，Host 重连后直接 resume 原对话。一次补查、一次有效消费、一次完整私聊；同 ID 换版后注入旧实例晚到包，不能顶掉新版本或再发旧诊断。

## 5. W3 / C1：精简发布入口并核对旧用法

- [x] 扩展 `test_persistent_workspace_runs_through_progress_guard`：同时捕获进度 intent、实际 bridge params、发布记录、runtime。逐项核对执行 ID、部署 ID、实际编译产物和回执。新实例换 instance_id，不换原执行 ID；确认无进度模式也只分配一次，未知旧操作不能被新成功核销。
- [x] 移除工具和 Binding 的双层动态探测，更新 Protocol、正式 Gateway 和测试替身。有持久能力时只有一种下发形状；未绑定、未获授权及禁用时没有 execute 或伪造事件作为回退。
- [x] 对照 `ball`、`球场.v1`、空白、128/129 位、缺 ID 和非法组合。省略 lifecycle 与显式 schedule 的既有合法输入等价，persistent 保持专属限制；check_only 只预检。检查直接调用和通过 ProgressGuard 的行为一致。
- [x] 回读本次改动：删除只服务于测试替身的分支、失去消费者的通知状态和无依据的默认成功文案。保留管理员校验、世界身份、原子换版、未知写入保护和有界资源释放。

## 6. 离线检查与证据归档

按批次选择对应命令；最后针对同一集成候选补齐未覆盖项。以下为复核命令，初始报告的通过数量不是新测试数量要求。

```bash
# W1 / W2：在 Addon 目录内执行
(cd MCBE-AI-Agent-addon && pnpm test tests/bridge/eval-workspace-deployments.test.ts tests/bridge/eval-deployments.test.ts tests/bridge/eval-subscriptions.test.ts)

# W2 / W3 / C1
.venv/bin/python -m pytest -q tests/test_workspace_execution.py tests/test_dynamic_js_gateway.py \
  tests/test_dynamic_js_tools.py tests/test_progress.py tests/test_long_run_acceptance.py

# F1–F5
.venv/bin/python -m pytest -q tests/test_script_feedback.py tests/test_gateway_v2.py \
  tests/test_steering.py tests/test_reminders.py tests/test_agent_budget.py tests/test_compaction.py \
  tests/test_dynamic_js_config.py tests/test_workspace_tools.py tests/test_audit_api.py tests/test_audit_trajectory.py

# 共享路径回归、Addon 构建及协议校验
.venv/bin/python -m pytest -q tests/test_dynamic_js_guards.py tests/test_script_preflight.py \
  tests/test_agent_prompts.py tests/test_cli_config_validation.py
(cd MCBE-AI-Agent-addon && pnpm test && pnpm build)
git diff --check
```

- [x] 每项记录候选提交、测试名、修复前观测、修复后观测及尚未覆盖的条件。失败时附命令、关键错误和影响面；不要只写“测试通过”。
- [x] 对照 PRD 的五个原任务逐条核对原勾选。对已有反例的结论注明原条目、反例与本任务证据链接，纠正尚未满足的勾选，保留历史基线；不要仅因归档或规划而核销旧项。若归档工具自动写 completed，也不能当作验收依据。

## 7. 实机与回退

- [ ] **未实机验证：停用与重载。** 使用获授权的独立测试存档，记录 MCBE、行为包 header UUID、Host 版本及世界 UUID。在工程顶层增加测试计数，另有每 40 tick 循环及事件触发。先验证启用重进只初始化一次，再停用保存、关闭 Host、重进世界，比较顶层计数和实际效果；删除后再重进。仅清理本次测试资源。
- [ ] **未实机验证：双玩家与恢复。** 同一 Host 进程保持账本，断开游戏连接并重进测试世界。让已启用版本在首拍产生可控异常；发布者直接恢复原对话，另一玩家同时在线。记录版本、实例、原请求、消费请求、目标与次数；换对话、撤权及换版晚到均不得串发。另核对 beforeEvents 仅取消目标玩家行为，解绑与重载无残留。
- [ ] **未实机验证：原任务边界。** 对比世界 UUID 来源和工作区绑定，发现换号保留现场，不合并目录。原身份任务的两次重进、Host 重启及独立世界 B 验收仍需原项证据；不能用一次 resume 成功替代。完整 Host 重启不要求恢复内存故障。
- [x] **交付判断**：真实设备不满足基线或缺少授权时，同一条写明阻塞原因并保持未勾选。任一必要项未验证，保留未完成状态，不归档为通过。若候选需撤回，按 [回退边界](design.md#7-兼容与回退) 保留兼容读写能力，不用有重载缺陷的旧版验证停用安全。
