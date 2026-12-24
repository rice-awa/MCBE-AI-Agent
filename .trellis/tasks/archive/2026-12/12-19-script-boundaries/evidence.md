# T11 执行状态对照

基线 d9a77d9。先运行已有的 test_guard_binding_and_wire_receipt、test_workspace_without_progress_preserves_preflight_and_execution、动态 JS 超时和混合清理测试，再抽出 DynamicCodeTransport，最后把进度中独立赋值和清空的 execution_id、workspace_code 合为不可变 ScriptDispatch。原属性只读投影，退出 dispatch_lock 时一次释放。旧导入、调用者、MCBEWS/2、默认临时和中文 schedule ID 不变。

| 情形 | 桥与审计 | 工具和进度 |
| --- | --- | --- |
| 持久成功 | 一次 put，同一执行 ID，审计 executed | acknowledged，版本与实例归原会话 |
| 预检失败 | 不派发、不清理 | not_sent，不会拿上次产物执行 |
| 远端拒绝 | 一次请求，拒绝回执 | rejected / failed |
| 入口已运行后存储写失败 | 一次 put，审计 failed | partial |
| 未知存储 | 一次 put，审计 unknown | unknown，不自动重放 |
| 在途取消 | 保留取消观察；同轮临时资源一次 cleanup | 取消传播，未决意图不核销 |

传输层独占请求、超时、取消观察和审计。Gateway 保留准入、临时清理登记及原 ScriptRegistry；补查继续由原发布记录判定。无进度时工具直接预检并执行。有进度时意图、实际下发和工具回执共用一个产物，审计写失败不改终态。见父任务集成结果。
