# 个人订阅、查询与工具提示：执行与验证

**前置**：[脚本生命周期中的 T04 停用回执](../12-19-script-lifecycle/prd.md)。沿用 T04 的实例关联规则，先修正订阅归属，再处理查询、清理，最后校准 Skill。

从实施时最新 dev 对照审查基线，已修复的反例以现有测试和提交作证。以下命令在仓库根目录执行。

## T07 · 按信号识别个人事件并精确取消订阅

- [x] 构造信号夹具与长 key 列表，分别核对主动触发者和受影响对象。
- [x] 修改归属提取和公开计数；删除预查及仅为预查存在的辅助方法。
- [x] 把断言从调用顺序改为 owner 隔离、删除结果和 RPC 次数。

```bash
.venv/bin/python -m pytest -q tests/test_dynamic_js_gateway.py tests/test_dynamic_js_tools.py
(cd MCBE-AI-Agent-addon && pnpm exec vitest run tests/bridge/eval-subscriptions.test.ts tests/bridge/eval-lifecycle.test.ts)
```

## T08 · 保留查询截断语义，按真实派发安排清理

- [x] 固定 60 KiB 边界，核对 Addon、Gateway、工具、进度的四层输出。
- [x] 移动登记点；用桥调用记录覆盖先成功后拒绝及在途取消。
- [x] 同步工具说明和诊断提示，区分未列全与确实为空。

```bash
.venv/bin/python -m pytest -q tests/test_dynamic_js_gateway.py tests/test_script_feedback.py tests/test_progress.py
(cd MCBE-AI-Agent-addon && pnpm exec vitest run tests/bridge/eval-subscriptions.test.ts tests/bridge/script-replay.test.ts)
```

## T10 · 让精简白名单下的 Skill 对应实际可用工具

- [x] 用离线模型记录真实工具名、目录和 read_skill 返回，覆盖白名单、黑名单及权限切换。
- [x] 收敛目录与可读正文条件，校正文档示例及不可用时的提示。
- [x] 对照实际工具 schema 和预检声明，确认不引入额外命令能力。见 [T10 离线证据](evidence-t10.md)。

```bash
.venv/bin/python -m pytest -q tests/test_skills.py tests/test_agent_prompts.py tests/test_dynamic_js_tools.py tests/test_workspace_tools.py tests/test_script_preflight.py
```

## 验收记录

在本目录 evidence.md 按编号逐条记录提交、夹具、修复前后观测及命令结果。仅通过既有测试不能代替新反例。受阻项保持未勾选并注明原因。
