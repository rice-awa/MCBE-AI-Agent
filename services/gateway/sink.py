"""SDK ``ResponseSink`` that delivers outbound text to Minecraft.

MCBEWS/2 delivery (chunking, byte budget, throttling) belongs to the SDK.
The host only chooses the per-connection delivery adapter and forwards the
gateway's ``OutboundText`` / ``SystemNotification`` value objects.
"""

from __future__ import annotations

from mcbe_ws_sdk import (
    FlowControlSettings,
    McbeOutboundDelivery,
    OutboundText,
    SystemNotification,
)
from mcbe_ws_sdk.gateway.connection import ConnectionState


def build_outbound_delivery(
    state: ConnectionState,
    flow: FlowControlSettings,
    *,
    log_raw: bool = False,
) -> McbeOutboundDelivery | None:
    """Build an SDK delivery bound to ``state``; ``None`` without a send path.

    ``state.send_bulk`` keeps long tellraw/scriptevent chunks on the SDK's bulk
    lane instead of the request lane.
    """
    if state.send_payload is None:
        return None
    return McbeOutboundDelivery(
        connection_id=state.id,
        send_payload=state.send_payload,
        settings=flow,
        log_raw_payloads=log_raw,
        send_bulk=state.send_bulk,
    )


class HostResponseSink:
    """Deliver SDK response messages via ``McbeOutboundDelivery``."""

    def __init__(
        self,
        flow: FlowControlSettings,
        *,
        log_raw: bool = False,
    ) -> None:
        self._flow = flow
        self._log_raw = log_raw

    async def on_outbound_text(self, state: ConnectionState, message: OutboundText) -> None:
        delivery = build_outbound_delivery(state, self._flow, log_raw=self._log_raw)
        if delivery is not None:
            await delivery.send_outbound_text(message)

    async def on_system_notification(
        self,
        state: ConnectionState,
        message: SystemNotification,
    ) -> None:
        delivery = build_outbound_delivery(state, self._flow, log_raw=self._log_raw)
        if delivery is not None:
            await delivery.send_system_notification(message)


__all__ = ["HostResponseSink", "build_outbound_delivery"]
