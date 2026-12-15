# A 执行计划

- [ ] A1｜先在 `eval-execute.test.ts` 加无顶层定时器的延后事件负例；从 35 去掉错误查询和 fallback，防止类型错误掩盖生命周期。用 26 v4 和同体 `ctx.every` 做正常入口对照。（部分：新增 listener-only 等待、过滤、开局/停局测试并随全套 Addon 测试通过；未完成 35 源样例隔离诊断和 26 对照回放。）
- [ ] A2｜复用 owner 和 ownedSystem，接入监听、job、原生视图、临时清理和同 ID 候选。保护 `execute.ts` finally 与 `timers.ts` 历史清理，验证未激活回调、旧代排队、配额与失败替换。（部分：Addon owner/native wrapper 与既有取消、替换测试通过；尚缺同一实例跨 subscribe/execute 的统一 owner、10 次替换及同步回调/旧代异步结算专测。）
- [ ] A3｜持久部署写入/恢复、订阅和执行共用边界，持久存储并发与恢复负例，补 `eval_registry`、部署行、故障观察器及真实编码；向 C 提供可查 ID 和各错误样本。（部分：部署候选登记/持久写、runtime/error 投影实现，Add-on 全套测试通过；仍需并发写、发布取消竞态、准确的 Host execution_id 补查端到端，以及重载后的错误历史验证。）
- [ ] A4｜验证独立 Scheduler 导出未引入桥依赖；检查实际信号的 subscribe/unsubscribe 语义和原生接收者。实机计入父 AC12，当前尚待授权环境。（部分：`pnpm build` 类型检查和 Addon mock 的 receiver/取消测试通过；未在真实 Bedrock 信号及授权世界验证。）

```bash
cd MCBE-AI-Agent-addon
pnpm test tests/bridge/eval-execute.test.ts tests/bridge/eval-deployments.test.ts tests/bridge/eval-subscriptions.test.ts tests/bridge/eval-timers.test.ts tests/bridge/eval-lifecycle.test.ts tests/bridge/bootstrap.test.ts
pnpm build
```

确认模拟时钟每 tick 分别捕获每个回调异常，不能让异常中断其他回调而少算错误。失败优先定位提交与回收顺序，禁止把适配层恢复成全局 system。
