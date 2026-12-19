# 脚本执行、停用与回执：执行与验证

**前置**：无。T02 确定存储行为后再做 T04。T03 可独立复现，涉及候选入口的改动与 T02 共用资源归属规则。

从实施时最新 dev 对照审查基线，已修复的反例以现有测试和提交作证。以下命令在仓库根目录执行。

## T02 · 满额存储仍能停用事件与工作区工程

- [ ] 构造真实序列化大小的混合记录和旧格式事件，记录调用前后的原始属性、监听与任务数。
- [ ] 实现容量准入及拒绝提示，再合并重复检查，验证入口未被重复执行。
- [ ] 回放停用、删除、替换、恢复和存储异常，在动态 JS 指南注明有效预算。

```bash
(cd MCBE-AI-Agent-addon && pnpm exec vitest run tests/bridge/eval-deployments.test.ts tests/bridge/eval-workspace-deployments.test.ts tests/bridge/eval-guards.test.ts)
```

## T03 · 超时监视器失效与执行占用释放

- [ ] 用可控时钟保留旧回调，注入解绑失败，分别观测入口计数、活跃记录和定时器。
- [ ] 统一监视器结束语义，把全局状态复位放到不可跳过的收尾路径。
- [ ] 回放不同退出顺序及同名替换，核对超时与取消互不冒充。

```bash
(cd MCBE-AI-Agent-addon && pnpm exec vitest run tests/bridge/eval-execute.test.ts tests/bridge/eval-timers.test.ts tests/bridge/eval-lifecycle.test.ts tests/bridge/eval-workspace-deployments.test.ts)
```

## T04 · 按实例处理迟到停用和删除回执

- [ ] 在 FakeBridge 用事件屏障重排先后顺序，以真实 Addon 回执样本对齐字段。
- [ ] 实现停止目标关联，核查重连、同名重建和迟到查询；区分主动停用与发布替换。
- [ ] 记录旧/新实例状态、模型输入和私聊次数，验证错误不会写入其他会话。

```bash
.venv/bin/python -m pytest -q tests/test_dynamic_js_gateway.py tests/test_script_feedback.py tests/test_script_replay.py
(cd MCBE-AI-Agent-addon && pnpm exec vitest run tests/bridge/eval-deployments.test.ts tests/bridge/eval-workspace-deployments.test.ts tests/bridge/script-replay.test.ts)
```

## 验收记录

在本目录 evidence.md 按编号逐条记录提交、夹具、修复前后观测及命令结果。仅通过既有测试不能代替新反例。受阻项保持未勾选并注明原因。
