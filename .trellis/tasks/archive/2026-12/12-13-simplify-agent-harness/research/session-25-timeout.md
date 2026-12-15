# 第 25 号会话：超时发生在等回执，不是已测得脚本运行了 5 秒

2026-12-13（北京时间）。按用户追加要求，只读核对本地审计和代码，离线模拟回执缺失。未向世界发送原脚本或命令。

## 现场证据

| 时间 | 证据 | 可以判断什么 |
|---|---|---|
| 07:55:47 | 勘察脚本 607 B，往返 250.36 ms，Addon 排队 5 ms、执行 27 ms | 当时请求和响应均可传输 |
| 07:56:27–33 | 铺地脚本 1137 B，工具 span 5980 ms；动态 JS 审计先记取消请求成功，后记执行 `unknown / TIMEOUT`，`round_trip_ms=5232.45`，没有 `queue_ms`、`execution_ms` | 宿主没有按时拿到可用执行回执。整个工具耗时和网关往返均不能当作脚本运行时间 |
| 07:56:39 | 视线查块和玩家快照约 287 ms 返回 | 连接仍可用。查到的草方块在 z=-2，原铺地范围是 z=-15…-3，不能据此说没铺地 |
| 后续 | 4 次 JS 查块、2 次 `testforblock`、3 次 `fill` 返回 `blocked` | 是旧进度规则在下发前拦截，独立于第一次超时 |

证据来自本地动态 JS 审计、工具 span、对话工具配对和连接日志。原脚本是同步循环：清理两层最多检查 11×15×2=330 格，地面 9×13=117 格，共 447 次取块，按条件写入，不含显式等待。仅凭操作数推不出实机耗时。原铺地区域 x=-6…2、y=-61，与玩家**后来**要求的两个新角点不同。

## 哪个计时器先触发

- [Host 组装](../../../../services/gateway/server.py) 使用默认 `V2Bridge()`。本地安装的 `mcbe-ws-sdk 0.4.1` 的 `profiles/mcbews_v2/runtime.py` 中，`V2Endpoint.request` 的 5 秒共用期限包括调度、下行分片和等响应。不是每片 5 秒。
- [动态 JS 网关](../../../../services/gateway/dynamic_code.py) 的外层等待上限为 15 秒。SDK 提前抛 `RequestTimeoutError` 时，`_call` 先等待 `eval_cancel`（最多 2 秒），再返回 `unknown / TIMEOUT`。因此 `round_trip_ms` 包含取消往返。现场比 5000 ms 多的 232.45 ms 包含取消和调度等开销，不能精确拆分。
- [Addon 执行器](../../../../MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/execute.ts) 在准备完成后才开始计执行时间，上限 3000 ms，同步代码不能被定时器抢占。若其超时回执正常到达，原因是 `EXECUTION_TIMEOUT`，带执行耗时。取消请求的 `ok=true` 只证明收到响应；网关审计没有记录 `cancelled`，不能断定脚本停下或从未执行。

## 离线对照

用 SDK 同版本 `tests/unit/test_reliable_facade.py` 的队列 WebSocket 建立内存连接，生产网关发送 1137 B 无副作用占位文本，模拟对端只控制响应，不执行 JS。两种条件如下：

| 对端行为 | 宿主实际观察 |
|---|---|
| 立即返回模拟的 `phase=running`、`reason=EXECUTION_TIMEOUT`、`execution_ms=3001` | `failed / EXECUTION_TIMEOUT`，保留 3001 ms 字段，无取消；3001 是注入值 |
| 不回执行结果；取消请求等 225 ms 后返回 `cancelled=false` | 5005.25 ms 看到 `eval_cancel`；审计先 `cancel.ok=true`，再 `unknown / TIMEOUT`，往返 5233.40 ms，无 Addon 耗时 |

对照复现了现场的超时分支。225 ms 是模拟延迟，不是现场取消耗时的独立测量。可持续回归见 [网关超时用例](../../../../tests/test_dynamic_js_gateway.py) 和 [会话回放](../../../../tests/test_long_run_replay.py)。

## 还缺哪条证据

现场没有对应时段的逐帧日志，也没有 Addon 接收、开始、结束和回包的独立时间点，无法区分下行未重组、游戏线程阻塞、回包丢失或迟到。下次在获准测试世界复现时，按 `execution_id` 对齐宿主发送、Addon 收齐请求、开始和结束执行、发出结果、宿主收齐响应及 `cancelled`。这些阶段只需 ID 和时间，无需记录脚本正文。现有证据不足以支持调大脚本时限。
