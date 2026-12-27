# 错误处理

## 结构化结果

本项目不使用异常层级作为主要跨层契约，而是用显式结果对象：

- `SubmitResult`（`services/agent/events.py`）：`ok` / `busy` / `rejected(reason)`。
- `SessionResult`：`ok` + `action` + `data`，失败时带 `error: {code, message}`。
- `RunOutcome`（`services/agent/agent_core.py`）：一次运行的唯一终态，成功时带文本、
  compact usage `{i,o}` 与新消息；失败时带 `error_code` / `error_message` 与
  `partial_text`（已流出的部分文本）。典型 code：`TIMEOUT`、`USAGE_LIMIT`、
  `LLM_ERROR`、`NO_RESULT`。
- 失败/超时/取消轮次用 `capture_run_messages` 按本次 `run_id` 提取有效消息，
  `repair_messages` 配对缺失回执。中断原因只经下一轮首次请求的 `<system-reminder>` 提供，
  不追加玩家输入，也不附带行动建议。只有成功才写最终回答。
  `partial_text` 只进入审计（`status=error` +
  `output_text`）。同一玩家在原会话中追问时，通过 `prev_error` 临时提供中断原因；轨迹未保存时才附脱敏的请求和补充。
  未送达补充由队列处理，不能一边当背景注入一边续跑。
  回归见 `tests/test_error_feedback.py`：先成功完成 A，再让 B 超时，检查“继续”对应的首次
  模型请求里能识别 B。只断言有 `TIMEOUT` 或进度表有记录，无法证明模型知道 B 是什么。
- `host.*` 能力失败返回 `{"ok": false, "error": {"code", "message"}}`，错误 code 稳定、
  面向程序而非用户原文。`host.command.request` 是例外：返回
  `{"ok": false, "reason", "message"}`，因为 `ctx.cmd` 按 `reason` 分支。
- 动态 JS 结果使用 `DynamicCodeStatus`：`executed` / `failed` / `cancelled` / `rejected` /
  `disabled` / `unavailable` / `unknown`。请求超时、派发后断线或回执无法关联时用
  `unknown`，不自动重试。远端明确拒绝要保留 `remote_receipt`，不能记为本地未发送。
  入口已执行但业务失败时保留可能的世界副作用及持久化证据。

## 按边界处理

- 配置加载在 CLI 启动边界失败：`cli.py` 将 `FileNotFoundError` / `ValueError` 转成指出
  `config.json` 或环境变量名的 CLI 输出；不要静默使用不完整默认值。
- Gateway 命令把内部失败转换成中文可行动提示，并通过 tellraw / 事件流发送；不要把
  Python traceback、密钥或内部 HTTP 响应原文发到游戏内。
- `run_agent` 只把最终 `AgentRunResultEvent` 当作成功。取消、模型超时、usage limit 和异常
  分别映射到明确的失败终态；模型流结束但没有最终结果时为 `NO_RESULT`，不得伪造成成功。
- 工具超时优先保留业务回执。通用超时由工具集返回结构化失败，保持调用 ID 配对、计入
  工具用量，不消耗参数纠错次数。不能改为从外层钩子抛 `ToolFailed`：框架只在工具集
  正常返回时增加工具用量，连续超时会绕过 `tool_calls_limit`。参见 `tests/test_tool_timeout.py`。
- `asyncio.CancelledError` 保持取消语义并执行清理；只有清理阶段的 best-effort 操作才可
  使用 `contextlib.suppress` 或受限的 `except`。
- 队列满 / 每玩家 pending 超限时返回 `busy`，由 Gateway 告知用户稍后重试；不要无限重试
  或阻塞 WebSocket 事件处理。
- 文本流发送失败时发一次 `text.failed` 并尝试 tellraw 兜底；完成帧只发一次
  `text.done` 与 usage。

## 外部状态未知

Minecraft 能力和网络调用可能已经触发外部副作用后才超时。工具结果必须区分「明确失败」和
「执行结果未知」，不要自动重复可能有副作用的操作。只读工具（如 `get_player_snapshot`）
同样要把 `unavailable` / `unsupported` / `error` 与真实快照分开，不把失败当成空数据。

## 不要这样处理

- 不要在底层模块 `except Exception: return None`，这会丢失失败原因并让上层误判为成功。
- 不要在日志中记录完整异常对象的敏感参数、Authorization header、API key 或完整 prompt。
- 不要为每个命令新增一套错误格式；优先复用 `SubmitResult` / `SessionResult` /
  `RunOutcome` / `error` 对象。
- 不要绕过 `sanitize_error` 把原始 provider 错误直接回显给玩家。

验证参考：[`tests/test_cli_config_validation.py`](../../../tests/test_cli_config_validation.py)、
[`tests/test_agent_minimal.py`](../../../tests/test_agent_minimal.py)、
[`tests/test_gateway_v2.py`](../../../tests/test_gateway_v2.py)。
