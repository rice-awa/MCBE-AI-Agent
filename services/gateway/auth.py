"""Shared per-player authentication entry point.

All inbound surfaces (in-game commands/chat, ``host.chat.submit`` and
``host.session.request``) resolve authentication through this one helper so a
reconnect restores a persisted player token and sliding renewal happens in a
single place.
"""

from __future__ import annotations

from config.settings import Settings
from core.session import PlayerRuntime
from services.auth.jwt_handler import JWTHandler


def ensure_authenticated(
    *,
    settings: Settings,
    jwt_handler: JWTHandler,
    runtime: PlayerRuntime,
    player_name: str,
) -> bool:
    """Return whether ``player_name`` is authenticated, restoring if possible.

    Order: already authenticated → ``dev_mode`` bypass → a persisted,
    non-expired token bound to this player (then refresh it).  A missing or
    expired token leaves the player unauthenticated.
    """

    if runtime.authenticated:
        return True
    if settings.dev_mode:
        runtime.authenticated = True
        return True

    token = jwt_handler.restore(player_name)
    if token is not None and jwt_handler.verify(player_name, token):
        runtime.authenticated = True
        jwt_handler.refresh(player_name)
        return True
    return False


__all__ = ["ensure_authenticated"]
