# 修复顺序与集成检查

计划批准后，从最新 dev 开始。工作区与脚本生命周期可并行，优先复现 T01；T04 回执规则稳定后即可推进订阅。前三项修复通过后再重构，最后在授权环境中做实机验收。

## 批次

- [x] [工作区写锁、构建与导出](../archive/2026-12/12-19-workspace-export/implement.md)
- [x] [脚本执行、停用与回执](../archive/2026-12/12-19-script-lifecycle/implement.md)
- [x] [个人订阅、查询与工具提示](../archive/2026-12/12-19-script-subscriptions/implement.md)
- [x] [Gateway 与进度层职责重构](../archive/2026-12/12-19-script-boundaries/implement.md)
- [ ] [双玩家实机、重载与独立双包验收](../12-19-script-world-acceptance/implement.md)（未实机验证，等待授权测试环境）
- [x] 汇总逐项证据到父任务 evidence.md，注明版本、覆盖的 AC、遗留风险及变更后的使用条件；同步面向玩家的文档和 CHANGELOG.md 的 Unreleased。

## 集成门槛

按子任务执行定向测试。最终候选如已具备同版有效证据则直接复用，缺少时在仓库根目录执行：

```bash
.venv/bin/python -m pytest -q tests/test_{dynamic_js,workspace,export,script,preflight}*.py tests/test_skills.py tests/test_agent_prompts.py tests/test_progress.py tests/test_progress_history.py
(cd MCBE-AI-Agent-addon && pnpm exec vitest run tests/bridge/eval tests/bridge/script-replay.test.ts && pnpm build)
```

上面使用 Bash/Zsh 花括号展开。离线模型用 FunctionModel，不调用付费接口。对跨端变更保存同一回执样本的生产与消费断言；用事件屏障、可控时钟和临时目录，不靠 sleep 竞速。实机只在 T12 前提满足后开展，不能用构建通过替代。

## 记录与退出

逐条更新 PRD 和执行清单，未验证的条目保留空框并注明原因。只在全部验收通过时标完成。发生数据归属异常、世界身份变动或未知写入时先停止相关操作、保留脱敏证据，禁止自动重放。
