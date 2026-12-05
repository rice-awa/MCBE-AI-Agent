#!/usr/bin/env python3
"""MCBEWS/2 真实 MCBE 冒烟测试运行器。

设计目标：把已经人工验证过的稳定操作固化成可重复执行的脚本，机器可判定的项
自动断言，纯视觉项输出 ``MANUAL`` 并附截图路径，交给截图子代理或人工判读。

用法示例::

    python tools/smoke/run_smoke.py --help
    python tools/smoke/run_smoke.py --dry-run
    python tools/smoke/run_smoke.py --serial emulator-5554 --phase env,serve,connect,commands
    python tools/smoke/run_smoke.py --skip-build --keep-server --phase commands

退出码：``0`` 无 FAIL（可能仍有 MANUAL 待判读）；``1`` 存在 FAIL；``2`` 环境阻塞。
不修改产品代码，不重置世界/账号；密码从 ``.env`` 读取且不打印。
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
ADDON_DIR = REPO_ROOT / "MCBE-AI-Agent-addon"
CONFIG_FILE = REPO_ROOT / "config.json"
ENV_FILE = REPO_ROOT / ".env"
DEFAULT_EVIDENCE_ROOT = REPO_ROOT / "smoke-evidence"
MCBE_PACKAGE = "com.mojang.minecraftpe"
ADB_IME = "com.android.adbkeyboard/.AdbIME"
ADB_IME_PACKAGE = "com.android.adbkeyboard"

PHASES = ("env", "build", "serve", "connect", "commands", "flow", "abnormal", "report")
STATUS_PASS = "PASS"
STATUS_FAIL = "FAIL"
STATUS_MANUAL = "MANUAL"
STATUS_SKIP = "SKIP"


class SmokeError(RuntimeError):
    """可预期的测试失败。"""


class EnvBlocked(RuntimeError):
    """环境不满足，不能继续（对应退出码 2）。"""


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


@dataclass
class Config:
    serial: str
    avd: str
    evidence_dir: Path
    phases: list[str]
    port: int
    timeout: float
    skip_build: bool
    dry_run: bool
    keep_server: bool
    dev_mode: bool
    deploy_mode: str
    chat_open: str
    host: str = "0.0.0.0"
    server_log_override: str | None = None

    @property
    def server_log(self) -> Path:
        if self.server_log_override:
            path = Path(self.server_log_override)
            return path if path.is_absolute() else REPO_ROOT / path
        return self.evidence_dir / "server.log"


def _env(name: str) -> str | None:
    value = os.environ.get(name)
    return value if value else None


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def build_config(argv: list[str] | None = None) -> Config:
    parser = argparse.ArgumentParser(
        description="MCBEWS/2 真实 MCBE 冒烟测试运行器（机器断言 + MANUAL 截图）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--serial", default=_env("SMOKE_SERIAL") or _env("ANDROID_SERIAL"),
                        help="adb serial；默认取第一个在线模拟器/设备")
    parser.add_argument("--avd", default=_env("SMOKE_AVD") or "Pixel_7_API_36",
                        help="AVD 名称，用于 env 自检")
    parser.add_argument("--evidence-dir", default=_env("SMOKE_EVIDENCE_DIR"),
                        help="证据目录；默认 smoke-evidence/<YYYYMMDD-HHMM>")
    parser.add_argument("--phase", default=_env("SMOKE_PHASE"),
                        help="逗号分隔的阶段；默认全部: " + ",".join(PHASES))
    parser.add_argument("--port", type=int, default=int(_env("SMOKE_PORT") or "8080"),
                        help="Host 端口（默认 8080，也可用 SMOKE_PORT）")
    parser.add_argument("--timeout", type=float, default=float(_env("SMOKE_TIMEOUT") or "120"),
                        help="单次 LLM 回复等异步操作的最长等待秒数（默认 120）")
    parser.add_argument("--skip-build", action="store_true",
                        default=_truthy(_env("SMOKE_SKIP_BUILD")),
                        help="跳过 Addon 构建/部署阶段")
    parser.add_argument("--dry-run", action="store_true",
                        help="只解析并打印计划，不执行任何 adb/构建/服务操作")
    parser.add_argument("--keep-server", action="store_true",
                        default=_truthy(_env("SMOKE_KEEP_SERVER")),
                        help="运行结束后保留 Host 进程（调试用）")
    parser.add_argument("--dev-mode", dest="dev_mode", action="store_true", default=True,
                        help="以 --dev 启动 Host（默认开启，跳过身份校验）")
    parser.add_argument("--no-dev-mode", dest="dev_mode", action="store_false",
                        help="以真实认证模式启动 Host")
    parser.add_argument("--deploy-mode", choices=("intent", "development", "both"),
                        default=_env("SMOKE_DEPLOY_MODE") or "intent",
                        help="Addon 部署方式：intent=VIEW 导入 .mcaddon；development=写入 "
                             "development_*_packs（需 adb root）；both=两者都做")
    parser.add_argument("--chat-open", default=_env("SMOKE_CHAT_OPEN") or "",
                        help="打开聊天框的方式，如 key:50 / key:76 / tap:1000,100；"
                             "默认普通聊天 key:50，斜杠命令 key:76")
    parser.add_argument("--host", default="0.0.0.0", help="Host 监听地址")
    parser.add_argument("--server-log", default=_env("SMOKE_SERVER_LOG"),
                        help="复用已有 Host 时，指定其 stdout 日志路径（JSON 行）")
    args = parser.parse_args(argv)

    phases = [p.strip() for p in (args.phase or ",".join(PHASES)).split(",") if p.strip()]
    unknown = [p for p in phases if p not in PHASES]
    if unknown:
        parser.error(f"未知阶段: {unknown}; 可选: {PHASES}")

    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    evidence = Path(args.evidence_dir) if args.evidence_dir else DEFAULT_EVIDENCE_ROOT / stamp
    if not evidence.is_absolute():
        evidence = REPO_ROOT / evidence

    return Config(
        serial=args.serial or "",
        avd=args.avd,
        evidence_dir=evidence,
        phases=phases,
        port=args.port,
        timeout=args.timeout,
        skip_build=args.skip_build,
        dry_run=args.dry_run,
        keep_server=args.keep_server,
        dev_mode=args.dev_mode,
        deploy_mode=args.deploy_mode,
        chat_open=args.chat_open,
        host=args.host,
        server_log_override=args.server_log,
    )


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def read_env_file(path: Path = ENV_FILE) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip().strip('"').strip("'")
        values[key.strip()] = value
    return values


def load_json_config() -> dict[str, Any]:
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def poll_until(
    predicate: Callable[[], Any],
    timeout: float,
    *,
    interval: float = 0.5,
    description: str = "",
) -> Any:
    """轮询直到 predicate 返回真值或超时；返回真值或 None。"""
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    return last if last else None


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class Check:
    id: str
    phase: str
    status: str = STATUS_SKIP
    detail: str = ""
    evidence: list[str] = field(default_factory=list)
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "phase": self.phase,
            "status": self.status,
            "detail": self.detail,
            "evidence": self.evidence,
            "error": self.error,
        }


class Adb:
    def __init__(self, serial: str | None) -> None:
        self.serial = serial or ""

    def _base(self) -> list[str]:
        exe = shutil.which("adb") or "adb"
        base = [exe]
        if self.serial:
            base += ["-s", self.serial]
        return base

    def run(self, *args: str, timeout: float = 30, check: bool = True) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(
            self._base() + list(args),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if check and proc.returncode != 0:
            raise SmokeError(
                f"adb {' '.join(args)} 失败 (rc={proc.returncode}): "
                f"{(proc.stderr or proc.stdout).strip()[:300]}"
            )
        return proc

    def shell(self, *args: str, timeout: float = 30, check: bool = True) -> str:
        return self.run("shell", *args, timeout=timeout, check=check).stdout.strip()

    def devices(self) -> list[dict[str, str]]:
        output = subprocess.run(
            [shutil.which("adb") or "adb", "devices", "-l"],
            capture_output=True,
            text=True,
            timeout=20,
        ).stdout
        rows: list[dict[str, str]] = []
        for line in output.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device":
                row = {"serial": parts[0]}
                for item in parts[2:]:
                    if ":" in item:
                        key, _, value = item.partition(":")
                        row[key] = value
                rows.append(row)
        return rows

    def resolve_serial(self) -> str:
        if self.serial:
            return self.serial
        devices = self.devices()
        for row in devices:
            if row["serial"].startswith("emulator-"):
                return row["serial"]
        if devices:
            return devices[0]["serial"]
        raise EnvBlocked("adb devices 没有在线设备")

    def screencap(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        exe = shutil.which("adb") or "adb"
        base = [exe] + (["-s", self.serial] if self.serial else [])
        with path.open("wb") as handle:
            subprocess.run(base + ["exec-out", "screencap", "-p"], stdout=handle,
                           stderr=subprocess.PIPE, timeout=30, check=True)
        return path


# ---------------------------------------------------------------------------
# 日志缓冲
# ---------------------------------------------------------------------------


class LogBuffer:
    """增量读取 JSONL 日志（Host stdout + websocket.raw）。"""

    def __init__(self, paths: list[Path]) -> None:
        self.paths = paths
        self.raw_lines: list[str] = []
        self._offsets: dict[Path, int] = dict.fromkeys(paths, 0)
        self._pending: dict[Path, str] = dict.fromkeys(paths, "")

    def poll(self) -> None:
        for path in self.paths:
            if not path.exists():
                continue
            try:
                size = path.stat().st_size
            except OSError:
                continue
            offset = self._offsets[path]
            if size < offset:  # 轮转或截断
                offset = 0
                self._pending[path] = ""
            if size == offset:
                continue
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                handle.seek(offset)
                chunk = handle.read()
                self._offsets[path] = handle.tell()
            chunk = self._pending[path] + chunk
            parts = chunk.splitlines()
            if chunk and not chunk.endswith("\n"):
                self._pending[path] = parts.pop() if parts else chunk
                if not parts:
                    self._pending[path] = chunk
                    continue
            else:
                self._pending[path] = ""
            self.raw_lines.extend(parts)

    def mark(self) -> int:
        self.poll()
        return len(self.raw_lines)

    def since(self, mark: int) -> list[dict[str, Any]]:
        self.poll()
        out: list[dict[str, Any]] = []
        for line in self.raw_lines[mark:]:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                out.append(item)
        return out

    @staticmethod
    def line_blob(item: dict[str, Any]) -> str:
        parts = []
        for key in ("event", "command_line", "payload", "message", "reason"):
            value = item.get(key)
            if isinstance(value, str):
                parts.append(value)
        return "\n".join(parts)

    def wait(
        self,
        mark: int,
        predicate: Callable[[dict[str, Any]], bool],
        timeout: float,
        *,
        description: str = "",
        interval: float = 0.5,
    ) -> dict[str, Any] | None:
        def probe() -> dict[str, Any] | None:
            for item in self.since(mark):
                if predicate(item):
                    return item
            return None

        return poll_until(probe, timeout, interval=interval, description=description)


# ---------------------------------------------------------------------------
# 运行器
# ---------------------------------------------------------------------------


class Runner:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.evidence = cfg.evidence_dir
        self.adb = Adb(cfg.serial)
        self.checks: list[Check] = []
        self.password = read_env_file().get("WEBSOCKET_PASSWORD", "")
        self.json_config = load_json_config()
        self.logs = LogBuffer(self._log_paths())
        self.server_proc: subprocess.Popen[str] | None = None
        self.server_log_handle = None
        self._current: Check | None = None
        self._ime_before: str | None = None
        self.game = GameInput(self)

    # -- 结果记录 ---------------------------------------------------------

    def _log_paths(self) -> list[Path]:
        paths = [self.cfg.server_log]
        logging_cfg = (self.json_config.get("logging") or {})
        log_dir = Path(logging_cfg.get("log_dir") or "logs")
        if not log_dir.is_absolute():
            log_dir = REPO_ROOT / log_dir
        files = logging_cfg.get("files") or {}
        raw_name = files.get("websocket_raw") or "websocket.log"
        paths.append(log_dir / raw_name)
        return paths

    def start(self, check_id: str, phase: str) -> Check:
        check = Check(id=check_id, phase=phase)
        self.checks.append(check)
        self._current = check
        return check

    def _finish(self, status: str, detail: str = "", error: str = "",
                evidence: list[str] | None = None) -> None:
        assert self._current is not None
        self._current.status = status
        self._current.detail = detail
        self._current.error = error
        if evidence:
            self._current.evidence.extend(evidence)
        line = f"[{status:6}] {self._current.id}"
        if detail:
            line += f" — {detail}"
        if error:
            line += f" — {error}"
        print(line, flush=True)

    def ok(self, detail: str = "", evidence: list[str] | None = None) -> None:
        self._finish(STATUS_PASS, detail, evidence=evidence)

    def fail(self, detail: str, error: str = "", evidence: list[str] | None = None) -> None:
        self._finish(STATUS_FAIL, detail, error, evidence=evidence)

    def manual(self, detail: str = "", shot: Path | None = None) -> None:
        self._finish(STATUS_MANUAL, detail, evidence=[str(shot)] if shot else None)

    def skip(self, detail: str) -> None:
        self._finish(STATUS_SKIP, detail)

    def shot(self, phase: str, name: str) -> Path:
        path = self.evidence / phase / f"{name}.png"
        return self.adb.screencap(path)

    # -- 服务端 -----------------------------------------------------------

    def start_server(self) -> None:
        if port_open(self.cfg.port):
            if self.cfg.keep_server:
                return
            raise SmokeError(f"端口 {self.cfg.port} 已被占用；复用已有 Host 请加 --keep-server")
        self.evidence.mkdir(parents=True, exist_ok=True)
        self.server_log_handle = self.cfg.server_log.open("w", encoding="utf-8")
        python = sys.executable
        cmd = [
            python, "-u", "cli.py", "serve",
            "--host", self.cfg.host,
            "--port", str(self.cfg.port),
        ]
        if self.cfg.dev_mode:
            cmd.append("--dev")
        self.server_proc = subprocess.Popen(
            cmd,
            cwd=REPO_ROOT,
            stdout=self.server_log_handle,
            stderr=subprocess.STDOUT,
            text=True,
        )

    def stop_server(self) -> None:
        if self.server_proc is None:
            return
        if self.server_proc.poll() is None:
            self.server_proc.terminate()
            try:
                self.server_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.server_proc.kill()
                self.server_proc.wait(timeout=5)
        self.server_proc = None
        if self.server_log_handle is not None:
            self.server_log_handle.close()
            self.server_log_handle = None

    def wait_server_ready(self, timeout: float = 60) -> dict[str, Any] | None:
        def probe() -> dict[str, Any] | None:
            if not port_open(self.cfg.port):
                return None
            return self.logs.wait(
                0,
                lambda item: item.get("event") == "server_listening",
                timeout=1,
            )

        ready = poll_until(probe, timeout, interval=1.0)
        if not ready:
            raise SmokeError(f"Host 在 {timeout:.0f}s 内未就绪（端口 {self.cfg.port}）")
        return ready

    # -- 清理 -------------------------------------------------------------

    def cleanup(self) -> None:
        with contextlib.suppress(Exception):
            self.adb.run("reverse", "--remove", f"tcp:{self.cfg.port}", check=False,
                         timeout=10)
        if self._ime_before:
            with contextlib.suppress(Exception):
                self.adb.shell("ime", "set", self._ime_before, check=False)
        if not self.cfg.keep_server:
            self.stop_server()


# ---------------------------------------------------------------------------
# 游戏内输入
# ---------------------------------------------------------------------------


class GameInput:
    def __init__(self, runner: Runner) -> None:
        self.runner = runner
        self.adb = runner.adb

    def key(self, code: int) -> None:
        self.adb.shell("input", "keyevent", str(code))

    def _type_text(self, text: str) -> None:
        encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
        self.adb.shell("am", "broadcast", "-a", "ADB_INPUT_B64", "--es", "msg", encoded)

    def use_adb_keyboard(self) -> None:
        if self.runner._ime_before is None:
            current = self.adb.shell("settings", "get", "secure", "default_input_method",
                                     check=False)
            self.runner._ime_before = current or None
        self.adb.shell("ime", "enable", ADB_IME, check=False)
        self.adb.shell("ime", "set", ADB_IME, check=False)

    def open_chat(self, slash: bool) -> None:
        method = self.runner.cfg.chat_open or ("key:76" if slash else "key:50")
        kind, _, value = method.partition(":")
        if kind == "tap":
            x_str, _, y_str = value.partition(",")
            self.adb.shell("input", "tap", x_str.strip(), y_str.strip())
        else:
            self.key(int(value or "50"))
        time.sleep(0.8)  # 输入法/聊天框打开的 UI 稳定时间

    def submit(self, text: str, *, slash: bool = False) -> None:
        self.use_adb_keyboard()
        self.open_chat(slash)
        self._type_text(text)
        time.sleep(0.4)
        self.key(66)  # ENTER

    def ensure_foreground(self) -> bool:
        output = self.adb.shell("dumpsys", "activity", "activities", check=False)
        return f"{MCBE_PACKAGE}/.MainActivity" in output or MCBE_PACKAGE in output


# ---------------------------------------------------------------------------
# 各阶段
# ---------------------------------------------------------------------------


def phase_env(r: Runner) -> None:
    check = r.start("env.adb", "env")
    try:
        devices = r.adb.devices()
        serial = r.adb.resolve_serial()
        r.adb.serial = serial
        check.detail = f"serial={serial}, devices={len(devices)}"
        r.ok(check.detail)
    except EnvBlocked:
        raise
    except Exception as exc:
        r.fail("adb 自检失败", str(exc))

    r.start("env.avd", "env")
    proc = subprocess.run([shutil.which("emulator") or "emulator", "-list-avds"],
                          capture_output=True, text=True, timeout=20)
    avds = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    if r.cfg.avd in avds:
        r.ok(f"AVD {r.cfg.avd} 存在")
    else:
        r.fail(f"AVD {r.cfg.avd} 不存在", f"可用: {avds}")

    r.start("env.android", "env")
    try:
        release = r.adb.shell("getprop", "ro.build.version.release")
        sdk = r.adb.shell("getprop", "ro.build.version.sdk")
        size = r.adb.shell("wm", "size")
        r.ok(f"Android {release} (API {sdk}), {size}")
    except Exception as exc:
        r.fail("Android 信息读取失败", str(exc))

    r.start("env.mcbe", "env")
    try:
        packages = r.adb.shell("pm", "list", "packages")
        if f"package:{MCBE_PACKAGE}" not in packages:
            raise SmokeError("未安装 Minecraft Bedrock")
        dump = r.adb.shell("dumpsys", "package", MCBE_PACKAGE, check=False)
        version = ""
        for line in dump.splitlines():
            if "versionName=" in line:
                version = line.split("versionName=", 1)[1].split()[0]
                break
        r.ok(f"MCBE {version or 'unknown'}")
    except Exception as exc:
        r.fail("MCBE 自检失败", str(exc))

    r.start("env.ime", "env")
    packages = r.adb.shell("pm", "list", "packages", check=False)
    if f"package:{ADB_IME_PACKAGE}" in packages:
        r.ok("ADBKeyboard 已安装（CJK 输入可用）")
    else:
        r.manual("ADBKeyboard 未安装；CJK/emoji 输入将标记 NOT VERIFIED")

    r.start("env.password", "env")
    if r.password:
        r.ok("WEBSOCKET_PASSWORD 已从 .env 读取（不打印）")
    else:
        r.fail("WEBSOCKET_PASSWORD 为空", ".env 缺少 WEBSOCKET_PASSWORD")

    r.start("env.provider", "env")
    providers = (r.json_config.get("providers") or {})
    default = providers.get("default")
    if default and default in providers:
        r.ok(f"默认 provider: {default}")
    else:
        r.fail("providers.default 无效", str(default))

    r.start("env.raw_log", "env")
    enabled = bool((r.json_config.get("logging") or {}).get("enable_ws_raw_log"))
    if enabled:
        r.ok("enable_ws_raw_log=true（可断言 tellraw 字节与 text.done）")
    else:
        r.skip("enable_ws_raw_log=false；flow/commands 的日志断言会 SKIP")

    r.start("env.reverse", "env")
    try:
        r.adb.run("reverse", f"tcp:{r.cfg.port}", f"tcp:{r.cfg.port}", timeout=15)
        mapping = r.adb.shell("reverse", "--list", check=False)
        r.ok(f"adb reverse 已建立: {mapping.strip() or 'tcp:' + str(r.cfg.port)}")
    except Exception as exc:
        r.fail("adb reverse 失败", str(exc))

    (r.evidence / "environment.json").write_text(
        json.dumps(
            {
                "generated_at": utc_now(),
                "serial": r.adb.serial,
                "avd": r.cfg.avd,
                "port": r.cfg.port,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def _mcpack_extract(mcpack: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(mcpack) as archive:
        archive.extractall(target)


def phase_build(r: Runner) -> None:
    r.start("build.addon", "build")
    if r.cfg.skip_build:
        r.skip("--skip-build")
    else:
        try:
            for cmd in (
                ["pnpm", "install"],
                ["pnpm", "build:production"],
                ["pnpm", "mcaddon:production"],
            ):
                proc = subprocess.run(cmd, cwd=ADDON_DIR, capture_output=True, text=True,
                                      timeout=600)
                if proc.returncode != 0:
                    tail = (proc.stderr or proc.stdout).strip().splitlines()[-8:]
                    raise SmokeError(f"{' '.join(cmd)} 失败:\n" + "\n".join(tail))
            r.ok("pnpm build:production + mcaddon:production 成功")
        except Exception as exc:
            r.fail("Addon 构建失败", str(exc))

    package = ADDON_DIR / "dist" / "packages" / "MCBE-AI-Agent.mcaddon"
    r.start("build.package", "build")
    if package.exists():
        r.ok(f"{package.relative_to(REPO_ROOT)} ({package.stat().st_size} bytes)")
    else:
        r.fail("mcaddon 不存在", str(package))

    if not package.exists():
        return

    r.start("build.push", "build")
    try:
        remote = "/sdcard/Download/MCBE-AI-Agent.mcaddon"
        r.adb.run("push", str(package), remote, timeout=60)
        r.ok(remote)
    except Exception as exc:
        r.fail("推送 mcaddon 失败", str(exc))

    if r.cfg.deploy_mode in {"intent", "both"}:
        r.start("build.import_intent", "build")
        try:
            r.adb.shell(
                "am", "start",
                "-a", "android.intent.action.VIEW",
                "-d", "file:///sdcard/Download/MCBE-AI-Agent.mcaddon",
                "-t", "application/octet-stream",
                check=False,
            )
            shot = r.shot("build", "import_intent")
            r.manual("已投递导入 intent；需确认游戏内导入提示", shot)
        except Exception as exc:
            r.fail("导入 intent 失败", str(exc))

    if r.cfg.deploy_mode in {"development", "both"}:
        r.start("build.development_packs", "build")
        try:
            r.adb.run("root", check=False, timeout=15)
            time.sleep(1)
            root = _find_game_data_root(r.adb)
            if root is None:
                raise SmokeError("找不到 com.mojang 游戏数据目录")
            bp_src = ADDON_DIR / "dist" / "packages" / "MCBE-AI-Agent_bp.mcpack"
            rp_src = ADDON_DIR / "dist" / "packages" / "MCBE-AI-Agent_rp.mcpack"
            tmp_bp = r.evidence / "build" / "_bp"
            tmp_rp = r.evidence / "build" / "_rp"
            _mcpack_extract(bp_src, tmp_bp)
            _mcpack_extract(rp_src, tmp_rp)
            for src, name in ((tmp_bp, "MCBE-AI-Agent_bp"), (tmp_rp, "MCBE-AI-Agent_rp")):
                sub = "development_behavior_packs" if name.endswith("_bp") \
                    else "development_resource_packs"
                dest = f"{root}/{sub}/{name}"
                r.adb.shell("rm", "-rf", dest, check=False)
                r.adb.shell("mkdir", "-p", dest)
                r.adb.run("push", f"{src}/.", f"{dest}/", timeout=60)
                owner = r.adb.shell("stat", "-c", "%u", root).strip()
                r.adb.shell("chown", "-R", f"{owner}:{owner}", dest, check=False)
                r.adb.shell("chmod", "-R", "u+rwX,go-rwx", dest, check=False)
            r.ok(f"development packs 已写入 {root}")
        except Exception as exc:
            r.fail("写入 development packs 失败", str(exc))


def _find_game_data_root(adb: Adb) -> str | None:
    candidates = [
        f"/data/user/0/{MCBE_PACKAGE}/games/com.mojang",
        f"/sdcard/Android/data/{MCBE_PACKAGE}/files/games/com.mojang",
        f"/storage/emulated/0/Android/data/{MCBE_PACKAGE}/files/games/com.mojang",
        "/sdcard/games/com.mojang",
    ]
    for candidate in candidates:
        out = adb.shell("ls", "-d", candidate, check=False)
        if out and "No such file" not in out:
            return candidate
    return None


def phase_serve(r: Runner) -> None:
    r.start("serve.start", "serve")
    try:
        r.start_server()
        if r.server_proc is None:
            r.ok(f"复用已有 Host（端口 {r.cfg.port}）")
        else:
            r.ok(f"进程已启动 pid={r.server_proc.pid}")
    except Exception as exc:
        r.fail("Host 启动失败", str(exc))
        raise

    r.start("serve.listening", "serve")
    try:
        r.wait_server_ready(timeout=60)
        r.ok(f"0.0.0.0:{r.cfg.port} 已监听")
    except Exception as exc:
        r.fail("Host 未就绪", str(exc))
        raise


def _tellraw_text(item: dict[str, Any]) -> str:
    """从 websocket raw 日志行提取 tellraw 的可见文本。"""
    command_line = item.get("command_line")
    if not isinstance(command_line, str) or "tellraw" not in command_line:
        return ""
    match = re.search(r"\{\"rawtext\".*$", command_line)
    payload = match.group(0) if match else command_line
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        return payload
    texts: list[str] = []
    for part in (data.get("rawtext") or []):
        if isinstance(part, dict) and isinstance(part.get("text"), str):
            texts.append(part["text"])
    return "".join(texts)


def _collect_tellraw(r: Runner, mark: int) -> str:
    parts: list[str] = []
    for item in r.logs.since(mark):
        if item.get("event") != "websocket_response_sent":
            continue
        text = _tellraw_text(item)
        if text:
            parts.append(text)
    return "".join(parts)


def wait_tellraw(r: Runner, mark: int, needle: str, timeout: float = 15) -> str | None:
    def probe() -> str | None:
        for item in r.logs.since(mark):
            if item.get("event") != "websocket_response_sent":
                continue
            text = _tellraw_text(item)
            if needle in text:
                return text
        return None

    return poll_until(probe, timeout, interval=0.4)


def send_and_expect(
    r: Runner,
    command: str,
    needle: str,
    *,
    slash: bool = False,
    timeout: float = 20,
) -> str:
    mark = r.logs.mark()
    r.game.submit(command, slash=slash)
    text = wait_tellraw(r, mark, needle, timeout)
    if text is None:
        raise SmokeError(f"发送 {command!r} 后 {timeout:.0f}s 内未见 {needle!r}")
    return text


def phase_connect(r: Runner) -> None:
    r.start("connect.foreground", "connect")
    if r.game.ensure_foreground():
        r.ok("Minecraft 位于前台")
    else:
        r.fail("Minecraft 不在前台", "请先进入世界")

    r.start("connect.wsserver", "connect")
    try:
        mark = r.logs.mark()
        r.game.submit(f"/wsserver 127.0.0.1:{r.cfg.port}", slash=True)

        def outcome() -> tuple[str, dict[str, Any]] | None:
            for item in r.logs.since(mark):
                event = item.get("event")
                if event == "admission_ready":
                    return ("ready", item)
                if event == "admission_rejected":
                    return ("rejected", item)
            return None

        result = poll_until(outcome, r.cfg.timeout, interval=0.5)
        if result is None:
            shot = r.shot("connect", "wsserver_no_ready")
            r.fail("未进入 READY_V2", f"{r.cfg.timeout:.0f}s 内无协商事件", [str(shot)])
        elif result[0] == "rejected":
            shot = r.shot("connect", "wsserver_rejected")
            reason = result[1].get("reason")
            r.fail(
                "协商被拒绝，Addon 未响应",
                f"{reason}; 检查世界是否启用 MCBE AI Agent 行为包与资源包",
                [str(shot)],
            )
            for check_id in (
                "connect.ready_before_business", "connect.welcome", "connect.login_wrong",
                "connect.login_ok", "connect.chat_hello",
            ):
                r.start(check_id, "connect")
                r.skip("wsserver 协商未成功")
            return
        else:
            ready = result[1]
            r.ok(f"admission_ready protocol={ready.get('protocol')}")
    except Exception as exc:
        r.fail("/wsserver 失败", str(exc))
        return

    r.start("connect.welcome", "connect")
    welcome = wait_tellraw(r, mark, "成功连接 MCBE AI Agent", timeout=15)
    if welcome is None:
        shot = r.shot("connect", "welcome_missing")
        r.fail("连接后未收到欢迎消息", "on_connected 未执行或 tellraw 失败", [str(shot)])
    else:
        r.ok(welcome.splitlines()[0][:80])

    r.start("connect.ready_before_business", "connect")
    items = r.logs.since(mark)
    ready_idx = next((i for i, item in enumerate(items)
                      if item.get("event") == "admission_ready"), None)
    conn_idx = next((i for i, item in enumerate(items)
                     if item.get("event") == "client_connected"), None)
    if ready_idx is not None and conn_idx is not None and ready_idx < conn_idx:
        r.ok(f"admission_ready(#{ready_idx}) 早于 client_connected(#{conn_idx})")
    else:
        r.fail("READY_V2 顺序异常", f"ready_idx={ready_idx}, connected_idx={conn_idx}")

    r.start("connect.login_wrong", "connect")
    try:
        text = send_and_expect(r, "#登录 smoke-wrong-password", "密码错误", timeout=15)
        r.ok(text)
    except Exception as exc:
        r.fail("错误密码未得到明确提示", str(exc))

    r.start("connect.login_ok", "connect")
    try:
        text = send_and_expect(r, f"#登录 {r.password}", "登录成功", timeout=20)
        # 不截图：避免密码出现在证据中。日志是机器证据。
        r.ok(text)
    except Exception as exc:
        r.fail("正确密码登录失败", str(exc))

    r.start("connect.chat_hello", "connect")
    chat_mark = r.logs.mark()
    try:
        r.game.submit("AGENT 聊天 你好")
        done = r.logs.wait(
            chat_mark,
            lambda i: i.get("event") == "websocket_response_sent"
            and "text.done" in LogBuffer.line_blob(i),
            timeout=r.cfg.timeout,
        )
        if done is None:
            raise SmokeError("未见 text.done")
        texts = _collect_tellraw(r, chat_mark)
        shot = r.shot("connect", "chat_hello")
        r.ok((texts or "text.done")[:100].replace("\n", " | "), [str(shot)])
    except Exception as exc:
        shot = r.shot("connect", "chat_hello_failed")
        r.fail("聊天无回复", str(exc), [str(shot)])

    r.start("connect.streaming", "connect")
    deltas = [
        item for item in r.logs.since(chat_mark)
        if item.get("event") == "websocket_response_sent"
        and "text.delta" in LogBuffer.line_blob(item)
    ]
    if len(deltas) >= 2:
        r.ok(f"观察到 {len(deltas)} 个 text.delta 增量帧")
    elif deltas:
        r.manual(f"仅 {len(deltas)} 个增量帧，流式证据较弱")
    else:
        r.skip("未捕获 text.delta（可能未开启 raw log 或回复走非流式路径）")


# -- Phase 2: 命令矩阵 -------------------------------------------------------


def _expect(r: Runner, check_id: str, command: str, needle: str,
            *, timeout: float = 20, slash: bool = False) -> None:
    r.start(check_id, "commands")
    try:
        text = send_and_expect(r, command, needle, slash=slash, timeout=timeout)
        r.ok(text[:100].replace("\n", " | "))
    except Exception as exc:
        shot = r.shot("commands", check_id)
        r.fail(f"{command} 未得到预期响应", str(exc), [str(shot)])


def phase_commands(r: Runner) -> None:
    _expect(r, "commands.chat", "AGENT 聊天 请只回复：收到", "收到",
            timeout=r.cfg.timeout)
    _expect(r, "commands.save", "AGENT 保存", "已保存当前对话")
    r.start("commands.conv_new", "commands")
    new_id: str | None = None
    try:
        mark = r.logs.mark()
        r.game.submit("AGENT 对话 new")
        text = wait_tellraw(r, mark, "已新建对话", 20)
        if text is None:
            raise SmokeError("未见“已新建对话”")
        match = re.search(r"已新建对话[:：]\s*(\S+)", _collect_tellraw(r, mark))
        new_id = match.group(1) if match else None
        r.ok(f"新对话 id={new_id or '<未解析>'}")
    except Exception as exc:
        r.fail("AGENT 对话 new 失败", str(exc))

    _expect(r, "commands.conv_status", "AGENT 对话 status", "当前对话")
    _expect(r, "commands.conv_list", "AGENT 对话 list", "对话列表")
    if new_id:
        _expect(r, "commands.conv_switch", f"AGENT 对话 switch {new_id}", "已切换到对话")
        _expect(r, "commands.conv_switch_default", "AGENT 对话 switch default", "已切换到对话: default")
    else:
        r.start("commands.conv_switch", "commands")
        r.skip("未解析到新对话 ID")
        r.start("commands.conv_switch_default", "commands")
        r.skip("未解析到新对话 ID")
    _expect(r, "commands.conv_save", "AGENT 对话 save", "已保存当前对话")
    _expect(r, "commands.conv_clear", "AGENT 对话 clear", "已清空当前对话")

    r.start("commands.conv_saved", "commands")
    saved_id: str | None = None
    try:
        mark = r.logs.mark()
        r.game.submit("AGENT 对话 saved")
        text = wait_tellraw(r, mark, "存档列表", 20)
        if text is None:
            raise SmokeError("未见“存档列表”")
        match = re.search(r"(s-[\w-]+)", _collect_tellraw(r, mark))
        saved_id = match.group(1) if match else None
        r.ok(f"存档 id={saved_id or '<未解析>'}")
    except Exception as exc:
        r.fail("AGENT 对话 saved 失败", str(exc))

    if saved_id:
        _expect(r, "commands.conv_restore", f"AGENT 对话 restore {saved_id}", "已切换到对话")
        _expect(r, "commands.conv_delete_saved", f"AGENT 对话 delete {saved_id}", "已删除对话")
    else:
        for check_id in ("commands.conv_restore", "commands.conv_delete_saved"):
            r.start(check_id, "commands")
            r.skip("未解析到存档 ID")

    if new_id:
        _expect(r, "commands.conv_delete", f"AGENT 对话 delete {new_id}", "已删除对话")
    else:
        r.start("commands.conv_delete", "commands")
        r.skip("未解析到新对话 ID")
    _expect(r, "commands.continuous_on", "AGENT 连续模式 开启", "连续模式已开启")
    _expect(r, "commands.continuous_status", "AGENT 连续模式 状态", "连续模式: 开启")
    _expect(r, "commands.continuous_off", "AGENT 连续模式 关闭", "连续模式已关闭")
    _expect(r, "commands.context_off", "AGENT 上下文 关闭", "上下文已关闭")
    _expect(r, "commands.context_status", "AGENT 上下文 状态", "上下文: 关闭")
    _expect(r, "commands.context_on", "AGENT 上下文 开启", "上下文已启用")
    _expect(r, "commands.model_list", "切换模型 list", "可用模型实例")
    _expect(r, "commands.model_main", "切换模型 main", "已切换到模型实例: main")
    _expect(r, "commands.help", "帮助", "可用命令")
    for name, prefix in (
        ("template", "模板"), ("variable", "变量"), ("mcp", "MCP"),
        ("broadcast", "广播"), ("approve", "审批"), ("run_command", "运行命令"),
    ):
        _expect(r, f"commands.removed.{name}", prefix, "该功能已在架构重构中移除")


# -- Phase 4: 文本与流控 -----------------------------------------------------


def _stream_items(r: Runner, mark: int, item_type: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    needle = item_type
    for item in r.logs.since(mark):
        if item.get("event") != "websocket_response_sent":
            continue
        blob = LogBuffer.line_blob(item)
        if needle in blob:
            found.append(item)
    return found


def phase_flow(r: Runner) -> None:
    r.start("flow.cjk_emoji", "flow")
    mark = r.logs.mark()
    try:
        message = "AGENT 聊天 请原样重复这句，不要省略：你好世界😀🎮 中文与表情测试"
        r.game.submit(message)
        done = r.logs.wait(mark, lambda i: "text.done" in LogBuffer.line_blob(i),
                           timeout=r.cfg.timeout)
        shot = r.shot("flow", "cjk_emoji")
        if done is None:
            r.fail("CJK/emoji 请求未完成", "未见 text.done", [str(shot)])
        else:
            r.ok("text.done 已出现", [str(shot)])
    except Exception as exc:
        r.fail("CJK/emoji 发送失败", str(exc))

    r.start("flow.text_done_once", "flow")
    items = _stream_items(r, mark, "text.done")
    if len(items) == 1:
        r.ok("text.done 出现 1 次")
    elif not items:
        r.skip("未捕获 text.done（可能未开启 raw log）")
    else:
        r.fail(f"text.done 出现 {len(items)} 次", "预期恰好 1 次")

    r.start("flow.usage", "flow")
    if items and any('"usage"' in LogBuffer.line_blob(i) or "usage" in LogBuffer.line_blob(i)
                     for i in items):
        r.ok("text.done 携带 usage")
    elif items:
        r.fail("text.done 未携带 usage")
    else:
        r.skip("无 text.done 可检查")

    r.start("flow.budget_461", "flow")
    long_mark = r.logs.mark()
    try:
        r.game.submit("AGENT 聊天 请写一段约400字的基岩版世界介绍，不要使用emoji，分成几段。")
        done = r.logs.wait(long_mark, lambda i: "text.done" in LogBuffer.line_blob(i),
                           timeout=r.cfg.timeout)
        shot = r.shot("flow", "long_reply")
        if done is None:
            r.fail("长回复未完成", "未见 text.done", [str(shot)])
        else:
            sizes: list[int] = []
            for item in r.logs.since(long_mark):
                if item.get("event") != "websocket_response_sent":
                    continue
                size = item.get("command_line_bytes")
                if isinstance(size, int) and size > 0:
                    sizes.append(size)
            oversized = [s for s in sizes if s > 461]
            if oversized:
                r.fail(f"存在超预算分片: {oversized[:5]}", evidence=[str(shot)])
            elif len(sizes) < 2:
                r.manual(f"仅观察到 {len(sizes)} 个出站帧；未触发多分片，需人工确认", shot)
            else:
                r.ok(f"{len(sizes)} 帧，最大 {max(sizes)} 字节 ≤ 461", [str(shot)])
            (r.evidence / "flow" / "sizes.json").write_text(
                json.dumps({"command_line_bytes": sizes}, indent=2), encoding="utf-8")
    except Exception as exc:
        r.fail("长文本请求发送失败", str(exc))

    r.start("flow.text_failed", "flow")
    try:
        send_and_expect(r, "切换模型 broken", "已切换到模型实例: broken", timeout=15)
        failed_mark = r.logs.mark()
        r.game.submit("AGENT 聊天 触发一次失败")
        failed = r.logs.wait(failed_mark, lambda i: "text.failed" in LogBuffer.line_blob(i),
                             timeout=r.cfg.timeout)
        if failed is None:
            r.fail("不可达 provider 未产生 text.failed", "检查 broken provider 配置")
        else:
            r.ok("text.failed 已出现")
        send_and_expect(r, "切换模型 main", "已切换到模型实例: main", timeout=15)
    except Exception as exc:
        r.fail("异常路径测试失败", str(exc))


# -- Phase 5: 异常与生命周期 -------------------------------------------------


def _silent_ws_probe(port: int, seconds: float = 3.0) -> None:
    """连接后保持静默的 WS 客户端，模拟没有 Addon 响应的连接。"""
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect

    deadline = time.monotonic() + seconds
    try:
        with connect(f"ws://127.0.0.1:{port}", open_timeout=5) as ws:
            while time.monotonic() < deadline:
                try:
                    ws.recv(timeout=0.5)
                except TimeoutError:
                    continue
    except ConnectionClosed:
        # 服务端按 NEGOTIATION_TIMEOUT 关闭连接即为预期的拒绝。
        return


def phase_abnormal(r: Runner) -> None:
    r.start("abnormal.disconnect", "abnormal")
    try:
        mark = r.logs.mark()
        r.adb.shell("am", "force-stop", MCBE_PACKAGE)
        closed = r.logs.wait(mark, lambda i: i.get("event") == "client_disconnected",
                             timeout=30)
        if closed is None:
            r.fail("强制断线后未见 client_disconnected")
        else:
            r.ok("client_disconnected 已记录")
    except Exception as exc:
        r.fail("断线测试失败", str(exc))

    r.start("abnormal.reconnect", "abnormal")
    try:
        r.adb.shell("monkey", "-p", MCBE_PACKAGE, "-c", "android.intent.category.LAUNCHER", "1",
                    check=False)
        shot = r.shot("abnormal", "relaunch")
        r.manual("已重新拉起 MCBE；需人工/子代理进入世界并重新 /wsserver", shot)
    except Exception as exc:
        r.fail("重新拉起 MCBE 失败", str(exc))

    r.start("abnormal.snapshot", "abnormal")
    if not r.game.ensure_foreground():
        r.skip("Minecraft 未回到前台，跳过快照往返")
    else:
        try:
            mark = r.logs.mark()
            r.game.submit("AGENT 聊天 我现在在什么维度？坐标和玩家名是什么？")
            notice = r.logs.wait(
                mark,
                lambda i: "正在读取你的世界状态" in LogBuffer.line_blob(i),
                timeout=r.cfg.timeout,
            )
            done = r.logs.wait(mark, lambda i: "text.done" in LogBuffer.line_blob(i),
                               timeout=r.cfg.timeout)
            shot = r.shot("abnormal", "snapshot")
            if notice is None or done is None:
                r.fail("快照往返未完成", f"notice={bool(notice)}, done={bool(done)}",
                       [str(shot)])
            else:
                r.manual("工具已调用并完成；返回内容与游戏内是否一致需人工判读", shot)
        except Exception as exc:
            r.fail("快照往返失败", str(exc))

    r.start("abnormal.raw_ws_rejected", "abnormal")
    try:
        mark = r.logs.mark()
        _silent_ws_probe(r.cfg.port)
        rejected = r.logs.wait(
            mark,
            lambda i: i.get("event") == "admission_rejected"
            and i.get("reason") == "NEGOTIATION_TIMEOUT",
            timeout=10,
        )
        if rejected is None:
            r.fail("静默 WS 客户端未被拒绝", "未观察到 NEGOTIATION_TIMEOUT")
        else:
            r.ok("协议级复现：无 Addon 的静默 WS 客户端被 NEGOTIATION_TIMEOUT 拒绝")
    except Exception as exc:
        r.fail("静默 WS 拒绝检查失败", str(exc))

    r.start("abnormal.no_addon", "abnormal")
    r.skip("需在真实 MCBE 中禁用 Addon 并重进世界，属于破坏性 UI 操作；由人工/子代理验证")

    r.start("abnormal.server_restart", "abnormal")
    if not r.cfg.keep_server:
        try:
            mark = r.logs.mark()
            r.stop_server()
            closed = r.logs.wait(mark, lambda i: i.get("event") == "client_disconnected",
                                 timeout=25)
            r.start_server()
            r.wait_server_ready(timeout=60)
            if closed is None:
                r.manual("服务端已重启，但未观察到 client_disconnected；需人工确认客户端行为")
            else:
                r.manual("服务端重启后连接已断开；客户端重连行为需人工确认")
        except Exception as exc:
            r.fail("服务端重启测试失败", str(exc))
    else:
        r.skip("--keep-server")


# -- Phase 6: 报告 -----------------------------------------------------------


def phase_report(r: Runner) -> None:
    r.start("report.results", "report")
    payload = {
        "generated_at": utc_now(),
        "serial": r.adb.serial,
        "avd": r.cfg.avd,
        "port": r.cfg.port,
        "phases": r.cfg.phases,
        "checks": [item.to_dict() for item in r.checks],
    }
    results_path = r.evidence / "results.json"
    results_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                            encoding="utf-8")
    r.ok(f"{results_path.relative_to(REPO_ROOT)}")

    r.start("report.summary", "report")
    counts = dict.fromkeys((STATUS_PASS, STATUS_FAIL, STATUS_MANUAL, STATUS_SKIP), 0)
    for item in r.checks:
        counts[item.status] = counts.get(item.status, 0) + 1
    lines = [
        "# MCBEWS/2 冒烟测试自动摘要",
        "",
        f"- 生成时间: {utc_now()}",
        f"- 设备: {r.adb.serial} / AVD {r.cfg.avd}",
        f"- 端口: {r.cfg.port}",
        f"- 结果: PASS={counts[STATUS_PASS]} FAIL={counts[STATUS_FAIL]} "
        f"MANUAL={counts[STATUS_MANUAL]} SKIP={counts[STATUS_SKIP]}",
        "",
        "## 检查项",
        "",
        "| id | status | detail / error |",
        "|----|--------|----------------|",
    ]
    for item in r.checks:
        note = (item.detail + (" " + item.error if item.error else "")).replace("|", "\\|")
        lines.append(f"| `{item.id}` | {item.status} | {note} |")
    (r.evidence / "report-auto.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    r.ok(f"PASS={counts[STATUS_PASS]} FAIL={counts[STATUS_FAIL]} "
         f"MANUAL={counts[STATUS_MANUAL]} SKIP={counts[STATUS_SKIP]}")


PHASE_FUNCS: dict[str, Callable[[Runner], None]] = {
    "env": phase_env,
    "build": phase_build,
    "serve": phase_serve,
    "connect": phase_connect,
    "commands": phase_commands,
    "flow": phase_flow,
    "abnormal": phase_abnormal,
    "report": phase_report,
}


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def print_plan(cfg: Config) -> None:
    print("MCBEWS/2 冒烟测试计划（dry-run，不执行）")
    print(f"  serial      : {cfg.serial or '<auto: 第一个在线模拟器>'}")
    print(f"  avd         : {cfg.avd}")
    print(f"  evidence    : {cfg.evidence_dir}")
    print(f"  phases      : {', '.join(cfg.phases)}")
    print(f"  port        : {cfg.port}")
    print(f"  timeout     : {cfg.timeout}s")
    print(f"  skip_build  : {cfg.skip_build}")
    print(f"  keep_server : {cfg.keep_server}")
    print(f"  dev_mode    : {cfg.dev_mode}")
    print(f"  deploy_mode : {cfg.deploy_mode}")
    print(f"  chat_open   : {cfg.chat_open or '<默认 key:50 / key:76>'}")
    print("  password    : <从 .env 读取，不打印>")


def main(argv: list[str] | None = None) -> int:
    cfg = build_config(argv)
    if cfg.dry_run:
        print_plan(cfg)
        return 0

    cfg.evidence_dir.mkdir(parents=True, exist_ok=True)
    runner = Runner(cfg)
    exit_code = 0
    try:
        try:
            runner.adb.serial = runner.adb.resolve_serial()
        except EnvBlocked as exc:
            print(f"[BLOCKED] env.adb — {exc}", file=sys.stderr)
            return 2

        for phase in cfg.phases:
            print(f"\n=== Phase: {phase} ===", flush=True)
            try:
                PHASE_FUNCS[phase](runner)
            except EnvBlocked as exc:
                print(f"[BLOCKED] {phase} — {exc}", file=sys.stderr)
                exit_code = 2
                break
            except SmokeError as exc:
                print(f"[ERROR] {phase} — {exc}", file=sys.stderr)
                current = runner._current
                if current is not None and current.status == STATUS_SKIP:
                    current.status = STATUS_FAIL
                    current.error = str(exc)
                exit_code = 1
                if phase in {"serve", "connect"}:
                    break

        if any(item.status == STATUS_FAIL for item in runner.checks):
            exit_code = max(exit_code, 1)
        if not any(item.status == STATUS_FAIL for item in runner.checks) and exit_code != 2:
            exit_code = 0
    finally:
        if "report" not in cfg.phases:
            with contextlib.suppress(Exception):
                phase_report(runner)
        runner.cleanup()

    counts: dict[str, int] = {}
    for item in runner.checks:
        counts[item.status] = counts.get(item.status, 0) + 1
    print("\n=== Summary ===")
    print("  " + " ".join(f"{key}={value}" for key, value in sorted(counts.items())))
    print(f"  results: {cfg.evidence_dir / 'results.json'}")
    if counts.get(STATUS_MANUAL):
        print("  MANUAL 项需截图子代理或人工判读（见 evidence 路径与 results.json）")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
