# 会话 26、27：现场记录与离线对照

2026-12-13，北京时间。来源：本地会话 JSONL 的工具参数和回执、audit.sqlite3 的 requests / spans、dynamic_js_audit.jsonl 第 51–85 行。下表只保留定位信息，不提交原始日志或玩家脚本。

## 第 26 号 c-f07a1abd

9 轮最终均为 ok，首次制作游戏一轮耗时 168.57 秒、调用 22 次工具。下表为该轮两次执行超时及历次 pong-main 持久部署。执行耗时列采用网关往返（含取消等待），部署采用工具 span，均非脚本运行时长。

| 时间 | 操作 | 源码 B | 离线模拟下行片数 | 耗时 ms | 回执 |
|---|---|---:|---:|---:|---|
| 09:02:55 | execute_js | 4958 | 15 | 5129.39 | unknown / TIMEOUT |
| 09:03:16 | execute_js | 3794 | 11–12 | 5154.14 | unknown / TIMEOUT |
| 09:04:18 | put_js_deployment | 4094 | 12 | 5231.3 | unknown / TIMEOUT |
| 09:04:31 | put_js_deployment | 3658 | 11 | 5055.3 | unknown / TIMEOUT |
| 09:04:42 | put_js_deployment | 1985 | 6 | 233.0 | ready v1 |
| 09:05:22 | put_js_deployment | 2443 | 7–8 | 254.0 | ready v2 |
| 09:06:09 | put_js_deployment | 2600 | 8 | 269.9 | ready v3 |
| 09:08:14 | put_js_deployment | 2709 | 8 | 511.5 | ready v4 |
| 09:19:42 | put_js_deployment | 2783 | 8 | 240.6 | ready v5 |

- 两次执行无 queue_ms / execution_ms，取消请求有响应，未记录 cancelled 值。两次部署超时后读到空列表。v5 是最后一次持久化回执，信号为 world.afterEvents.itemUse；没有重启恢复证据。
- SDK 0.4.1、461 B 命令预算，使用原参数和模拟 ID，改变序号位数及 trace 元数据，Python 分片交给同版本 TS 重组，源码均一致。现场无逐帧记录；审计 frames 来自错误栈。另见[第 25 号会话](../../12-13-simplify-agent-harness/research/session-25-timeout.md)，1137 B 也曾超时。
- v1 订阅 system.afterEvents.scriptEventReceive 未检查事件 ID，每次直接启动 system.runInterval。09:04:45 一次扫描看见两块荧石，不能据此确定循环数。测试部署 pong-loop-test 也用了原生循环。用真实部署处理函数、模拟系统和最小回调，依次注入一次启动和两次桥接事件，活动循环数为 1、2、3；删除后订阅为 0，循环仍有 3 个。v1 成功晚于四次超时，不能倒推它导致了这些超时。

## 第 27 号 c-23c20a96

09:22:33，list_js_deployments 和 list_js_subscriptions 分别约 174、143 ms 返回 HANDLER_FAILED / invalid handler result。使用模拟世界、实际列表处理函数和 SDK 响应编码器：空列表均通过；添加一个未触发的持久部署后两者均为 INVALID_MESSAGE；省略 undefined 属性后均通过。部署条目含 code: undefined，订阅条目含未赋值的 last_error、last_trigger_tick、last_trigger_player、temporary_request_id。两次调用分别查询部署和订阅，不是重试同一个接口。
