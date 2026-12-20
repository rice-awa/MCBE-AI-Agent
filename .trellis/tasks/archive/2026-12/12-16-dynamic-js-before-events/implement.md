# 实施与验证

评审通过再启动任务，从最新 dev 创建 `feature/dynamic-js-before-events`。先确认工作树、SDK 和预检依赖可用。

- [x] 1. 建立失败用例：将旧的 blanket rejection 测试拆为 world 放行、system 拒绝与未知路径。扩展 Addon mock，模拟受限派发、可写调度、原生监听计数和解绑异常，复现自退订残留。
- [x] 2. 对齐 Host guards、checker、Addon resolveSignal；测试两个入口、真实字段推导、开发者错误提示及拒绝不下发。
- [x] 3. 在 native / timers 和 subscriptions 根监听上完成安全解绑。覆盖同步取消、跨玩家隔离、异常统计、自解绑、轮末清理、换版竞争、延后清理失败及断线。确认派生任务随实例释放，清理任务不会随实例一起取消。
- [x] 4. 验证 deployments 的持久化失败回滚、禁用、删除、重载恢复和无重复监听。复查 execute_js / run_workspace 原生路径及 after 回归。
- [x] 5. 同步 services/agent/tools/dynamic_js.py、skills/dynamic-js/SKILL.md、docs/dynamic-js.md 及 docs/dev/mcbe-dynamic-js-eval.md 中的现行规则。用实际预检验证示例，运行下列离线检查并同步勾选 PRD。
- [ ] 6. 实机：临时订阅生效期间让两名玩家分别破坏测试方块；核对仅目标被取消，延后效果正常。世界部署换版、重载后每次仅触发一次；禁用、删除后再次重载不触发。未实机验证，需真实 MCBE 环境。

## 离线检查

```bash
pytest tests/test_dynamic_js_guards.py tests/test_dynamic_js_gateway.py tests/test_dynamic_js_tools.py tests/test_script_preflight.py
(cd MCBE-AI-Agent-addon && pnpm test && pnpm build)
git diff --check
```

评审重点：旧监听失效与引擎计数归零分别断言；失败换版不破坏旧规则；未实机验证项保持未勾选。若需回退，按 design.md 的顺序先停用新增的 before 部署，再一起回退 Host 和 Addon。
