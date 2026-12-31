"""启动脚本共用的配置初始化。"""

import shutil
from pathlib import Path

import pytest

from config.initialization import initialize_startup
from config.settings import load_settings


@pytest.fixture(autouse=True)
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = Path(__file__).resolve().parents[1]
    for template in ("config.example.json", ".env.example"):
        shutil.copyfile(root / template, tmp_path / template)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.delenv("WEBSOCKET_PASSWORD", raising=False)


def test_first_start_and_restart() -> None:
    initialize_startup()
    settings = load_settings()
    assert len(settings.jwt_secret) >= 48
    assert settings.default_password and settings.default_password != "123456"
    assert Path("data").is_dir()
    config = Path("config.json")
    custom = config.read_text().replace('"0.0.0.0"', '"127.0.0.1"').replace('"port": 8080', '"port": 25566')
    config.write_text(custom)
    original = Path(".env").read_bytes()
    initialize_startup()
    assert Path(".env").read_bytes() == original
    server = load_settings().server
    assert (server.host, server.port) == ("127.0.0.1", 25566)


@pytest.mark.parametrize("line", ["", 'SECRET_KEY = ""\n', "SECRET_KEY=change-me-to-a-random-32-byte-secret\n"])
def test_repair_secret_only(line: str) -> None:
    Path(".env").write_text(line + "WEBSOCKET_PASSWORD=keep-me")
    initialize_startup()
    settings = load_settings()
    assert len(settings.jwt_secret) >= 48
    assert settings.default_password == "keep-me"


def test_external_secrets_are_not_copied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SECRET_KEY", "external-secret")
    monkeypatch.setenv("WEBSOCKET_PASSWORD", "external-password")
    initialize_startup()
    settings = load_settings()
    assert settings.jwt_secret == "external-secret"
    assert settings.default_password == "external-password"
    assert "external-" not in Path(".env").read_text()
