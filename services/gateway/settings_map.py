"""Map host ``Settings`` onto mcbe-ws-sdk gateway configuration types.

MCBEWS/2 owns the wire protocol, negotiation, chunking and delivery.  This
module only translates the host's plain configuration values into the SDK's
frozen value objects; it never imports V1 profiles or addon bridge types.
"""

from __future__ import annotations

from mcbe_ws_sdk import (
    CommandRegistry,
    DispatchSettings,
    FlowControlSettings,
    GatewaySettings,
    MessageSurfaceConfig,
    SendSchedulerSettings,
    WebsocketTransportConfig,
)

from config.settings import Settings

_DELAY_KINDS = frozenset({"tellraw", "scriptevent"})


def _chunk_delays(settings: Settings) -> dict[str, float]:
    """Keep only the delay kinds MCBEWS/2 delivery understands."""
    delays = settings.flow_control.chunk_delays
    return {
        kind: float(delay)
        for kind, delay in delays.items()
        if kind in _DELAY_KINDS
    }


def build_gateway_settings(settings: Settings) -> GatewaySettings:
    """Build SDK ``GatewaySettings`` from host application settings."""
    flow_control = settings.flow_control
    flow = FlowControlSettings(
        command_line_byte_budget=flow_control.command_line_byte_budget,
        max_chunk_content_length=flow_control.max_chunk_content_length,
        chunk_sentence_mode=flow_control.chunk_sentence_mode,
        chunk_delays=_chunk_delays(settings),
    )
    websocket = WebsocketTransportConfig(
        host=settings.host,
        port=settings.port,
        ping_interval=float(settings.websocket.ping_interval),
        ping_timeout=float(settings.websocket.ping_timeout),
        close_timeout=float(settings.websocket.close_timeout),
        max_size=settings.websocket.max_size,
        max_queue=settings.websocket.max_queue,
    )
    return GatewaySettings(
        flow=flow,
        websocket=websocket,
        dispatch=DispatchSettings(),
        send=SendSchedulerSettings(),
    )


def build_command_registry(settings: Settings) -> CommandRegistry:
    """Construct the SDK ``CommandRegistry`` from ``settings.minecraft.commands``."""
    return CommandRegistry(commands_config=settings.minecraft.command_registry_config())


def build_message_surface(settings: Settings) -> MessageSurfaceConfig:
    """Map host presentation strings onto the SDK message surface."""
    mc = settings.minecraft
    return MessageSurfaceConfig(
        welcome_message_template=mc.welcome_message_template,
        error_prefix=mc.error_prefix,
        info_prefix=mc.info_prefix,
        success_prefix=mc.success_prefix,
        error_color=mc.error_color,
        info_color=mc.info_color,
        success_color=mc.success_color,
    )


__all__ = [
    "build_command_registry",
    "build_gateway_settings",
    "build_message_surface",
]
