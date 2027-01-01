"""Gateway 的动态 JS 回执语义：区分本地拒绝、远端回执和未决结果。"""

from __future__ import annotations

from typing import Any

from mcbe_ws_sdk import (
    FrameTooLargeError,
    NegotiationError,
    RemoteCallError,
    RequestClosedError,
    RequestLimitError,
    RequestTimeoutError,
    SendClosedError,
    SendQueueFullError,
)

from config.logging import get_logger
from services.agent.contracts import (
    DynamicCodeOutcome,
    DynamicCodeStatus,
)
from services.agent.dynamic_js.public import deployment_capacity, public
from services.gateway.agent_gateway import addon_error_code, addon_error_message
from services.gateway.dynamic_transport import Receipt

logger = get_logger(__name__)
# Envelope reasons that mean "the addon could not run this now", not "your code
# was refused".
_ENVELOPE_UNAVAILABLE_REASONS = frozenset(
    {"WORLD_NOT_READY", "EVAL_UNAVAILABLE", "BUSY"}
)
#: 存储状态无法确认时，请求可能已经落盘；必须按未知处理，不能当拒绝重放。
_ENVELOPE_UNKNOWN_REASONS = frozenset({"STORAGE_STATE_UNKNOWN"})
_REMOTE_UNAVAILABLE_CODES = frozenset(
    {"UNSUPPORTED_METHOD", "UNSUPPORTED_CAPABILITY"}
)
_REMOTE_REJECTED_CODES = frozenset(
    {
        "GUARD_REJECTED",
        "INVALID_PARAMS",
        "INVALID_REQUEST",
        "LIMIT_EXCEEDED",
    }
)


def _string(value: object) -> str:
    return value if isinstance(value, str) else ""


def _string_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str))


def _integer(value: object) -> int:
    return value if type(value) is int else 0


def _envelope_reason(result: dict[str, object]) -> str:
    return _string(result.get("reason"))


def _status_for_envelope(reason: str, code: str) -> DynamicCodeStatus:
    if reason in _ENVELOPE_UNKNOWN_REASONS or code in _ENVELOPE_UNKNOWN_REASONS:
        return DynamicCodeStatus.UNKNOWN
    if reason in _ENVELOPE_UNAVAILABLE_REASONS:
        return DynamicCodeStatus.UNAVAILABLE
    if code in _REMOTE_UNAVAILABLE_CODES:
        return DynamicCodeStatus.UNAVAILABLE
    return DynamicCodeStatus.REJECTED


def _status_for_remote_code(code: str) -> tuple[DynamicCodeStatus, str]:
    if code == "TIMEOUT":
        return DynamicCodeStatus.UNKNOWN, "TIMEOUT"
    if code in _REMOTE_UNAVAILABLE_CODES:
        return DynamicCodeStatus.UNAVAILABLE, code
    if code in _REMOTE_REJECTED_CODES:
        return DynamicCodeStatus.REJECTED, code
    return DynamicCodeStatus.UNKNOWN, code or "REMOTE_ERROR"


def _failure(
    status: DynamicCodeStatus, reason: str, message: str, *, remote: bool = False,
) -> DynamicCodeOutcome:
    unknown = status is DynamicCodeStatus.UNKNOWN
    return DynamicCodeOutcome(
        status=status, reason=reason, message=message,
        data={"remote_receipt": True} if remote else None,
        execution_phase="unknown" if unknown else "not_started",
        side_effects="possible" if unknown else "none",
    )


def _request_failure(report: Receipt, error: Exception) -> DynamicCodeOutcome:
    if isinstance(error, (RequestTimeoutError, TimeoutError)):
        report.receipt = "timeout"
        return _failure(DynamicCodeStatus.UNKNOWN, "TIMEOUT", "等待执行结果超时。")
    if isinstance(error, RequestClosedError):
        report.receipt = "closed"
        return _failure(DynamicCodeStatus.UNKNOWN, "REQUEST_CLOSED", "连接断开。")
    if isinstance(error, NegotiationError):
        return _failure(DynamicCodeStatus.UNAVAILABLE, "UNAVAILABLE", "动态 JS 能力当前不可用。")
    if isinstance(error, RemoteCallError):
        report.receipt = "handled"
        status, reason = _status_for_remote_code(_string(error.code))
        return _failure(status, reason, error.message or "动态 JS 请求失败。", remote=True)
    if isinstance(error, FrameTooLargeError):
        return _failure(DynamicCodeStatus.REJECTED, "FRAME_TOO_LARGE",
                        "代码超过传输字节预算，未发送。")
    if isinstance(error, (RequestLimitError, SendQueueFullError, SendClosedError)):
        return _failure(DynamicCodeStatus.UNAVAILABLE, type(error).__name__,
                        "请求未能发送，动态 JS 能力暂不可用。")
    logger.warning("dynamic_js_request_failed", error_type=type(error).__name__)
    return _failure(DynamicCodeStatus.UNKNOWN, "REQUEST_FAILED", "动态 JS 请求失败。")


_DEPLOYMENT_ERRORS = {
    "STORAGE_BUDGET_EXCEEDED": "世界持久部署空间不足。",
    "STORAGE_STATE_UNKNOWN": "持久化状态未知（STORAGE_STATE_UNKNOWN），请先核查世界部署，勿盲目重试。",
    "STORAGE_WRITE_FAILED": "世界部署存储写入失败。",
    "STORAGE_INVALID": "世界部署存储无法读取，请检查存档。",
}


def interpret(
    report: Receipt, kind: str, *, workspace: bool,
) -> tuple[dict[str, Any] | None, DynamicCodeOutcome]:
    """把 SDK 错误和 Addon 信封映射到工具终态，成功的发布仍须核实关联。"""
    if report.error is not None:
        return None, _request_failure(report, report.error)
    response = report.response
    result = response.get("result") if isinstance(response, dict) else None
    if (
        not isinstance(result, dict) or type(result.get("ok")) is not bool
        or (not result["ok"] and not (
            _envelope_reason(result) or addon_error_code(result) or result.get("phase")
        ))
    ):
        report.receipt = "invalid"
        return None, _failure(DynamicCodeStatus.UNKNOWN, "INVALID_RESPONSE",
                              "附加包返回了无法识别的动态 JS 结果。")
    report.receipt = "handled"
    if result["ok"]:
        return result, DynamicCodeOutcome(status=DynamicCodeStatus.EXECUTED)

    frames = _string_tuple(result.get("frames"))
    logs = _string_tuple(result.get("logs"))
    reason = _envelope_reason(result)
    envelope_code = addon_error_code(result)
    status = _status_for_envelope(reason, envelope_code)
    message = addon_error_message(result, _string(result.get("message")).strip())
    phase = _string(result.get("phase")) or "not_started"
    side_effects = _string(result.get("side_effects")) or (
        "possible" if phase in {"running", "completed"} else "none"
    )
    # Order matters: an execution-budget timeout arrives with
    # ``phase="running"`` and must not fall into the completed/failed
    # branch.  It is a real receipt that says "started, outcome unknown".
    if kind == "execute" and (
        envelope_code == "EXECUTION_TIMEOUT" or reason == "EXECUTION_TIMEOUT"
    ):
        status = DynamicCodeStatus.UNKNOWN
        phase = "unknown"
        side_effects = "possible"
        message = message or "脚本执行超时。"
    elif kind == "execute" and envelope_code == "CANCELLED":
        status = DynamicCodeStatus.CANCELLED
    elif kind == "execute" and phase in {"running", "completed"}:
        status = DynamicCodeStatus.FAILED
    elif envelope_code in {"TIMEOUT", "CANCELLED"} or reason in {"TIMEOUT", "EXECUTION_TIMEOUT"}:
        status = DynamicCodeStatus.UNKNOWN
        phase = "unknown"
        side_effects = "possible"
    reason = reason or envelope_code
    if workspace and phase in {"running", "completed"}:
        status = (DynamicCodeStatus.UNKNOWN if reason in {"ENTRY_TIMEOUT", "STORAGE_STATE_UNKNOWN"}
                  else DynamicCodeStatus.FAILED)
        side_effects = "possible"
    if kind.startswith("deployment_"):
        # 共享存储的异常、运行实例和嵌套 details 不属于请求者的公开回执。
        data = public(result, (
            "deployment_id", "version", "phase", "side_effects", "previous_verified", "persisted",
        ))
        if reason in _DEPLOYMENT_ERRORS:
            message = _DEPLOYMENT_ERRORS[reason]
            if reason == "STORAGE_BUDGET_EXCEEDED":
                data.update(deployment_capacity(result))
                if not workspace:
                    message += "请先查看世界部署列表。"
        elif workspace and result.get("persisted") is True and phase == "completed":
            message = "新版本激活失败。"
        logs = frames = ()
    else:
        data = {key: value for key, value in result.items() if key not in {"logs", "frames", "error"}}
    if not message:
        message = {
            DynamicCodeStatus.UNKNOWN: reason,
            DynamicCodeStatus.FAILED: "工作区入口执行失败。" if workspace else "脚本执行失败。",
            DynamicCodeStatus.UNAVAILABLE: "动态 JS 能力当前不可用。",
            DynamicCodeStatus.CANCELLED: "脚本执行已取消。",
            DynamicCodeStatus.REJECTED: "附加包拒绝了动态 JS 请求。",
        }[status]
    return None, DynamicCodeOutcome(
        status=status,
        logs=logs,
        frames=frames,
        reason=reason,
        message=message,
        execution_phase=phase,
        side_effects=side_effects,
        data={**data, "remote_receipt": True},
    )
