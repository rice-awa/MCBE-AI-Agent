"""导出批次结束时保存账本；旧轮次或迟到的更新只需补算一次。"""

from __future__ import annotations

from typing import Any

from tools.audit.store import AuditStore
from tools.audit.trajectory import build_trajectory_response


def request_spans(
    store: AuditStore, request: dict[str, Any], *, ledger: bool = False,
) -> list[dict[str, Any]]:
    trace_id = request.get("trace_id")
    if not trace_id:
        return []
    return [span for span in store.get_spans(trace_id, ledger=ledger)
            if span.get("request_id") in (None, request["id"])]


def load_ledger(
    store: AuditStore, request_id: str, *, finished_only: bool = False,
) -> dict[str, Any] | None:
    revision, saved = store.get_ledger(request_id)
    if saved is not None or (finished_only and revision is None):
        return saved
    request = store.get_request(request_id, ledger=True)
    if request is None:
        return None
    payload = build_trajectory_response(
        request, request_spans(store, request, ledger=True), request.get("input_messages_json"),
        store.trajectory_events(request_id), ledger=True,
    )
    if revision is not None:
        store.save_ledger(request_id, revision, payload)
    return payload
