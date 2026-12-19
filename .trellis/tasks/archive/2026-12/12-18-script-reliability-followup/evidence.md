# 脚本可靠性复审：离线验收记录

后续独立复审发现并修复了五个问题，修复候选 `e9fa06c` 的反例与第 5 节复跑结果见[复审报告](review.md)。下文保留原候选的历史观测。

代码基线 `cf6c96b`，从仅新增任务文档的 `dev@7965c7e` 建立
`fix/script-reliability-followup`。实现与测试候选 `58feaa1`，产品版本 2.8.0。
[上一任务记录](../12-17-script-reliability-fixes/evidence.md)保留原观测；本次补验 W1、W2 和 F1/F2/F4/F5 的遗漏时序。

## 反例与复跑

各批在修改对应生产代码前先运行新增断言。Addon 用真实入口、Promise 屏障和模拟时钟；
Host 用 asyncio.Event、队列终态、FunctionModel 和临时存储，不调用真实模型。

| 项目 | 修改前 | 修复后与用例 |
| --- | --- | --- |
| R1 / W1 | `guards republication: returned` 在入口已返回、重复停用成功后仍提交。 | `eval-workspace-deployments.test.ts` 的 `guards republication`：入口等待中及已返回两种窗口都返回 REQUEST_CLOSED、persisted=false、side_effects=possible；读回 v1/e1 disabled，时钟推进无旧循环。删除重建和新版胜出时只有 e3 在跑，写入回滚不误杀候选。显式启用合并及旧监听释放随三文件复跑。 |
| R2 / F2、F5 | `test_natural_stop_releases_only_unconsumed` 开关两态均为 claimed 且未 delivered，响应后取消的对照通过。 | 真正 request_stop 后等待 RunFailed、队列清空，模型三次输入包含错误为是、是、否。响应后取消不再注入。切会话、断线重绑后仅原会话可认领；无额外诊断。 |
| R3 / F4 | `test_list_history_private_once` 两个列表授权读取后 JSONL 均含 PRIVATE_MARKER。 | 本轮第二个模型请求可见，写盘无标记；向旧 turn 插入嵌套私有字段后撤权，压缩入口及实际回放均无标记，保留 hits 和调用配对，原 turn 未改写。`test_scoped_lists_keep_public_status_and_drop_foreign_faults` 覆盖换世界、失去世界、异玩家、异会话、查询期间撤权。进度核实仍用当次原始 ID。 |
| R4 / F1、F4 | `attests failed restore` 抛错和超时仅返回 stopped，无可靠归属标记。Host 接入修复后的样本，2 种错误 × 3 种行序均未私聊。 | [真实定向响应样本](../../../../../tests/fixtures/restore-failures.json)来自 Addon 模拟世界首次成功、恢复抛错或超时后的 registryResult；列表 failed，定时器为 0。仅成功写回后附 restore_failure，停用后消失。`test_reconnect_resume_is_first_action` 首次 resume 核实世界，project/v1/e1 换实例，只有失败行或旧行在前/后均仅一次模型请求及一次完整私聊提交给 Alex。缺标记、版本不符、异世界、身份不可用不投递。 |
| R5 / F1、F2 | `test_unseen_world_instance_requires_authoritative_confirmation` 漏掉 seq=2；`test_unavailable_instance_check_dedupes_only_that_signal` 首次超时仅查询 1 次。追加旧 stopped 快照对照也只查 1 次。 | B 已确认时一次查询接收两条，重复次数 1、5、2 保留 5。超时或过早快照有新信号时共两查，不采信混入的其他实例。无新信号不自旋，瞬断清理任务及待核实数据。resume 的 burst 分支核对第二个标记和唯一私聊；另跑其他玩家、槽位、自然请求优先和每原请求诊断额度对照。 |
| R6 / W2 | 同一桥 INVALID_PARAMS，直接脚本的持久记录未与工作区的 failed 对齐，5 个共用工具映射均返回 not_sent。 | `test_guard_binding_and_wire_receipt` 重新绑定进度后为 failed、failed、not_sent；前两次各下发一次且关联执行 ID，本地 guard 零下发。`test_remote_receipt_shared_state` 核对订阅和部署、嵌套值不采信、partial 与 unknown 优先级。两组共 15 项通过。 |

## 架构与边界

- 沿用 storage lock 和 pending 的对象身份；已执行的世界写入不能撤销。只扩展 MCBEWS/2 定向业务结果，不改存档、SDK、工具接口或分片。
- 认领释放归普通任务 finally；授权与补查由 Gateway 统一复核，公开投影不导入 Gateway。工具说明仍描述即时查询，不承诺历史可读取私有定位。
- 恢复失败必须由定向查询给出证据，失败实例不可通过通知续报。缓冲复用发布解析和 16 条容量上限，最多一次尾查；超限、超期、证据不足或尾查仍不可用时不能保证送达，不自动轮询。额外诊断仍由原队列负责。
- 只投影结构化列表结果。未追溯修改原始 JSONL，不保证识别旧自由文本摘要、玩家或模型已复述的内容。
- **未实机验证**：缺少符合 MCBE 1.26.30 的授权独立存档和两名玩家。停用重进、离线重载、重连恢复、双人可见性及客户端实际显示次数均待核对。离线私聊证据止于 SDK 交付调用，不等同玩家看见。任务不标完成、不归档。

## 集成检查

执行[实施计划第 5 节](implement.md)命令。Python 3.12，mcbe-ws-sdk 0.4.4、pydantic-ai 2.77.0、pydantic-ai-harness 0.77.0。Node 26.12.1，pnpm 9.15.9。

- Addon 三文件 90 passed；全量 22 文件 296 passed。独立 tsc 初查报 TS2339（实例行未必有 deployment_id），收窄字段后通过。pnpm build 的 protocol:check、TypeScript、bundle 均通过。原目录 SDK 源码为 v0.4.1；另在临时独立检出候选配 v0.4.4（0002d27）重跑上述两组测试和构建，结果相同。未修改原 SDK 源码。
- Host 八文件限定回归 318 passed、27 warnings；追加断线、切换及提前终态反例并修复后，相关 28 项通过。
- Host 集成候选仅执行一次全量 pytest：993 passed、27 warnings、0 failed，266.16 秒，退出码 0。警告包括异步子进程清理时 Event loop is closed；另有 pytest-asyncio 默认循环作用域弃用提示。未调用真实模型。
- git diff --check 及暂存区检查通过。
