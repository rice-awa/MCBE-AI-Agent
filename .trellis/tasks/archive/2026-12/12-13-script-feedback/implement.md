# C 执行计划

- [ ] C1｜对齐 A 的运行时错误记录与 B 的 artifact 索引；先构造事件回调正常返回但子任务抛错的红例，接通 Addon 真实 client、Host 注册、鉴权和补查。模拟乱序、断线、重绑、过期实例与容量边界。原因：Host 精确关联、通知收件箱及 `eval_registry` 补查已落地；取消定向与临时执行超时清理定向测试通过，但未完成 Addon→Host→重绑端到端、持久部署恢复和完整并发/容量矩阵。
- [ ] C2｜真实 TS 多文件 bundle 和 JS 各种包装头端到端定位；首错保留、旧代、缺图、恶意输入和预算测试。不能用当前 TS 文件替代历史映射。原因：已消费 `WorkspaceCode.source_map` 并提供无图的生成行回退；真实历史 bundle 映射、包装偏移与敌意/预算用例未验证。
- [ ] C3｜接入提醒与审计，FunctionModel 捕获真实请求；验证轮内、轮后、取消、同连接多人及脱敏。检查关闭审计、客户端晚到和重连；错误收件箱与 LastOutcome 独立。原因：FunctionModel 覆盖轮内自然请求一次性注入、提醒不污染历史及三阶段审计；轮后/取消/多人/关闭审计/重连仍未测全。
- [x] C4｜验证审计时间线与详情实际渲染，同步既有单文件产物。回退时成对回退通知和消费，保留读取故障的能力。

```bash
python -m pytest tests/test_gateway_v2.py tests/test_dynamic_js_gateway.py tests/test_agent_minimal.py tests/test_error_feedback.py tests/test_reminders.py tests/test_steering.py tests/test_audit_store.py tests/test_audit_integration.py tests/test_audit_trajectory.py
(cd MCBE-AI-Agent-addon && pnpm test tests/bridge/bootstrap.test.ts tests/bridge/eval-subscriptions.test.ts tests/bridge/eval-deployments.test.ts)
(cd tools/audit/web && pnpm typecheck && pnpm build)
```

新增相关测试一并运行；按 CI 检查单文件无外链资源。接入涉及 SDK 时跑公开 wheel 契约检查。
