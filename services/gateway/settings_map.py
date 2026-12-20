"""Map host ``Settings`` onto mcbe-ws-sdk gateway configuration types.

MCBEWS/2 owns the wire protocol, negotiation, chunking and delivery.  This
module only translates the host's plain configuration values into the SDK's
frozen value objects; it never imports V1 profiles or addon bridge types.
"""

from __future__ import annotations

import ssl
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from mcbe_ws_sdk import (
    CommandRegistry,
    DispatchSettings,
    FlowControlSettings,
    GatewaySettings,
    MessageSurfaceConfig,
    SendSchedulerSettings,
    WebsocketTransportConfig,
)

from config.logging import get_logger
from config.settings import SUPPORTED_COMMAND_TYPES, CommandNode, ServerTLSConfig, Settings

logger = get_logger(__name__)

_DELAY_KINDS = frozenset({"tellraw", "scriptevent"})


class TLSConfigurationError(ValueError):
    """The configured certificate and private key could not be loaded."""


def _server_tls_context(tls: ServerTLSConfig) -> ssl.SSLContext | None:
    if not tls.enabled:
        return None
    assert tls.cert_file is not None and tls.key_file is not None
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    try:
        # An explicit empty password prevents OpenSSL from prompting during startup.
        context.load_cert_chain(tls.cert_file, tls.key_file, password=b"")
    except (OSError, ValueError) as exc:
        raise TLSConfigurationError(
            f"无法加载 server.tls.cert_file / server.tls.key_file：{exc}"
        ) from exc
    return context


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
        ssl_context=_server_tls_context(settings.server.tls),
    )
    return GatewaySettings(
        flow=flow,
        websocket=websocket,
        dispatch=DispatchSettings(),
        send=SendSchedulerSettings(),
    )


@dataclass(frozen=True, slots=True)
class _CompiledCommand:
    """One command node expanded into every alias combination along its path."""

    prefixes: tuple[str, ...]
    type: str
    description: str
    usage: str | None
    depth: int


def _walk_command_node(
    node: CommandNode,
    parent_prefixes: tuple[str, ...],
    path: tuple[str, ...],
    depth: int,
    collected: list[_CompiledCommand],
) -> None:
    if parent_prefixes:
        prefixes = tuple(
            f"{parent} {alias}" for parent in parent_prefixes for alias in node.aliases
        )
    else:
        prefixes = tuple(node.aliases)

    label = " ".join((*path, node.aliases[0]))
    if node.type is not None:
        if node.type in SUPPORTED_COMMAND_TYPES:
            collected.append(
                _CompiledCommand(
                    prefixes=prefixes,
                    type=node.type,
                    description=node.description,
                    usage=node.usage,
                    depth=depth,
                )
            )
        else:
            # Old local configs may still carry removed command types; never
            # register them, but keep their supported children if any.
            logger.warning(
                "command_node_type_unsupported",
                command_type=node.type,
                command=label,
            )

    for child in node.children.values():
        _walk_command_node(
            child,
            prefixes,
            (*path, node.aliases[0]),
            depth + 1,
            collected,
        )


def compile_command_tree(
    tree: Mapping[str, CommandNode],
) -> dict[str, dict[str, Any]]:
    """Expand a hierarchical command tree into the SDK's flat prefix table.

    Every ``root alias × child alias × …`` combination becomes its own primary
    prefix.  Entries are ordered deepest-first and, within the same depth,
    longest-first so the SDK's insertion-order matcher resolves
    ``AI 对话 new`` before ``AI 对话`` and ``AI 对话`` before ``AI``.
    Duplicate prefixes are a configuration error.
    """

    collected: list[_CompiledCommand] = []
    for node in tree.values():
        _walk_command_node(node, (), (), 1, collected)

    collected.sort(
        key=lambda item: (-item.depth, -max(len(prefix) for prefix in item.prefixes))
    )

    compiled: dict[str, dict[str, Any]] = {}
    for item in collected:
        for prefix in item.prefixes:
            if prefix in compiled:
                raise ValueError(f"duplicate command prefix: {prefix}")
            compiled[prefix] = {
                "type": item.type,
                "aliases": [],
                "description": item.description,
                "usage": item.usage,
            }
    return compiled


def build_command_registry(settings: Settings) -> CommandRegistry:
    """Construct the SDK ``CommandRegistry`` from the compiled command tree."""
    return CommandRegistry(
        commands_config=compile_command_tree(settings.minecraft.command_tree)
    )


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
    "compile_command_tree",
]
