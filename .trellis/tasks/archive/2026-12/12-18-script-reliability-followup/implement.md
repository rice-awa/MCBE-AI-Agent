# 实施与验收：先固定反例，再修改其唯一负责方

[需求与复审发现](prd.md) · [责任边界和复用方案](design.md)

基线 `cf6c96b`。每批先在相邻测试补反例，记录修复前的实际失败，再做最小改动、复跑同一断言。用异步屏障和受控时钟，不用固定睡眠碰运气。下列项只有落地且验证后才能勾选。

## 1. Addon：先阻止未经允许的世界改动

- [x] **R1** 复用 `tests/bridge/eval-workspace-deployments.test.ts:467–489`。保留 disabled 的 court v1/e1，把显式启用替换为 `deployWorkspaceDeployment({deployment_id:"court", code:LOOP_CODE, execution_id:"e2"})`。真实 runner 返回后暂缓提交，等再次停用成功再放行。单测独跑时先加载工作区模块，避免把导入等待误判为命中屏障。
- [x] 覆盖入口执行中、入口已返回两种窗口。断言失效发布返回 REQUEST_CLOSED、未保存且保留可能副作用；读回原存储、检查监听和定时器、推进时钟核对世界标记。再测删除后同名重建、并发新版成功、正常显式启用合并、停用写失败和旧事件解绑。
- [x] **R4 生产端** 首次入口写 once 并注册循环，重载根据 once 抛出可识别的测试错误；另测入口超时。由真实 `registryResult({player,execution_id})` 和 listWorldDeployments 取证，保留不含源码和玩家隐私的响应样本。验证清理后无活动资源，失败归属仍可核实。后续 Host 测试消费该样本，不能手写 registered 代替失败实例。

## 2. Host：取消与私有历史

- [x] **R2** 在 `tests/test_script_feedback.py` 复用自然请求预算夹具和 FunctionModel。首个模型请求已进入但尚未产生响应时调用 request_stop，等 RunFailed 并等待队列清空。检查同一故障可认领，下一轮模型能见且只见一次，第三轮不再出现。禁止测试自行 release。补响应后取消、断线直接恢复、切会话和主动模式开关对照。
- [x] **R3** 在 `tests/test_dynamic_js_gateway.py` 复用两列表原会话/异会话/异步撤权夹具；在 `tests/test_script_feedback.py` 加模型实际调用和跨轮回放。先消费故障，列表才是唯一正文来源；最终回答不复述测试标记。核对首次工具可见、写盘无私有标记、撤权后不调用列表的下一次模型请求也无标记。
- [x] 从旧格式 JSONL 读取含私有嵌套字段的工具结果，分别走直接回放和压缩；保留 tool_call_id、调用与返回配对、公共计数。验证不同世界、无可信世界、不同玩家和同玩家不同会话均不可越权。重跑进度回放，确保历史清洗不会破坏当次调度核实。

## 3. Host：恢复失败与并发补查

- [x] **R4 消费端** 复用 `test_reconnect_resume_is_first_action` 接入第 1 批 Addon 结果，覆盖仅失败新行、旧 stopped 行排在前面和顺序互换。新连接不预填世界、不先聊天，首操作 resume；核对版本、原执行 ID、新实例、实际模型输入、私聊目标及次数。再测真正停用、删除、同名换版、旧通知晚到，不能误投。
- [x] **R5** 扩展 `test_unseen_world_instance_requires_authoritative_confirmation` 与 `test_unavailable_instance_check_dedupes_only_that_signal`：查询开始后扣住只含 seq=1 的结果，发送 seq=2 和其次数更新再放行。已核实 B 后两条各入账一次，计数取较大值。首次超时且后续可用时，只有新信号触发有界尾查；无新信号时不自旋。
- [x] **R5 补验** 普通补查与实例核验并发时，单、双信号各验证两种返回顺序、真实终态和断线重绑，见 [复审记录](review.md)。
- [x] 交错另一实例、另一玩家和瞬断，断言错误归属、额外请求次数、无残留核验任务和槽位泄漏。核验可消费故障后检查真实私聊提交，不能以账本计数代替交付证据。保持自然请求优先、每原请求最多一次额外模型调用、无广播和额外玩家轮次。

## 4. Host：进度事实与架构复核

- [x] **R6** 同一 FakeBridge 对直接脚本和工作区入口返回 INVALID_PARAMS，比较实际桥调用、工具原文和持久化进度。对照本地 guard 拒绝（0 次下发、not_sent）、远端拒绝（1 次、failed）、已执行后失败（partial）、超时（unknown）及成功。检查共用状态映射的订阅和部署，保留执行 ID 与未决操作的独立性。
- [x] 检查变更中没有复制授权、状态转换、分片、错误去重或候选锁。确认现有工具说明与诊断行为一致。把反例与修复后结果、用例名、候选版本和剩余限制写入验收记录，链接上一任务对应项，不篡改历史观测。

## 5. 检查与发布条件

从仓库根目录执行。Host 使用已准备依赖的离线环境、临时存储和 FunctionModel，禁止真实模型请求。最终全量只针对集成候选执行一次。

```bash
(cd MCBE-AI-Agent-addon && pnpm test tests/bridge/eval-workspace-deployments.test.ts tests/bridge/eval-deployments.test.ts tests/bridge/eval-subscriptions.test.ts)
.venv/bin/python -m pytest -q tests/test_script_feedback.py tests/test_dynamic_js_gateway.py tests/test_progress_history.py tests/test_progress.py tests/test_workspace_execution.py tests/test_long_run_replay.py tests/test_gateway_v2.py tests/test_compaction.py
OTEL_TRACES_SAMPLER=always_on OTEL_TRACES_EXPORTER=none OTEL_METRICS_EXPORTER=none OTEL_LOGS_EXPORTER=none LOGFIRE_SEND_TO_LOGFIRE=false .venv/bin/python -m pytest -q
(cd MCBE-AI-Agent-addon && pnpm test && pnpm build)
git diff --check
```

- [x] **离线集成** 记录 Host、Addon、协议检查、类型检查和打包的结果；测试失败写明命令、错误和影响面。上次全绿不能核销此次反例。
- [ ] **实机** 未实机验证，缺符合基线的授权存档与两名玩家。使用匹配的 Host 和 Addon，核对停用重进、旧发布不复活、离线重载失败、重连直接恢复及双人私聊可见性。记录脱敏的世界身份、版本、实例、执行关联和客户端可见次数。SDK 已提交不等于玩家看见。
- [x] **完成判断** 逐项回填 PRD 和本清单，阻塞项保留未勾选并注明原因。未满足实机条件不得标 completed 或归档为通过。
