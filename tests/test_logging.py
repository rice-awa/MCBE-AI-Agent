"""config/logging.py 配置驱动测试。

日志目录、文件名与轮转策略从 ``Settings.logging.*`` 读取。
"""

import logging
import sys
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

import pytest
import structlog

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config.logging import setup_logging
from config.settings import LoggingConfig, LoggingFilesConfig, Settings

_NAMED_LOGGERS = ("websocket.raw", "llm.raw", "mcbe_ws_sdk.diagnostics", "websockets.server")


def _all_file_handlers() -> list[TimedRotatingFileHandler]:
    loggers = [logging.getLogger()] + [logging.getLogger(name) for name in _NAMED_LOGGERS]
    return [h for lg in loggers for h in lg.handlers if isinstance(h, TimedRotatingFileHandler)]


def _settings(tmp_path: Path, **log_overrides) -> Settings:
    return Settings(
        logging=LoggingConfig(
            log_dir=tmp_path,
            enable_file_logging=True,
            enable_ws_raw_log=True,
            enable_llm_raw_log=True,
            **log_overrides,
        )
    )


@pytest.fixture(autouse=True)
def _restore_loggers():
    root = logging.getLogger()
    saved_root_handlers = list(root.handlers)
    saved_root_level = root.level
    saved_named: dict[str, tuple[list, int, bool]] = {}
    for name in _NAMED_LOGGERS:
        lg = logging.getLogger(name)
        saved_named[name] = (list(lg.handlers), lg.level, lg.propagate)
    yield
    root.handlers = saved_root_handlers
    root.setLevel(saved_root_level)
    for name, (handlers, level, propagate) in saved_named.items():
        lg = logging.getLogger(name)
        lg.handlers = handlers
        lg.setLevel(level)
        lg.propagate = propagate


def test_default_logging_config_preserves_original_behavior() -> None:
    cfg = LoggingConfig()
    assert cfg.log_dir == Path("logs")
    assert cfg.files.app == "app.log"
    assert cfg.files.websocket_raw == "websocket.log"
    assert cfg.files.websocket_diagnostics == "websocket-diagnostics.log"
    assert cfg.files.llm_raw == "llm.log"
    assert cfg.enable_ws_diagnostics is False
    assert cfg.rotation_when == "midnight"
    assert cfg.rotation_interval == 1
    assert cfg.rotation_backup_count == 30


def test_setup_logging_uses_configured_log_dir(tmp_path: Path) -> None:
    setup_logging(_settings(tmp_path))
    handlers = _all_file_handlers()
    assert handlers
    for handler in handlers:
        assert handler.baseFilename.startswith(str(tmp_path))
    logging.getLogger("websocket.raw").info("ws")
    logging.getLogger("llm.raw").info("llm")
    assert (tmp_path / "app.log").exists()
    assert (tmp_path / "websocket.log").exists()
    assert (tmp_path / "llm.log").exists()


def test_debug_logs_exclude_login_frames_and_exception_arguments(tmp_path: Path) -> None:
    setup_logging(_settings(tmp_path, level="DEBUG"))
    logging.getLogger("websockets.server").debug("< %s", "truncated-frame-content")
    logger = structlog.get_logger("websocket.raw")
    usage = 'tellraw Alice {"rawtext":[{"text":"#login <password>"}]}'
    logger.info("websocket_response_sent", command_line=usage)
    try:
        raise ValueError("bad input: #登录 abc@ai hidden-tail")
    except ValueError:
        logger.exception("bad_message", detail="＠ai ＃LOGIN abc@ai hidden-tail")
    for name in ("app.log", "websocket.log"):
        text = (tmp_path / name).read_text(encoding="utf-8")
        assert "bad_message" in text and "[REDACTED]" in text
        assert "truncated-frame-content" not in text
        assert "abc@ai" not in text and "hidden-tail" not in text
        assert "#login <password>" in text


def test_setup_logging_uses_configured_file_names(tmp_path: Path) -> None:
    setup_logging(
        _settings(
            tmp_path,
            files=LoggingFilesConfig(app="my.log", websocket_raw="ws.log", llm_raw="lm.log"),
        )
    )
    logging.getLogger("websocket.raw").info("ws")
    logging.getLogger("llm.raw").info("llm")
    assert (tmp_path / "my.log").exists()
    assert (tmp_path / "ws.log").exists()
    assert (tmp_path / "lm.log").exists()
    assert not (tmp_path / "app.log").exists()


def test_setup_logging_uses_configured_rotation(tmp_path: Path) -> None:
    setup_logging(_settings(tmp_path, rotation_when="h", rotation_interval=6, rotation_backup_count=7))
    handlers = _all_file_handlers()
    assert handlers
    for handler in handlers:
        assert handler.when == "H"
        assert handler.backupCount == 7


def test_setup_logging_skips_log_dir_when_file_logging_disabled(tmp_path: Path) -> None:
    log_dir = tmp_path / "no_logs"
    settings = Settings(logging=LoggingConfig(log_dir=log_dir, enable_file_logging=False))
    setup_logging(settings)
    assert not _all_file_handlers()
    assert not log_dir.exists()


def test_raw_log_settings_default_to_false() -> None:
    settings = Settings()
    assert settings.logging.enable_ws_raw_log is False
    assert settings.logging.enable_llm_raw_log is False


def test_sdk_diagnostics_use_separate_metadata_only_file(tmp_path: Path) -> None:
    setup_logging(
        Settings(
            logging=LoggingConfig(
                log_dir=tmp_path,
                enable_file_logging=True,
                enable_ws_raw_log=False,
                enable_llm_raw_log=False,
                enable_ws_diagnostics=True,
            )
        )
    )
    logger = structlog.get_logger("mcbe_ws_sdk.diagnostics")
    logger.debug("diagnostic", stage="transport_sent", byte_size=461)

    diagnostic_file = tmp_path / "websocket-diagnostics.log"
    assert diagnostic_file.exists()
    text = diagnostic_file.read_text(encoding="utf-8")
    assert "transport_sent" in text
    assert "461" in text
    assert not (tmp_path / "websocket.log").exists()


def test_sdk_diagnostics_are_disabled_by_default(tmp_path: Path) -> None:
    setup_logging(_settings(tmp_path))
    logger = logging.getLogger("mcbe_ws_sdk.diagnostics")
    assert logger.level == logging.CRITICAL
    assert not logger.handlers
    assert not (tmp_path / "websocket-diagnostics.log").exists()
