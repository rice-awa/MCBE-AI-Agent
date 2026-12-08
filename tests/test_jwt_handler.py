"""JWTHandler 测试：按玩家签发、校验、持久化与滑动续期。"""

from __future__ import annotations

import json
from pathlib import Path

import jwt as pyjwt

from config.settings import Settings
from services.auth.jwt_handler import JWTHandler


def _handler(
    tmp_path: Path, *, expiration: int = 1800
) -> tuple[JWTHandler, Settings]:
    settings = Settings()
    settings.auth.jwt_expiration = expiration
    settings.storage.tokens_file = tmp_path / "tokens.json"
    return JWTHandler(settings), settings


def _expired_token(settings: Settings, player_name: str = "Alice") -> str:
    return pyjwt.encode(
        {"sub": player_name, "exp": 1, "iat": 1},
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )


def test_jwt_algorithm_default() -> None:
    assert Settings().jwt_algorithm == "HS256"


def test_issue_token_uses_configured_algorithm(tmp_path: Path) -> None:
    handler, _settings = _handler(tmp_path)
    token = handler.issue("Alice")

    header = pyjwt.get_unverified_header(token)
    assert header["alg"] == "HS256"
    assert handler.verify("Alice", token) is True


def test_issue_binds_player_name_in_subject(tmp_path: Path) -> None:
    handler, settings = _handler(tmp_path)
    token = handler.issue("Alice")

    payload = pyjwt.decode(
        token, settings.jwt_secret, algorithms=[settings.jwt_algorithm]
    )
    assert payload["sub"] == "Alice"
    assert payload["jti"]


def test_verify_rejects_wrong_player_tampered_and_invalid_tokens(
    tmp_path: Path,
) -> None:
    handler, _settings = _handler(tmp_path)
    token = handler.issue("Alice")

    assert handler.verify("Bob", token) is False
    assert handler.verify("Alice", token + "x") is False
    assert handler.verify("Alice", "invalid.token.here") is False
    assert handler.verify("", token) is False
    assert handler.verify("Alice", "") is False


def test_verify_rejects_expired_token(tmp_path: Path) -> None:
    handler, settings = _handler(tmp_path)
    expired = _expired_token(settings, "Alice")

    assert handler.verify("Alice", expired) is False


def test_verify_password(tmp_path: Path) -> None:
    handler, settings = _handler(tmp_path)

    assert handler.verify_password(settings.default_password) is True
    assert handler.verify_password("definitely-wrong") is False
    assert handler.verify_password(None) is False  # type: ignore[arg-type]


def test_remember_persists_v2_format_atomically(tmp_path: Path) -> None:
    handler, settings = _handler(tmp_path)
    token = handler.issue("Alice")
    assert handler.remember("Alice", token) is True

    path = Path(settings.storage.tokens_file)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["version"] == 2
    assert raw["players"]["Alice"]["token"] == token
    assert raw["players"]["Alice"]["updated_at"]

    # No temporary files leak out of the atomic write.
    assert [item.name for item in tmp_path.iterdir()] == ["tokens.json"]


def test_remember_reports_failed_persistence(tmp_path: Path) -> None:
    # Point the token path at a directory so the atomic replace fails with OSError.
    blocked = tmp_path / "tokens.json"
    blocked.mkdir()
    settings = Settings()
    settings.storage.tokens_file = blocked
    handler = JWTHandler(settings)

    assert handler.remember("Alice", handler.issue("Alice")) is False
    # No temporary file leaks out of the failed write.
    assert [item.name for item in tmp_path.iterdir()] == ["tokens.json"]


def test_tokens_survive_a_new_handler_instance(tmp_path: Path) -> None:
    handler, settings = _handler(tmp_path)
    token = handler.issue("Alice")
    handler.remember("Alice", token)

    reloaded = JWTHandler(settings)
    assert reloaded.restore("Alice") == token
    assert reloaded.verify("Alice", token) is True


def test_restore_and_forget_are_per_player(tmp_path: Path) -> None:
    handler, settings = _handler(tmp_path)
    handler.remember("Alice", handler.issue("Alice"))
    handler.remember("Bob", handler.issue("Bob"))

    assert handler.restore("Alice") is not None
    assert handler.restore("Bob") is not None
    assert handler.restore("Carol") is None

    handler.forget("Alice")
    assert handler.restore("Alice") is None
    assert handler.restore("Bob") is not None

    reloaded = JWTHandler(settings)
    assert reloaded.restore("Alice") is None
    assert reloaded.restore("Bob") is not None


def test_refresh_issues_a_new_token_and_slides_expiry(tmp_path: Path) -> None:
    handler, settings = _handler(tmp_path)
    original = handler.issue("Alice")
    handler.remember("Alice", original)

    renewed = handler.refresh("Alice")
    assert renewed is not None
    assert renewed != original
    assert handler.verify("Alice", renewed) is True
    assert handler.restore("Alice") == renewed
    assert JWTHandler(settings).restore("Alice") == renewed


def test_refresh_returns_none_for_missing_or_expired_tokens(tmp_path: Path) -> None:
    handler, settings = _handler(tmp_path)

    assert handler.refresh("Alice") is None

    handler.remember("Alice", _expired_token(settings))
    assert handler.refresh("Alice") is None


def test_renew_if_due_rotates_only_near_expiry(tmp_path: Path) -> None:
    handler, settings = _handler(tmp_path)
    far = pyjwt.encode(
        {"sub": "Alice", "exp": 4_102_444_800, "iat": 1},
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    handler.remember("Alice", far)

    assert handler.renew_if_due("Alice", min_remaining=60) is False
    assert handler.restore("Alice") == far

    # The caller has already established the live session, so even an expired
    # file token is renewable while the player is still online.
    handler.remember("Alice", _expired_token(settings))

    assert handler.renew_if_due("Alice", min_remaining=60) is True
    renewed = handler.restore("Alice")
    assert renewed is not None and renewed != far
    assert handler.verify("Alice", renewed) is True


def test_renew_if_due_ignores_missing_and_mismatched_tokens(tmp_path: Path) -> None:
    handler, settings = _handler(tmp_path)

    assert handler.renew_if_due("Alice", min_remaining=60) is False

    handler.remember("Alice", _expired_token(settings, "Bob"))
    assert handler.renew_if_due("Alice", min_remaining=60) is False
    assert handler.restore("Alice") is not None


def test_cleanup_expired_removes_only_expired_players(tmp_path: Path) -> None:
    handler, settings = _handler(tmp_path)
    valid = handler.issue("Alice")
    handler.remember("Alice", valid)
    handler.remember("Bob", _expired_token(settings, "Bob"))

    assert handler.cleanup_expired() == 1
    assert handler.restore("Alice") == valid
    assert handler.restore("Bob") is None
    assert JWTHandler(settings).restore("Bob") is None


def test_legacy_uuid_token_list_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "tokens.json"
    path.write_text(
        json.dumps([{"uuid": "abc", "token": "old"}]),
        encoding="utf-8",
    )

    handler, _settings = _handler(tmp_path)
    assert handler.restore("Alice") is None
    assert handler.cleanup_expired() == 0


def test_unknown_token_file_format_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "tokens.json"
    path.write_text(json.dumps({"foo": "bar"}), encoding="utf-8")

    handler, _settings = _handler(tmp_path)
    assert handler.restore("Alice") is None


def test_missing_token_directory_is_created(tmp_path: Path) -> None:
    handler, settings = _handler(tmp_path / "nested")
    handler.remember("Alice", handler.issue("Alice"))

    assert Path(settings.storage.tokens_file).exists()
