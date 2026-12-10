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

# 在线玩家的持久化令牌在剩余寿命不足窗口时换发，保证长时间在线后重连仍可自动恢复。
RENEWAL_WINDOW_MIN_SECONDS = 30.0
RENEWAL_INTERVAL_MIN_SECONDS = 5.0
RENEWAL_INTERVAL_MAX_SECONDS = 60.0


def token_renewal_window(expiration_seconds: int) -> float:
    """返回在线令牌的续期窗口（秒）：剩余寿命低于它时换发。"""

    return max(RENEWAL_WINDOW_MIN_SECONDS, max(1, expiration_seconds) / 2.0)


def token_renewal_interval(expiration_seconds: int) -> float:
    """返回在线续期循环的检查间隔（秒），按令牌寿命自适应。"""

    window = token_renewal_window(expiration_seconds)
    return max(
        RENEWAL_INTERVAL_MIN_SECONDS,
        min(RENEWAL_INTERVAL_MAX_SECONDS, window / 2.0),
    )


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


def is_admin(settings: Settings, player_name: str) -> bool:
    """``dev_mode`` makes everyone an admin; otherwise ``auth.admins`` decides."""

    if settings.dev_mode:
        return True
    name = player_name.strip().casefold()
    if not name:
        return False
    return any(
        name == admin.strip().casefold() for admin in settings.auth.admins
    )


__all__ = [
    "ensure_authenticated",
    "is_admin",
    "token_renewal_interval",
    "token_renewal_window",
]
