# Addon 后端：世界部署扩容、容量诊断与存档迁移：实施清单

[需求与验收](prd.md) · [修复设计](design.md)

## 容量诊断和发布回执

- [ ] C1：用 `list_js_runtime(target="world")` 对照实际包版本、原始列表、`dynamic_code.py` 和 `public_deployments()`。记录字段名及数值，不保存原始代码。Host 版本已核对；缺实际双包版本及原始回执，未实机验证。
- [x] C2：在 `MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/deployments.ts` 统一计算。合成已有部署和 7,727 字节候选，调整其余记录使含预留总量为 24,576 / 24,577，后者应明确差 1 字节。保留样本验证扩容前后结果。
- [x] C3：测试入口开始后另一玩家先写入，在第二次检查时拒绝，释放失败候选。对照 `services/gateway/dynamic_receipts.py`、`services/agent/tools/run_workspace.py`、`services/agent/dynamic_js/public.py` 检查最终工具正文和数值。
- [x] C4：补事件、启停、旧回执缺字段、私有数据和 `SIZE_EXCEEDED` 反例。同步 `docs/dynamic-js.md`、`docs/dynamic-js.en.md`、`skills/script-workspace/SKILL.md`、运行时规范及变更日志。先按原预算核对，扩容验收后再更新上限。

## 分片扩容与故障恢复

- [x] D1：沿用上述容量计算。先在 `tests/bridge/eval-deployments.test.ts`、`eval-workspace-deployments.test.ts` 固定旧 schema 1/2、空世界、损坏入口和未迁移列表行为，再实现双格式读取。
- [x] D2：分离单片和总量常量，改造 `LoadedStore`、`storageOf()`、`writeStore()` 和所有调用点。验证活动正文计量、跨片 Unicode、预留边界、双玩家并发替换及 C2 的缺口样本。不要将历史 24 KiB 夹具全局替换为新上限。
- [x] D3：在动态属性 mock 中依次打断写第 1 片、中间片、末片、入口写入、入口读回、旧值恢复和清理。每次模拟重新加载，核对可见版本、失败原因、旧实例状态和后续写入权限。另测只剩分片、错序、等长篡改、重载失败状态回写。
- [ ] D4–D5：先备份并复制旧世界，记录实际版本。在副本中用两位玩家分别发布事件和工程，逐步跨过 24 KiB 到接近 256 KiB；替换后触发一次只执行一次，停用后不触发，再启用后恢复，授权删除后重载不再出现。人工触发另一玩家玩法并记录耗时和占用。用独立副本演练恢复，禁止在原世界直接降级。未实机验证。
- [ ] 验收后更新中英文动态 JS 指南、运行时规范、工作区技能和变更日志，写明旧世界迁移时点、备份要求和回退限制。已写入候选版说明；D4–D5 未实机验证，暂不改为正式发布口径。

若实机未通过，暂停扩容发布，记录失败阶段、容量、版本与耗时，按设计中的回退步骤恢复。

## 验证命令

```bash
pytest tests/test_dynamic_js_gateway.py tests/test_workspace_execution.py tests/test_script_model_view.py tests/test_skills.py
(cd MCBE-AI-Agent-addon && pnpm test && pnpm build)
git diff --check
```

## 2027-01-01 复审结果

代码在 `.worktrees/world-storage`。基线 `d7006fd`，Host 启动日志为 2.11.0，Addon 源码标注 2.11.0。原环境未连接，无法据此认定实际启用双包版本。现有诊断日志不含原始列表数值。离线注入 `storage_bytes=23508` 时 Gateway、工具和模型均未推算余量；加上部署占用 21000、上限 24576、余量 3576 时三层均保留。C1 仍需原环境或同版副本取证。

- C2–C4：7,727 字节产物在旧预算下分别精确达到 24,576 和超出 1 字节。并发抢占发生在入口执行后时回执为 `completed`、`possible`、未保存；预检拒绝、未知状态及保存后激活失败分别验证。覆盖事件、工作区、停用和私有数据过滤。
- D1–D3：旧格式只读不改写，首次写入后重载；24,577 字节可存，含预留 262,144 字节通过，262,145 字节拒绝。验证 11 片 Unicode 正文，首、中、末片和索引异常，等长损坏、孤片、重复 ID、回滚及回收失败。无法核实旧快照时拒绝后续写入。
- Addon 467 项、Python 241 项通过；协议检查、构建、lint 和差异检查通过。新工作树需有本地 `data/` 目录供默认审计路径校验。
- D4–D5 未实机验证。须用迁移前备份创建世界副本，完成双玩家操作、实际触发、峰值空间、写耗时和备份恢复演练后才可发布。不要将候选版直接加载到原世界。
