"""启动脚本和 CLI 共用的本地配置初始化。"""

import os
import secrets
import shutil
from pathlib import Path

from config.settings import CONFIG_FILE, DOTENV_FILE, _parse_dotenv_line

SECRET_PLACEHOLDERS = frozenset({
    "change-me-in-production",
    "change-me-to-a-random-32-byte-secret",
    "your-secret-key",
})


def initialize_environment() -> None:
    """保留已有凭据，外部注入的密钥不写入文件。"""
    fresh = not DOTENV_FILE.exists()
    source = Path(".env.example") if fresh else DOTENV_FILE
    lines = source.read_bytes().decode("utf-8").splitlines(keepends=True)
    entries = {}
    for index, line in enumerate(lines):
        parsed = _parse_dotenv_line(line)
        if parsed:
            key, value = parsed
            entries[key] = (index, value.strip())

    index, value = entries.get("SECRET_KEY", (-1, ""))
    external = os.getenv("SECRET_KEY", "").strip()
    use_external = bool(external and external not in SECRET_PLACEHOLDERS)
    if not fresh and value not in SECRET_PLACEHOLDERS and (value or use_external):
        return

    if fresh and "WEBSOCKET_PASSWORD" in entries:
        password = "" if os.getenv("WEBSOCKET_PASSWORD", "").strip() else secrets.token_hex(12)
        lines[entries["WEBSOCKET_PASSWORD"][0]] = f"WEBSOCKET_PASSWORD={password}\n"

    secret = "" if use_external else secrets.token_urlsafe(48)
    entry = f"SECRET_KEY={secret}\n"
    if index >= 0:
        lines[index] = entry
    else:
        if lines and not lines[-1].endswith("\n"):
            lines.append("\n")
        lines.append(entry)
    DOTENV_FILE.write_bytes("".join(lines).encode("utf-8"))


def initialize_startup() -> None:
    if not CONFIG_FILE.exists():
        shutil.copyfile("config.example.json", CONFIG_FILE)
        print("[start] 已创建 config.json，可在 server 中设置监听地址和端口。")
    if not DOTENV_FILE.exists():
        print("[start] 首次启动，请在 .env 查看登录密码，填写模型 API Key 后重启。")
    initialize_environment()
    Path("data").mkdir(exist_ok=True)


if __name__ == "__main__":
    initialize_startup()
