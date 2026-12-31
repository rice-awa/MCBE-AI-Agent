"""一次动态脚本 RPC 的原始响应、超时与定向取消。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from mcbe_ws_sdk import RequestTimeoutError, V2Bridge

_CANCEL_TIMEOUT_SECONDS = 2.0


@dataclass(frozen=True, slots=True)
class Cancellation:
    outcome: str
    elapsed_ms: float
    reason: str = ""


@dataclass(slots=True)
class Receipt:
    response: object = None
    error: Exception | None = None
    request_bytes: int | None = None
    response_bytes: int | None = None
    receipt: str | None = None
    cancel: Cancellation | None = None
    round_trip_ms: float | None = None

    def timing(self) -> dict[str, object]:
        fields = {name: value for name in ("request_bytes", "response_bytes", "receipt")
                  if (value := getattr(self, name)) is not None}
        if self.cancel is not None:
            fields.update(cancel_outcome=self.cancel.outcome, cancel_ms=self.cancel.elapsed_ms)
        elif self.error is not None or self.receipt == "invalid":
            fields["cancel_outcome"] = "not_sent"
        return fields


class DynamicCodeTransport:
    def __init__(self, bridge: V2Bridge) -> None:
        self._bridge = bridge
        self._watchers: set[asyncio.Task[Any]] = set()

    def _track(self, task: asyncio.Task[Any]) -> None:
        self._watchers.add(task)
        task.add_done_callback(self._watchers.discard)

    async def query(
        self, connection_id: UUID, method: str, params: dict[str, object],
    ) -> Receipt:
        """只读核验由调用方统一限时，取消必须直接传到桥。"""
        try:
            return Receipt(response=await self._bridge.request(connection_id, method, params))
        except Exception as exc:
            return Receipt(error=exc)

    async def request(
        self, connection_id: UUID, method: str, params: dict[str, object], *,
        deadline: float, execution_id: str = "",
        on_cancel: Callable[[Cancellation], Awaitable[None]] | None = None,
        report: Receipt | None = None,
    ) -> Receipt:
        observed = report or Receipt()
        if report is not None:
            observed.request_bytes = len(json.dumps(params).encode("utf-8"))
        started = time.monotonic()
        task = asyncio.create_task(self._bridge.request(connection_id, method, params))

        async def cancel(wire_id: str = "") -> Cancellation:
            result = await self._cancel(connection_id, execution_id, wire_id)
            if on_cancel is not None:
                await on_cancel(result)
            return result

        async def observe(first: asyncio.Task[Cancellation] | None) -> None:
            try:
                await task
            except RequestTimeoutError as exc:
                # 只在首发明确未命中时用 SDK 线 ID 补发。成功或失败均不并发重发。
                if first is not None and (await first).outcome == "miss":
                    await cancel(exc.request_id)
            except Exception:  # 已交付未知状态；消费迟到异常，不改写终态。
                return

        def detach() -> asyncio.Task[Cancellation] | None:
            first = asyncio.create_task(cancel()) if execution_id else None
            if first is not None:
                self._track(first)
            self._track(asyncio.create_task(observe(first)))
            return first

        try:
            done, _ = await asyncio.wait({task}, timeout=deadline)
        except asyncio.CancelledError:
            if not task.done():
                detach()
            elif not task.cancelled():
                task.exception()
            raise

        observed.round_trip_ms = round((time.monotonic() - started) * 1000, 2)
        if not done:
            observed.error = TimeoutError()
            if first := detach():
                observed.cancel = await asyncio.shield(first)
            return observed

        try:
            observed.response = task.result()
        except RequestTimeoutError as exc:
            observed.error = exc
            if execution_id:
                observed.cancel = await cancel(exc.request_id)
        except Exception as exc:
            observed.error = exc
        if report is not None and isinstance(observed.response, dict):
            observed.response_bytes = len(json.dumps(observed.response).encode("utf-8"))
        return observed

    async def _cancel(self, connection_id: UUID, execution_id: str, wire_id: str) -> Cancellation:
        params = {
            "id": wire_id if isinstance(wire_id, str) and wire_id else execution_id,
            "request_id": execution_id,
        }
        started = time.monotonic()
        try:
            response = await asyncio.wait_for(
                self._bridge.request(connection_id, "eval_cancel", params),
                timeout=_CANCEL_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            return Cancellation("failed", round((time.monotonic() - started) * 1000, 2),
                                type(exc).__name__)
        elapsed = round((time.monotonic() - started) * 1000, 2)
        result = response.get("result") if isinstance(response, dict) else None
        if not isinstance(result, dict) or type(result.get("cancelled")) is not bool:
            return Cancellation("failed", elapsed, "INVALID_CANCEL_RESPONSE")
        return Cancellation("hit" if result["cancelled"] else "miss", elapsed)
