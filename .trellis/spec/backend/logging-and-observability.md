# 日志与可观察性

## 应用日志

仓库统一通过 [`config/logging.py`](../../../config/logging.py) 的 `get_logger()` 获取
structlog logger。事件名使用稳定的 `snake_case`，结构化字段作为关键字传入：

```python
logger.info(
    "host_gateway_started",
    host=settings.host,
    port=settings.port,
    dev_mode=settings.dev_mode,
)
```

`debug` 用于排队、分片和调试细节；`info` 用于连接、Gateway 生命周期和用户可关联的正常
事件；`warning` 用于队列满、未知连接、降级或重试；`error` 用于需要调查的失败。不要用
`print` 代替服务端日志（CLI 面向用户的输出除外）。

## 身份字段和脱敏

涉及请求的日志优先带 `connection_id`、`player_name`、`conversation_id`、`response_id`
或工具名等 bounded 身份字段，以便关联链路；不要直接写入聊天全文。敏感值统一经过
[`config/redaction.py`](../../../config/redaction.py) 的策略处理，包括异常、映射参数和长度
限制。

`enable_ws_raw_log` / `enable_llm_raw_log` 默认关闭。即使临时打开，也要遵守脱敏和白名单，
不把密钥、密码、Authorization header、完整工具参数或无界模型正文写入长期文件。原始报文
日志由 SDK delivery 的 `log_raw` 路径输出，宿主不要另写一份。

登录口令可能包含空格和提及。原生消息和 DDUI 聊天都要在入队前隔离凭据，不能依赖日志
过滤器补救。错误文本、脚本故障和进度同时识别 `#login` 与旧登录词。WebSocket 库的
DEBUG 帧片段可能只有密码后半段，保持服务端帧日志至少为 INFO。用假口令验证异常与
日志文件，同时核对 SDK 下行帮助中的固定用法 `#login <password>` 仍能由 smoke 解析。

原生命令回复用 `make_tellraw_sender(..., source="command_reply")`，回答正文用 `agent`。
失败用 `agent_error`；工具、思考和压缩提示用 `agent_notice`，欢迎语和广播分别用
`welcome` 与 `broadcast`。颜色可自定义，不能靠颜色判断消息种类。
SDK 对多帧来源追加 `_chunked`。自动验收按连接和来源筛选 `websocket_response_sent`，
按 `request_id` 去重后再拼接；即使聊天正文、颜色与命令成功提示完全一致，也不算命令成功。
见 [命令冒烟回归](../../../tests/test_smoke_commands.py)。仅收到 tellraw 不能证明 DDUI 收到终态。

## MCBEWS/2 传输元数据诊断

`logging.enable_ws_diagnostics` 默认关闭；启用后 SDK `DiagnosticSettings(full_packets=False)`
只向 `logging.files.websocket_diagnostics` 输出结构化诊断。可观察 prepared、transport_sent、
transport_failed、received 等阶段，包含请求/trace ID、帧类型和字节数，不写入帧正文。
这是按连接生成的低级调试日志，问题复现后应关闭；不要为诊断打开 `enable_ws_raw_log`，后者会写
原始 WebSocket 报文。

## 逐请求核对模型输入

- `GET /api/requests/{request_id}/context/{span_id}` 只读对应请求的 `chat` span，使用
  `gen_ai.system_instructions`、`gen_ai.tool.definitions` 和 `gen_ai.input.messages`。
  首次请求没有前序。相邻差异按实际顺序对齐，缺失或截断的区段不得推导为删除。
- 轨迹的 `result` 保留原始证据；`model_source=chat` 才能将 `model_result` 标为观测输入。
  例如原始列表有 hits 说明，下一次请求已去掉，二者分别展示。调用 ID 仅在请求内匹配；
  重复 ID 不猜测归属，未观测到下一次请求不能从历史或当前精简函数补造。
- `step.bridge_ready` 只记录本连接协商的 `version` 与 `features`。它不是 Addon 构建、
  Guard 版本或游戏效果证据。审计关闭时不采集。见 `tests/test_harness_audit.py`、
  `tests/test_audit_integration.py` 与 `tests/test_audit_api.py`。

## 动态 JS 回执审计

`agent.dynamic_js.audit_file` 每行是一条脱敏 JSON。`kind="execute"` 可带
`request_bytes` / `response_bytes` / `receipt`（`handled`/`timeout`/`closed`/`invalid`）/
`cancel_outcome`（`hit`/`miss`/`failed`/`not_sent`）/ `cancel_ms` / `queue_ms` /
`execution_ms` / `round_trip_ms` / `transport_estimate_ms`。只记录实际观测到的阶段：
没有回执就不写 `response_bytes`；正常完成不写取消字段，传输失败且未发取消时记
`not_sent`。`kind="cancel"` 仅在收到有效确认时记录 Addon 返回的 `cancelled` 布尔值。
不要记录源码正文、密钥或原始报文；`code_hash` 与字节数足够定位。

审计使用业务终态，不按信封的 `ok` 独立判成功。例如 `business_ok=false` 为
`failed/BUSINESS_FAILED`，不能关联的调度回执为 `unknown/UNCORRELATED_RUNTIME`。
审计写失败只告警，不改变玩家回执。见 `tests/test_dynamic_js_gateway.py`。

## 流式可观察性

- 一次提交有稳定的 `response_id`；文本增量、工具状态、完成/失败事件都携带
  `player_name` / `conversation_id` / `response_id`。
- 完成帧只写一次 usage `{i,o}`；调试时不要把每个 delta 都提升为 `info`。
- 取消、超时、usage limit 与 LLM 异常使用稳定的错误 code，便于日志聚合；原始异常消息
  只通过 `sanitize_error` 或 `redact_exception` 输出。

参考测试：[`tests/test_logging.py`](../../../tests/test_logging.py)、
[`tests/test_gateway_v2.py`](../../../tests/test_gateway_v2.py)。
