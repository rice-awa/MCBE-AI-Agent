"""JWT 认证处理器（按玩家持久化）。

令牌绑定玩家名（``sub``），因此同一条 WebSocket 连接上的不同玩家各自持有
自己的认证状态。持久化文件格式为::

    {
      "version": 2,
      "players": {
        "Alice": {"token": "...", "updated_at": "2026-12-05T00:00:00+00:00"}
      }
    }

旧的 ``[{uuid, token}, ...]`` 列表格式属于按连接索引的令牌，无法跨重连恢复，
加载时直接忽略（不迁移）。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import jwt

from config.logging import get_logger
from config.settings import Settings

logger = get_logger(__name__)

_TOKEN_FILE_VERSION = 2


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class JWTHandler:
    """按玩家签发、校验并持久化 JWT。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.secret_key = settings.jwt_secret
        self.expiration = settings.jwt_expiration
        self.default_password = settings.default_password
        self.token_file = Path(settings.storage.tokens_file)
        self._algorithm = settings.jwt_algorithm
        self._players: dict[str, dict[str, str]] = {}
        self._load_tokens()

    # -- password ------------------------------------------------------------

    @staticmethod
    def hash_password(password: str) -> str:
        """对密码进行哈希处理。"""
        return hashlib.sha256(password.encode()).hexdigest()

    def verify_password(self, provided_password: str) -> bool:
        """常量时间比较提供的密码与配置密码。"""
        if not isinstance(provided_password, str):
            return False
        return hmac.compare_digest(
            self.hash_password(provided_password),
            self.hash_password(self.default_password),
        )

    # -- token lifecycle -----------------------------------------------------

    def issue(self, player_name: str) -> str:
        """为玩家签发绑定 ``sub`` 的 JWT。"""
        name = player_name.strip()
        now = time.time()
        payload = {
            "sub": name,
            "iat": now,
            "exp": now + self.expiration,
            "jti": uuid4().hex,
        }
        token = jwt.encode(payload, self.secret_key, algorithm=self._algorithm)
        logger.debug("token_generated", player_name=name)
        return token

    def verify(self, player_name: str, token: str) -> bool:
        """校验签名、过期时间与 ``sub`` 是否匹配指定玩家。"""
        name = player_name.strip()
        if not name or not isinstance(token, str) or not token:
            return False
        try:
            payload = jwt.decode(
                token, self.secret_key, algorithms=[self._algorithm]
            )
        except jwt.ExpiredSignatureError:
            logger.debug("token_expired", player_name=name)
            return False
        except jwt.InvalidTokenError:
            logger.debug("token_invalid", player_name=name)
            return False
        return payload.get("sub") == name

    def remember(self, player_name: str, token: str) -> bool:
        """保存玩家令牌并立即落盘；返回是否真正写入磁盘。"""
        name = player_name.strip()
        if not name or not token:
            return False
        self._players[name] = {"token": token, "updated_at": _now_iso()}
        if not self._save_tokens():
            logger.warning("token_persist_failed", player_name=name)
            return False
        logger.info("token_saved", player_name=name)
        return True

    def restore(self, player_name: str) -> str | None:
        """返回该玩家持久化的令牌（不校验是否过期）。"""
        entry = self._players.get(player_name.strip())
        if entry is None:
            return None
        token = entry.get("token")
        return token or None

    def refresh(self, player_name: str) -> str | None:
        """滑动续期：令牌仍有效时签发并保存新令牌。"""
        token = self.restore(player_name)
        if token is None or not self.verify(player_name, token):
            return None
        renewed = self.issue(player_name)
        self.remember(player_name, renewed)
        logger.debug("token_refreshed", player_name=player_name.strip())
        return renewed

    def renew_if_due(self, player_name: str, *, min_remaining: float) -> bool:
        """在线续期：令牌剩余寿命不足 ``min_remaining`` 秒时换发新令牌。

        调用方已确认该玩家在当前连接上处于登录状态，因此以在线会话为准：
        即使持久化令牌已经过期，只要 ``sub`` 仍匹配，也可以换发。返回是否
        真正签发并落盘了新令牌。
        """

        name = player_name.strip()
        token = self.restore(name)
        if token is None:
            return False
        try:
            payload = jwt.decode(
                token,
                self.secret_key,
                algorithms=[self._algorithm],
                options={"verify_exp": False},
            )
        except jwt.InvalidTokenError:
            return False
        if payload.get("sub") != name:
            return False
        expires_at = payload.get("exp")
        if not isinstance(expires_at, (int, float)):
            return False
        if expires_at - time.time() > min_remaining:
            return False
        renewed = self.issue(name)
        if not self.remember(name, renewed):
            logger.warning("token_renew_failed", player_name=name)
            return False
        logger.debug("token_renewed", player_name=name)
        return True

    def forget(self, player_name: str) -> None:
        """删除玩家的持久化令牌。"""
        name = player_name.strip()
        if self._players.pop(name, None) is not None:
            self._save_tokens()
            logger.info("token_removed", player_name=name)

    def cleanup_expired(self) -> int:
        """删除所有已过期令牌，返回清理数量。"""
        expired = [
            name
            for name, entry in self._players.items()
            if not self.verify(name, entry.get("token", ""))
        ]
        for name in expired:
            del self._players[name]
        if expired:
            self._save_tokens()
            logger.info("tokens_cleaned", removed=len(expired))
        return len(expired)

    # -- persistence ---------------------------------------------------------

    def _load_tokens(self) -> None:
        if not self.token_file.exists():
            with suppress(OSError):
                self.token_file.parent.mkdir(parents=True, exist_ok=True)
            return

        try:
            raw: Any = json.loads(self.token_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("load_tokens_error", error_type=type(exc).__name__)
            return

        if isinstance(raw, list):
            # Old format: ``[{"uuid": ..., "token": ...}, ...]`` keyed by a
            # WebSocket connection UUID, which never survives a reconnect.
            logger.warning(
                "legacy_tokens_ignored",
                message="uuid-keyed token file is no longer supported",
            )
            self._players = {}
            return

        if not isinstance(raw, dict) or raw.get("version") != _TOKEN_FILE_VERSION:
            logger.warning("tokens_format_unknown")
            self._players = {}
            return

        players = raw.get("players")
        if not isinstance(players, dict):
            logger.warning("tokens_players_invalid")
            self._players = {}
            return

        cleaned: dict[str, dict[str, str]] = {}
        for name, entry in players.items():
            if (
                isinstance(name, str)
                and name
                and isinstance(entry, dict)
                and isinstance(entry.get("token"), str)
                and entry["token"]
            ):
                cleaned[name] = {
                    "token": entry["token"],
                    "updated_at": str(entry.get("updated_at") or ""),
                }
        self._players = cleaned
        logger.info("tokens_loaded", count=len(cleaned))

    def _save_tokens(self) -> bool:
        """原子写入令牌文件；失败时返回 False 并清理临时文件。"""

        temp_path = self.token_file.with_name(
            f".{self.token_file.name}.{os.getpid()}.tmp"
        )
        try:
            self.token_file.parent.mkdir(parents=True, exist_ok=True)
            with open(temp_path, "w", encoding="utf-8") as handle:
                json.dump(
                    {"version": _TOKEN_FILE_VERSION, "players": self._players},
                    handle,
                    ensure_ascii=False,
                    indent=2,
                )
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.token_file)
        except OSError as exc:
            logger.error("save_tokens_error", error_type=type(exc).__name__)
            with suppress(OSError):
                temp_path.unlink(missing_ok=True)
            return False
        logger.debug("tokens_saved", count=len(self._players))
        return True


__all__ = ["JWTHandler"]
