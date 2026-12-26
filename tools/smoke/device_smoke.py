#!/usr/bin/env python3
"""真机 MCBE 冒烟脚本：development 包热部署 + 自动进世界 + 聊天延迟。

与 ``run_smoke.py`` 的分工：

- ``run_smoke.py``：模拟器上的完整命令 / 流控 / 异常矩阵。
- ``device_smoke.py``：面向真机内部存储的 ``development_*_packs``，负责构建、
  热部署、开启世界实验开关、自动进入世界、发送文本并测首字延迟。

典型用法::

    # 一次完整循环：构建 -> 部署 development 包 -> 重启游戏 -> 进世界 -> 聊天
    python tools/smoke/device_smoke.py --adb-connect 192.168.41.119:5555 --enter-world

    # 代码已部署、人已经手动进了世界：只连服务器并聊天
    python tools/smoke/device_smoke.py --serial 192.168.41.119:5555 --in-world

    # 只改 Addon / 只重新部署，不启动游戏
    python tools/smoke/device_smoke.py --serial 192.168.41.119:5555 --deploy-only

    # 复用已经开着的 Host（例如 8080），不自己起进程
    python tools/smoke/device_smoke.py --serial 192.168.41.119:5555 --in-world \\
        --no-start-host --port 8080

前置条件：

- adb 可连；设备有 Magisk/root ``su``（写 ``/data/user/0/com.mojang.minecraftpe``）。
- Minecraft 已登录 Xbox（Android 版进入世界必须登录；未登录时世界卡片可浏览但
  点击不会进入，脚本会以环境阻塞退出）。
- 世界已存在；默认取唯一世界，或 ``--world-name`` 匹配 ``levelname.txt``。
- ``config.json`` / ``.env`` 已就绪；``logging.enable_ws_raw_log`` 建议为 true。

退出码：``0`` 全部通过；``1`` 有失败；``2`` 环境阻塞（未登录 / 无 su / 无世界）。
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from run_smoke import (  # noqa: E402 - 同目录工具复用
    Adb,
    EnvBlocked,
    SmokeError,
    load_json_config,
    poll_until,
    port_open,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
ADDON_DIR = REPO_ROOT / "MCBE-AI-Agent-addon"
MCBE_PACKAGE = "com.mojang.minecraftpe"
ADB_IME = "com.android.adbkeyboard/.AdbIME"
ADB_IME_PACKAGE = "com.android.adbkeyboard"
DEFAULT_EVIDENCE_ROOT = REPO_ROOT / "smoke-evidence"
DEV_BP_NAME = "MCBE-AI-Agent_bp"
DEV_RP_NAME = "MCBE-AI-Agent_rp"

PASS = "PASS"
FAIL = "FAIL"
SKIP = "SKIP"


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


@dataclass
class Config:
    serial: str
    adb_connect: str | None
    host_ip: str | None
    port: int
    no_start_host: bool
    keep_host: bool
    world_name: str | None
    world_dir: str | None
    enter_world: bool
    deploy_only: bool
    connect_only: bool
    skip_build: bool
    skip_deploy: bool
    evidence_dir: Path
    launch_wait: float
    screen_wait: float
    world_wait: float
    enter_timeout: float
    reply_timeout: float
    play_button: tuple[int, int]
    world_card: tuple[int, int]
    chat_button: tuple[int, int] | None
    chat_field: tuple[int, int] | None
    chat_key: int
    slash_key: int
    messages: list[str]
    dry_run: bool


def _point(value: str) -> tuple[int, int]:
    x, _, y = value.partition(",")
    return int(x), int(y)


def build_config(argv: list[str] | None = None) -> Config:
    parser = argparse.ArgumentParser(
        description="真机 MCBE development-pack 冒烟：自动进世界 + 聊天延迟。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--serial", default=os.environ.get("SMOKE_SERIAL")
                        or os.environ.get("ANDROID_SERIAL"),
                        help="adb serial；也可用 SMOKE_SERIAL / ANDROID_SERIAL")
    parser.add_argument("--adb-connect", default=os.environ.get("SMOKE_ADB_CONNECT"),
                        help="先执行 adb connect，如 192.168.41.119:5555")
    parser.add_argument("--host-ip", default=os.environ.get("SMOKE_HOST_IP"),
                        help="设备访问宿主机的 IP；默认先试 adb reverse，失败再用宿主机 LAN IP")
    parser.add_argument("--port", type=int, default=int(os.environ.get("SMOKE_PORT") or "8081"),
                        help="Host 端口（默认 8081，避开常被占用的 8080）")
    parser.add_argument("--no-start-host", action="store_true",
                        default=os.environ.get("SMOKE_NO_START_HOST", "").lower() in {"1", "true", "yes"},
                        help="复用已在运行的 Host，不自己启动")
    parser.add_argument("--keep-host", action="store_true",
                        help="脚本结束后保留自己启动的 Host")
    parser.add_argument("--world-name", default=os.environ.get("SMOKE_WORLD_NAME"),
                        help="按 levelname.txt 选择世界；默认取唯一世界")
    parser.add_argument("--world-dir", default=os.environ.get("SMOKE_WORLD_DIR"),
                        help="直接指定世界目录（绝对路径）")
    parser.add_argument("--enter-world", dest="enter_world", action="store_true", default=True,
                        help="自动启动游戏并进入世界（默认）")
    parser.add_argument("--in-world", dest="enter_world", action="store_false",
                        help="跳过启动/导航，假设人已经在世界里")
    parser.add_argument("--deploy-only", action="store_true",
                        help="只构建/部署/开实验，不启动 Host 和游戏")
    parser.add_argument("--connect-only", action="store_true",
                        help="只验证 /wsserver 连上 Host，不发送聊天用例")
    parser.add_argument("--skip-build", action="store_true",
                        default=os.environ.get("SMOKE_SKIP_BUILD", "").lower() in {"1", "true", "yes"})
    parser.add_argument("--skip-deploy", action="store_true",
                        help="跳过 development 包部署（仍在世界内聊天）")
    parser.add_argument("--evidence-dir", default=os.environ.get("SMOKE_EVIDENCE_DIR"),
                        help="证据目录；默认 smoke-evidence/<YYYYMMDD-HHMM>")
    parser.add_argument("--launch-wait", type=float, default=90.0,
                        help="启动 MC 到世界可点的最长等待（默认 90；慢设备启动常超 2 分钟）")
    parser.add_argument("--screen-wait", type=float, default=15.0,
                        help="点 Play 后等世界列表的秒数（默认 15）")
    parser.add_argument("--world-wait", type=float, default=90.0,
                        help="点世界卡片后等世界加载的最长等待（默认 90）")
    parser.add_argument("--enter-timeout", type=float, default=120.0,
                        help="/wsserver 连接等待上限（默认 120）")
    parser.add_argument("--reply-timeout", type=float, default=120.0,
                        help="单条聊天回复等待上限（默认 120）")
    parser.add_argument("--play-button", type=_point, default=(959, 464),
                        help="主菜单「游戏」中心坐标，默认 959,464")
    parser.add_argument("--world-card", type=_point, default=(860, 563),
                        help="世界卡片主体中心坐标，默认 860,563")
    parser.add_argument("--chat-button", type=_point, default=None,
                        help="世界内聊天按钮中心坐标；默认按截图分辨率取顶部居中"
                             "（1920x1080 下为 960,45）")
    parser.add_argument("--chat-field", type=_point, default=None,
                        help="聊天输入框中心坐标；默认按截图分辨率取底部输入栏"
                             "（1920x1080 下为 900,995）")
    parser.add_argument("--chat-key", type=int, default=50,
                        help="打开普通聊天框的 keycode（默认 50 / KEYCODE_T）")
    parser.add_argument("--slash-key", type=int, default=76,
                        help="打开斜杠命令的 keycode（默认 76 / KEYCODE_SLASH）")
    parser.add_argument("--message", action="append", default=[],
                        help="自定义聊天内容，可重复；默认 AI 你好 与 @ai 你好")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划")
    args = parser.parse_args(argv)

    evidence = Path(args.evidence_dir) if args.evidence_dir else (
        DEFAULT_EVIDENCE_ROOT / datetime.now().strftime("%Y%m%d-%H%M")
    )
    if not evidence.is_absolute():
        evidence = REPO_ROOT / evidence

    messages = args.message or ["AI 你好", "@ai 你好"]
    if any(re.search(r"[#＃](?:login|登录)(?=[\s:=：＝]|$)", message, re.IGNORECASE) for message in messages):
        parser.error("--message 会写入报告，请在游戏中完成登录，不要传入口令")
    # --in-world 时游戏正在运行，写 level.dat / world_*_packs.json 不安全；
    # 需要更新包时先单独跑 --deploy-only，再重新进入世界。
    skip_deploy = args.skip_deploy or not args.enter_world
    return Config(
        serial=args.serial or "",
        adb_connect=args.adb_connect,
        host_ip=args.host_ip,
        port=args.port,
        no_start_host=args.no_start_host,
        keep_host=args.keep_host,
        world_name=args.world_name,
        world_dir=args.world_dir,
        enter_world=args.enter_world,
        deploy_only=args.deploy_only,
        connect_only=args.connect_only,
        skip_build=args.skip_build,
        skip_deploy=skip_deploy,
        evidence_dir=evidence,
        launch_wait=args.launch_wait,
        screen_wait=args.screen_wait,
        world_wait=args.world_wait,
        enter_timeout=args.enter_timeout,
        reply_timeout=args.reply_timeout,
        play_button=args.play_button,
        world_card=args.world_card,
        chat_button=args.chat_button,
        chat_field=args.chat_field,
        chat_key=args.chat_key,
        slash_key=args.slash_key,
        messages=messages,
        dry_run=args.dry_run,
    )


# ---------------------------------------------------------------------------
# 设备与布局
# ---------------------------------------------------------------------------


class Device(Adb):
    """在 ``run_smoke.Adb`` 上增加 root / 二进制读取。"""

    def __init__(self, serial: str) -> None:
        super().__init__(serial)
        self.ime_before: str | None = None

    def su(self, command: str, *, check: bool = True, timeout: float = 60) -> str:
        return self.run("shell", f"su -c {shlex.quote(command)}",
                        timeout=timeout, check=check).stdout.strip()

    def su_bytes(self, command: str, *, timeout: float = 60) -> bytes:
        """以 root 读取二进制输出。

        ``su -c`` 在部分设备上会分配 pty，把 ``0x0A`` 展开成 ``0x0D 0x0A``（level.dat
        因此无法解析），所以统一在设备侧 base64 编码、宿主机再解码。
        """
        exe = shutil.which("adb") or "adb"
        base = [exe] + (["-s", self.serial] if self.serial else [])
        proc = subprocess.run(
            base + ["exec-out", f"su -c {shlex.quote(command + ' | base64')}"],
            capture_output=True,
            timeout=timeout,
        )
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()[:300]
            raise SmokeError(f"su 读取失败: {command!r}: {tail}")
        return base64.b64decode(proc.stdout)

    def push_bytes(self, data: bytes, remote: str) -> None:
        tmp = Path(f"/tmp/mcbe-smoke-{os.getpid()}.bin")
        tmp.write_bytes(data)
        try:
            self.run("push", str(tmp), remote, timeout=60)
        finally:
            tmp.unlink(missing_ok=True)


@dataclass
class Layout:
    root: str
    app_uid: str
    world_dir: str
    world_name: str


def resolve_serial(cfg: Config) -> str:
    if cfg.adb_connect:
        proc = subprocess.run(
            [shutil.which("adb") or "adb", "connect", cfg.adb_connect],
            capture_output=True, text=True, timeout=30,
        )
        if proc.returncode != 0 or "connected" not in (proc.stdout + proc.stderr).lower():
            raise EnvBlocked(f"adb connect {cfg.adb_connect} 失败: "
                             f"{(proc.stderr or proc.stdout).strip()[:200]}")
        if not cfg.serial:
            return cfg.adb_connect
    if cfg.serial:
        return cfg.serial
    devices = Adb("").devices()
    if not devices:
        raise EnvBlocked("adb devices 没有在线设备")
    return devices[0]["serial"]


def _su_ok(device: Device) -> bool:
    try:
        return device.su("id", check=False).startswith("uid=0")
    except Exception:
        return False


def _read_remote_text(device: Device, path: str) -> str:
    return device.su(f"cat {shlex.quote(path)}").strip()


def detect_layout(device: Device, cfg: Config) -> Layout:
    if not _su_ok(device):
        raise EnvBlocked(
            "设备没有可用的 root su。development_*_packs 位于 "
            "/data/user/0/com.mojang.minecraftpe，必须有 Magisk/root 才能写入。"
        )
    candidates = [
        f"/data/user/0/{MCBE_PACKAGE}/games/com.mojang",
        f"/sdcard/Android/data/{MCBE_PACKAGE}/files/games/com.mojang",
        "/sdcard/games/com.mojang",
    ]
    root = ""
    for candidate in candidates:
        if device.su(f"test -d {shlex.quote(candidate)} && echo ok",
                     check=False).endswith("ok"):
            root = candidate
            break
    if not root:
        raise EnvBlocked("找不到 com.mojang 数据目录")
    app_uid = device.su(f"stat -c %u {shlex.quote(root)}").strip()
    worlds = device.su(f"ls {shlex.quote(root + '/minecraftWorlds')}", check=False)
    world_dirs = [line.strip() for line in worlds.splitlines() if line.strip()]
    if cfg.world_dir:
        world_dir = cfg.world_dir
        world_name = _read_remote_text(device, f"{world_dir}/levelname.txt")
    elif not world_dirs:
        raise EnvBlocked("没有找到任何世界；请先在设备上创建/导入世界")
    else:
        found: list[tuple[str, str]] = []
        for name in world_dirs:
            path = f"{root}/minecraftWorlds/{name}"
            title = device.su(f"cat {shlex.quote(path + '/levelname.txt')}",
                              check=False).strip()
            found.append((path, title))
        if cfg.world_name:
            matches = [(p, t) for p, t in found if t == cfg.world_name]
            if not matches:
                raise EnvBlocked(f"找不到名为 {cfg.world_name!r} 的世界；"
                                 f"现有: {[t for _, t in found]}")
            world_dir, world_name = matches[0]
        elif len(found) == 1:
            world_dir, world_name = found[0]
        else:
            raise EnvBlocked(f"设备上有多个世界，请用 --world-name 选择: "
                             f"{[t for _, t in found]}")
    return Layout(root=root, app_uid=app_uid, world_dir=world_dir, world_name=world_name)


# ---------------------------------------------------------------------------
# 构建与部署
# ---------------------------------------------------------------------------


def _build_steps() -> list[tuple[list[str], dict[str, str] | None]]:
    """构建命令：优先直接调用 ``just-scripts``，绕开 pnpm 的 deps-status 预检。

    ``pnpm <script>`` 在 pnpm 10 会先做 ``verifyDepsBeforeRun``，发现 node_modules
    与当前配置不一致时要求 purge，非 TTY 环境直接失败（``ERR_PNPM_ABORTED_REMOVE
    _MODULES_DIR_NO_TTY``）。仓库已安装依赖，构建本身不需要联网或重装，所以直接调用
    ``node_modules/.bin/just-scripts``；仅在二进制缺失时退回 pnpm 并显式关闭该预检。
    """
    node = shutil.which("node") or "node"
    steps: list[tuple[list[str], dict[str, str] | None]] = []
    check = ADDON_DIR / "scripts" / "check-sdk.mjs"
    if check.exists():
        steps.append(([node, str(check.relative_to(ADDON_DIR))], None))
    just = ADDON_DIR / "node_modules" / ".bin" / "just-scripts"
    if just.exists():
        steps.append(([str(just), "mcaddon", "--production"], None))
    else:
        env = {**os.environ, "npm_config_verify_deps_before_run": "false", "CI": "true"}
        steps.append((["pnpm", "mcaddon:production"], env))
    return steps


def build_addon(cfg: Config, evidence: Path) -> Path:
    packages = ADDON_DIR / "dist" / "packages"
    if cfg.skip_build:
        print("[SKIP] 构建（--skip-build）")
        return packages
    if not (ADDON_DIR / "node_modules").exists():
        raise EnvBlocked(f"{ADDON_DIR}/node_modules 不存在；先执行 pnpm install")
    log = evidence / "build.log"
    evidence.mkdir(parents=True, exist_ok=True)
    with log.open("w", encoding="utf-8") as handle:
        for command, env in _build_steps():
            handle.write(f"$ {' '.join(command)}\n")
            handle.flush()
            proc = subprocess.run(
                command, cwd=ADDON_DIR, stdout=handle, stderr=subprocess.STDOUT,
                text=True, timeout=900, env=env,
            )
            if proc.returncode != 0:
                tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-15:]
                raise SmokeError(f"{Path(command[-1]).name} 失败:\n" + "\n".join(tail))
    bp = packages / "MCBE-AI-Agent_bp.mcpack"
    rp = packages / "MCBE-AI-Agent_rp.mcpack"
    if not bp.exists() or not rp.exists():
        raise SmokeError(f"构建产物缺失: {bp} / {rp}")
    print(f"[PASS] 构建 {bp.name} + {rp.name}")
    return packages


def _extract(mcpack: Path, target: Path) -> None:
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    with zipfile.ZipFile(mcpack) as archive:
        archive.extractall(target)


def _manifest(pack_dir: Path) -> dict[str, Any]:
    return json.loads((pack_dir / "manifest.json").read_text(encoding="utf-8"))


STAGING_ROOT = "/data/local/tmp/mcbe_smoke"


def _prepare_staging(device: Device) -> str:
    """重建 ``adb push`` 用的 staging 根目录。

    ``adb push`` 以 shell 身份写入；目录若由 ``su`` 创建（root:root 0755）会被拒绝，
    所以先用 root 清掉历史残留，再交给 shell 建目录。
    """
    device.su(f"rm -rf {shlex.quote(STAGING_ROOT)}")
    device.shell("mkdir", "-p", STAGING_ROOT)
    return STAGING_ROOT


def _deploy_pack(device: Device, source: Path, remote_name: str, dev_dir: str,
                 app_uid: str) -> None:
    remote_tmp = f"{STAGING_ROOT}/{remote_name}"
    device.su(f"rm -rf {shlex.quote(remote_tmp)}")
    device.shell("mkdir", "-p", remote_tmp)
    device.run("push", f"{source}/.", f"{remote_tmp}/", timeout=120)
    dest = f"{dev_dir}/{remote_name}"
    device.su(
        f"rm -rf {shlex.quote(dest)} && mkdir -p {shlex.quote(dest)} && "
        f"cp -a {shlex.quote(remote_tmp)}/. {shlex.quote(dest)}/ && "
        f"chown -R {app_uid}:{app_uid} {shlex.quote(dest)} && "
        f"chmod -R u+rwX,go-rwx {shlex.quote(dest)} && "
        f"restorecon -R {shlex.quote(dest)} 2>/dev/null || true"
    )


def _verify_remote_pack(device: Device, dev_dir: str, remote_name: str,
                        expected_id: str, expected_version: list[int],
                        *, require_script: bool) -> None:
    """确认设备上的包就是本次构建产物（UUID + version + BP 脚本入口）。"""
    base = f"{dev_dir}/{remote_name}"
    text = _read_remote_text(device, f"{base}/manifest.json")
    if not text:
        raise SmokeError(f"部署后读不到 {base}/manifest.json")
    try:
        header = json.loads(text)["header"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise SmokeError(f"{remote_name}/manifest.json 无法解析: {exc}") from exc
    if header.get("uuid") != expected_id:
        raise SmokeError(f"{remote_name} UUID 不符: 设备 {header.get('uuid')} != {expected_id}")
    if list(header.get("version") or []) != list(expected_version):
        raise SmokeError(
            f"{remote_name} 版本不符: 设备 {header.get('version')} != {expected_version}"
        )
    if require_script:
        entry = device.su(f"test -s {shlex.quote(base + '/scripts/main.js')} && echo ok",
                          check=False).strip()
        if entry != "ok":
            raise SmokeError(f"{remote_name} 缺少脚本入口 scripts/main.js")
    print(f"[PASS] 校验 {remote_name} v{'.'.join(map(str, expected_version))}")


def deploy_packs(device: Device, layout: Layout, cfg: Config, evidence: Path) -> dict[str, Any]:
    packages = build_addon(cfg, evidence)
    if cfg.skip_deploy:
        print("[SKIP] development 包部署（--skip-deploy）")
        return {}
    # 写 development_*_packs 与 world_*_packs.json / level.dat 前必须让游戏关闭，
    # 否则运行中的世界会持有 LevelDB 和 pack 文件句柄，写入可能丢失或被覆盖。
    print("[INFO] 关闭 Minecraft 以便安全写包")
    device.shell("am", "force-stop", MCBE_PACKAGE, check=False)
    time.sleep(1.5)
    work = evidence / "deploy"
    _extract(packages / "MCBE-AI-Agent_bp.mcpack", work / "bp")
    _extract(packages / "MCBE-AI-Agent_rp.mcpack", work / "rp")
    _prepare_staging(device)
    bp_manifest = _manifest(work / "bp")
    rp_manifest = _manifest(work / "rp")

    _deploy_pack(device, work / "bp", DEV_BP_NAME,
                 f"{layout.root}/development_behavior_packs", layout.app_uid)
    _deploy_pack(device, work / "rp", DEV_RP_NAME,
                 f"{layout.root}/development_resource_packs", layout.app_uid)
    print(f"[PASS] development 包已写入 {layout.root}")

    bp_id = bp_manifest["header"]["uuid"]
    bp_ver = bp_manifest["header"]["version"]
    rp_id = rp_manifest["header"]["uuid"]
    rp_ver = rp_manifest["header"]["version"]

    _verify_remote_pack(device, f"{layout.root}/development_behavior_packs",
                        DEV_BP_NAME, bp_id, bp_ver, require_script=True)
    _verify_remote_pack(device, f"{layout.root}/development_resource_packs",
                        DEV_RP_NAME, rp_id, rp_ver, require_script=False)

    _merge_pack_json(device, layout.world_dir, "world_behavior_packs.json", bp_id, bp_ver,
                     layout.app_uid, evidence)
    _merge_pack_json(device, layout.world_dir, "world_resource_packs.json", rp_id, rp_ver,
                     layout.app_uid, evidence)
    _patch_level_dat(device, layout.world_dir, evidence)
    return {
        "bp_id": bp_id, "bp_version": bp_ver,
        "rp_id": rp_id, "rp_version": rp_ver,
    }


def _merge_pack_json(device: Device, world_dir: str, filename: str, pack_id: str,
                     version: list[int], app_uid: str, evidence: Path) -> None:
    path = f"{world_dir}/{filename}"
    original = b""
    with contextlib.suppress(SmokeError):
        original = device.su_bytes(f"cat {shlex.quote(path)}")
    backup = evidence / "deploy" / f"{filename}.orig"
    backup.parent.mkdir(parents=True, exist_ok=True)
    backup.write_bytes(original)
    try:
        items = json.loads(original.decode("utf-8")) if original.strip() else []
    except json.JSONDecodeError:
        items = []
    items = [item for item in items
             if not (isinstance(item, dict) and item.get("pack_id") == pack_id)]
    items.append({"pack_id": pack_id, "version": version})
    payload = json.dumps(items, ensure_ascii=False).encode("utf-8")
    tmp = f"{STAGING_ROOT}/{filename}.new"
    device.push_bytes(payload, tmp)
    device.su(
        f"cp {shlex.quote(tmp)} {shlex.quote(path)} && "
        f"chown {app_uid}:{app_uid} {shlex.quote(path)} && "
        f"chmod u+rw,go-rwx {shlex.quote(path)} && "
        f"restorecon {shlex.quote(path)} 2>/dev/null || true"
    )
    print(f"[PASS] 激活世界包 {filename}")


# ---------------------------------------------------------------------------
# level.dat：开启 gametest（Beta APIs）与 cheats
# ---------------------------------------------------------------------------


def patch_level_dat(data: bytes) -> tuple[bytes, list[str]]:
    """幂等启用 ``gametest`` 实验与 ``commandsEnabled``。

    Bedrock 1.21.120+ 的 Beta APIs 实验 NBT 键是 ``gametest``（不是 ``beta_apis``）。
    ``/wsserver`` 需要作弊，因此同时置 ``commandsEnabled=1``。
    """
    if len(data) < 12 or data[8] != 0x0A:
        raise SmokeError("level.dat 不是预期的 little-endian NBT")
    version, nbt_len = struct.unpack_from("<II", data, 0)
    if version != 10 or nbt_len != len(data) - 8:
        raise SmokeError(f"level.dat 头异常: version={version} nbt_len={nbt_len} "
                         f"file={len(data)}")
    if struct.unpack_from("<H", data, 9)[0] != 0:
        raise SmokeError("level.dat 根标签名非空，拒绝修改")
    buf = bytearray(data)
    changes: list[str] = []

    def u16(offset: int) -> int:
        return struct.unpack_from("<H", buf, offset)[0]

    def read_str(offset: int) -> tuple[str, int]:
        length = u16(offset)
        return bytes(buf[offset + 2:offset + 2 + length]).decode("utf-8", "replace"), \
            offset + 2 + length

    def payload_end(offset: int, tag: int) -> int:
        if tag == 1:
            return offset + 1
        if tag == 2:
            return offset + 2
        if tag == 3:
            return offset + 4
        if tag == 4:
            return offset + 8
        if tag == 5:
            return offset + 4
        if tag == 6:
            return offset + 8
        if tag == 7:
            return offset + 4 + struct.unpack_from("<i", buf, offset)[0]
        if tag == 8:
            return offset + 2 + u16(offset)
        if tag == 9:
            element = buf[offset]
            count = struct.unpack_from("<i", buf, offset + 1)[0]
            pos = offset + 5
            for _ in range(count):
                pos = payload_end(pos, element)
            return pos
        if tag == 10:
            pos = offset
            while buf[pos] != 0:
                child_tag = buf[pos]
                _, pos = read_str(pos + 1)
                pos = payload_end(pos, child_tag)
            return pos + 1
        if tag == 11:
            return offset + 4 + 4 * struct.unpack_from("<i", buf, offset)[0]
        if tag == 12:
            return offset + 4 + 8 * struct.unpack_from("<i", buf, offset)[0]
        raise SmokeError(f"未知 NBT tag {tag}")

    def children(payload_pos: int) -> tuple[list[tuple[str, int, int, int, int]], int]:
        pos = payload_pos
        out: list[tuple[str, int, int, int, int]] = []
        while buf[pos] != 0:
            tag = buf[pos]
            name, value_pos = read_str(pos + 1)
            end = payload_end(value_pos, tag)
            out.append((name, tag, pos, value_pos, end))
            pos = end
        return out, pos

    root_children, _ = children(11)
    root_by = {name: (tag, header, value, end)
               for name, tag, header, value, end in root_children}

    def insert_byte(name: str, end_offset: int) -> None:
        encoded = name.encode("utf-8")
        tag = b"\x01" + struct.pack("<H", len(encoded)) + encoded + b"\x01"
        buf[end_offset:end_offset] = tag
        changes.append(f"add {name}=1")

    experiments = root_by.get("experiments")
    if experiments is None:
        raise SmokeError("level.dat 缺少 experiments 复合标签，无法安全开启 gametest")
    exp_tag, _, exp_value, _ = experiments
    if exp_tag != 10:
        raise SmokeError("level.dat experiments 不是 compound")

    # 先改已存在的 root 偏移，再向 experiments 插入；避免插入造成偏移漂移。
    if "commandsEnabled" in root_by:
        tag, _, value, _ = root_by["commandsEnabled"]
        if tag != 1:
            raise SmokeError("level.dat commandsEnabled 不是 byte")
        if buf[value] != 1:
            buf[value] = 1
            changes.append("commandsEnabled=1")
    else:
        _, root_end = children(11)
        insert_byte("commandsEnabled", root_end)

    flags = ("experiments_ever_used", "saved_with_toggled_experiments")
    exp_children, exp_end = children(exp_value)
    exp_by = {name: (tag, header, value, end)
              for name, tag, header, value, end in exp_children}
    for name in flags:
        if name in exp_by:
            tag, _, value, _ = exp_by[name]
            if tag != 1:
                raise SmokeError(f"level.dat {name} 不是 byte")
            if buf[value] != 1:
                buf[value] = 1
                changes.append(f"{name}=1")
        else:
            insert_byte(name, exp_end)
            exp_children, exp_end = children(exp_value)
            exp_by = {name: (tag, header, value, end)
                      for name, tag, header, value, end in exp_children}
    if "gametest" not in exp_by:
        # exp_end 是 experiments 复合标签终止符（0x00）的偏移；插在它之前。
        insert_byte("gametest", exp_end)
    if not changes:
        return data, []
    nbt = bytes(buf[8:])
    return struct.pack("<II", 10, len(nbt)) + nbt, changes


def _patch_level_dat(device: Device, world_dir: str, evidence: Path) -> None:
    path = f"{world_dir}/level.dat"
    original = device.su_bytes(f"cat {shlex.quote(path)}")
    backup = evidence / "deploy" / "level.dat.orig"
    backup.parent.mkdir(parents=True, exist_ok=True)
    backup.write_bytes(original)
    patched, changes = patch_level_dat(original)
    if not changes:
        print("[PASS] level.dat 已是 gametest + cheats")
        return
    tmp = f"{STAGING_ROOT}/level.dat.new"
    device.push_bytes(patched, tmp)
    uid = device.su(f"stat -c %u {shlex.quote(world_dir)}").strip()
    device.su(
        f"cp {shlex.quote(tmp)} {shlex.quote(path)} && "
        f"chown {uid}:{uid} {shlex.quote(path)} && "
        f"chmod u+rw,go-rwx {shlex.quote(path)} && "
        f"restorecon {shlex.quote(path)} 2>/dev/null || true"
    )
    print(f"[PASS] level.dat 已更新: {', '.join(changes)}")


# ---------------------------------------------------------------------------
# Host 与网络
# ---------------------------------------------------------------------------


@dataclass
class Host:
    proc: subprocess.Popen[str] | None
    log: Path
    log_handle: Any = None

    def stop(self) -> None:
        if self.proc is None:
            return
        with contextlib.suppress(ProcessLookupError):
            os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
        if self.log_handle is not None:
            self.log_handle.close()


def start_host(cfg: Config, evidence: Path) -> Host:
    log_path = evidence / "server.log"
    if cfg.no_start_host:
        if not port_open(cfg.port):
            raise EnvBlocked(f"--no-start-host 但端口 {cfg.port} 没有监听")
        print(f"[PASS] 复用已有 Host 127.0.0.1:{cfg.port}")
        return Host(proc=None, log=log_path)
    if port_open(cfg.port):
        raise EnvBlocked(f"端口 {cfg.port} 已被占用；复用请加 --no-start-host")
    evidence.mkdir(parents=True, exist_ok=True)
    python = REPO_ROOT / ".venv" / "bin" / "python"
    exe = str(python) if python.exists() else sys.executable
    handle = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [exe, "-u", "cli.py", "serve", "--dev", "--host", "0.0.0.0",
         "--port", str(cfg.port)],
        cwd=REPO_ROOT, stdout=handle, stderr=subprocess.STDOUT, text=True,
        start_new_session=True,
    )

    def ready() -> bool:
        if proc.poll() is not None:
            return False
        # 真实启动标记是 application_started / host_gateway_started；旧脚本等待的
        # server_listening 从未被写入，导致总是 60s 超时。
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
        return port_open(cfg.port) and (
            "application_started" in log_text or "host_gateway_started" in log_text
        )

    if not poll_until(lambda: True if ready() else None, 60, interval=0.5,
                      description="Host 启动"):
        handle.close()
        if proc.poll() is None:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        tail = log_path.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-10:]
        raise SmokeError("Host 未在 60s 内就绪:\n" + "\n".join(tail))
    print(f"[PASS] Host 0.0.0.0:{cfg.port} (pid={proc.pid})")
    return Host(proc=proc, log=log_path, log_handle=handle)


def prepare_endpoint(device: Device, cfg: Config) -> str:
    if cfg.host_ip:
        return f"{cfg.host_ip}:{cfg.port}"
    # 优先 adb reverse；真机 USB+TCP 双传输时设备侧可能报多设备，退回 LAN IP。
    proc = device.run("reverse", f"tcp:{cfg.port}", f"tcp:{cfg.port}",
                      check=False, timeout=15)
    if proc.returncode == 0:
        print(f"[PASS] adb reverse tcp:{cfg.port} -> 127.0.0.1:{cfg.port}")
        return f"127.0.0.1:{cfg.port}"
    print("[WARN] adb reverse 不可用，改用宿主机 LAN IP")
    device_ip = cfg.adb_connect or cfg.serial
    ip = device_ip.split(":", 1)[0] if device_ip and device_ip[0].isdigit() else ""
    if ip:
        route = subprocess.run(["ip", "route", "get", ip], capture_output=True, text=True,
                               timeout=10).stdout
        match = re.search(r"\bsrc\s+(\S+)", route)
        if match:
            return f"{match.group(1)}:{cfg.port}"
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        return f"{probe.getsockname()[0]}:{cfg.port}"
    finally:
        probe.close()


def _tcp_established(device: Device, port: int) -> bool:
    table = device.shell("cat", "/proc/net/tcp", "/proc/net/tcp6", check=False)
    needle = f":{port:04X}"
    for line in table.splitlines():
        fields = line.split()
        if len(fields) >= 4 and fields[3] == "01" and fields[2].endswith(needle):
            return True
    return False


# ---------------------------------------------------------------------------
# 游戏输入
# ---------------------------------------------------------------------------


class Game:
    def __init__(self, device: Device, *, chat_key: int = 50,
                 slash_key: int = 76,
                 chat_button: tuple[int, int] | None = None,
                 chat_field: tuple[int, int] | None = None) -> None:
        self.device = device
        self.adb_keyboard = False
        self.ime_before: str | None = None
        self.connection_id: str | None = None
        self.chat_key = chat_key
        self.slash_key = slash_key
        self.chat_button = chat_button
        self.chat_field = chat_field

    def prepare_ime(self) -> None:
        self.ime_before = self.device.shell(
            "settings", "get", "secure", "default_input_method", check=False
        ).strip() or None
        packages = self.device.shell("pm", "list", "packages", check=False)
        if f"package:{ADB_IME_PACKAGE}" not in packages:
            print("[SKIP] ADBKeyboard 未安装；只能发送 ASCII")
            return
        self.device.shell("ime", "enable", ADB_IME, check=False)
        self.device.shell("ime", "set", ADB_IME, check=False)
        current = self.device.shell(
            "settings", "get", "secure", "default_input_method", check=False
        ).lower()
        self.adb_keyboard = "adbkeyboard" in current
        if self.adb_keyboard:
            print("[PASS] ADBKeyboard 已启用（CJK/emoji 可用）")
        else:
            print("[SKIP] ADBKeyboard 切换失败；只能发送 ASCII")

    def restore_ime(self) -> None:
        if self.ime_before:
            with contextlib.suppress(Exception):
                self.device.shell("ime", "set", self.ime_before, check=False)

    def key(self, code: int) -> None:
        self.device.shell("input", "keyevent", str(code))

    def tap(self, point: tuple[int, int], *, duration_ms: int = 120) -> None:
        # 世界卡片（世界列表）忽略 0ms 的 ``input tap``；用同点 swipe 注入带按住时长的
        # 点击，主菜单与世界卡片都能识别。
        self.device.shell("input", "swipe", str(point[0]), str(point[1]),
                          str(point[0]), str(point[1]), str(duration_ms))

    def type_text(self, text: str) -> None:
        if self.adb_keyboard:
            encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
            self.device.shell("am", "broadcast", "-a", "ADB_INPUT_B64",
                              "--es", "msg", encoded)
        else:
            escaped = text.replace(" ", "%s")
            self.device.shell("input", "text", escaped)

    def submit(self, text: str, *, slash: bool) -> float:
        """输入并回车，返回按下回车后的本地时间戳（首字延迟从这里起算）。

        触控 UI 下 ``input keyevent 76`` 不会打开聊天框，ADBKeyboard 的 commitText
        因此被丢弃。这里改为点击顶部聊天按钮 + 点击底部输入框建立真实的
        ``TextInputProxyEditbox`` 输入连接；只有这条路径失败时才退回按键方案。
        """
        was_open, focused = self.open_chat()
        if focused:
            if was_open:
                self._clear_chat_input()
            self.type_text(("/" if slash else "") + text)
            time.sleep(0.6)
        else:
            print("[WARN] 无法聚焦聊天输入框，退回 keyevent 方案")
            self.key(self.slash_key if slash else self.chat_key)
            time.sleep(1.5)
            self.type_text(text)
            time.sleep(0.6)
        self.key(66)
        return time.time()

    def _clear_chat_input(self, count: int = 16) -> None:
        # ``input keyevent`` 支持一次传多个 keycode，避免每条 adb shell 往返 1s。
        self.device.shell("input", "keyevent", *(["67"] * count))

    def _screen_size(self) -> tuple[int, int]:
        shot = _capture_rgba(self.device)
        return (shot[0], shot[1]) if shot else (1920, 1080)

    def _chat_focused(self) -> bool:
        out = self.device.shell("dumpsys", "input_method", check=False)
        # 聊天框聚焦、键盘弹出时 mInputShown=true，关闭聊天后立刻变回 false。
        # 不能只看 mServedView：MCBE 的 TextInputProxyEditbox 注册较晚，而且关闭
        # 聊天后仍可能残留，无法区分“聊天框开着”和“上一次输入框”。
        return "mInputShown=true" in out

    def open_chat(self) -> tuple[bool, bool]:
        """点击聊天按钮并聚焦输入框，返回 ``(是否聚焦, 是否本来就开着)``。

        “本来开着”表示进入时输入框已有焦点，此时输入框可能残留上次内容，调用方
        需要先清空。坐标默认按截图分辨率等比推导：聊天按钮在顶部水平居中，输入框
        在底部输入栏左侧。默认值来自 1920x1080 实测（按钮 960,45；输入框 900,995）。
        """
        width, height = self._screen_size()
        button = self.chat_button or (width // 2, round(height * 45 / 1080))
        field = self.chat_field or (
            round(width * 900 / 1920), round(height * 995 / 1080)
        )
        already_open = self._chat_focused()
        if not already_open:
            self.tap(button)
            # 真机上聊天界面从点击到可交互约 1s；刚切换过 IME 时更慢，留足时间再点
            # 输入框，否则这次点击会落在还没切换完成的画面上。
            time.sleep(1.5)
        self.tap(field)
        for _ in range(2):
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if self._chat_focused():
                    time.sleep(0.4)  # 等输入连接稳定后再 commitText
                    return True, already_open
                time.sleep(0.2)
            self.tap(field)
        return False, already_open


# ---------------------------------------------------------------------------
# 导航与连接
# ---------------------------------------------------------------------------


def _login_activity(device: Device) -> bool:
    out = device.shell("dumpsys", "activity", "activities", check=False)
    return "WebKitWebViewController" in out or "BrowserLaunchActivity" in out


def _license_denied(device: Device) -> bool:
    out = device.shell("logcat", "-d", "-t", "300", check=False)
    return "MinecraftLicenseCheckerCallback: denied" in out


def launch_game(device: Device) -> None:
    device.shell("am", "force-stop", MCBE_PACKAGE, check=False)
    time.sleep(1)
    device.shell("monkey", "-p", MCBE_PACKAGE, "-c",
                 "android.intent.category.LAUNCHER", "1", check=False)


def _world_open(device: Device, world_dir: str) -> bool:
    """MCBE 打开世界后会在 ``/proc/<pid>/fd`` 持有该世界目录下的 LevelDB 文件。

    注意 fd 指向的是 ``/data/data/...``（``/data/user/0`` 的符号链接目标），
    所以只按 ``minecraftWorlds/<世界目录名>`` 匹配，不能直接匹配完整绝对路径。
    """
    pid = device.shell("pidof", MCBE_PACKAGE, check=False).strip()
    if not pid:
        return False
    world_key = f"minecraftWorlds/{Path(world_dir).name}/"
    out = device.su(
        f"ls -l /proc/{pid.split()[0]}/fd 2>/dev/null "
        f"| grep -F -c -- {shlex.quote(world_key)}",
        check=False,
    )
    try:
        return int(out.strip() or "0") > 0
    except ValueError:
        return False


def _capture_rgba(device: Device, *, timeout: float = 20) -> tuple[int, int, bytes] | None:
    """抓取一帧原始 RGBA（不经 PNG 解码，宿主机无需 Pillow）。"""
    exe = shutil.which("adb") or "adb"
    base = [exe] + (["-s", device.serial] if device.serial else [])
    proc = subprocess.run(base + ["exec-out", "screencap"], capture_output=True, timeout=timeout)
    if proc.returncode != 0 or len(proc.stdout) < 16:
        return None
    width, height, fmt = struct.unpack_from("<III", proc.stdout, 0)
    if fmt not in (1, 2) or width <= 0 or height <= 0:
        return None
    body = proc.stdout[12:]
    if len(body) < width * height * 4:
        return None
    return width, height, body


def _region_mean(body: bytes, width: int, height: int,
                 box: tuple[int, int, int, int], step: int = 8) -> tuple[float, float, float]:
    x0, y0, x1, y1 = box
    x0, x1 = max(0, x0), min(width, x1)
    y0, y1 = max(0, y0), min(height, y1)
    total = [0.0, 0.0, 0.0]
    count = 0
    for y in range(y0, y1, step):
        for x in range(x0, x1, step):
            index = (y * width + x) * 4
            total[0] += body[index]
            total[1] += body[index + 1]
            total[2] += body[index + 2]
            count += 1
    if not count:
        return (0.0, 0.0, 0.0)
    return (total[0] / count, total[1] / count, total[2] / count)


def _scaled_box(cfg: Config, box: tuple[int, int, int, int], width: int,
                height: int) -> tuple[int, int, int, int]:
    """坐标按 1920x1080（本类设备横屏）给出；其他分辨率等比缩放。"""
    sx, sy = width / 1920.0, height / 1080.0
    return (round(box[0] * sx), round(box[1] * sy), round(box[2] * sx), round(box[3] * sy))


def _screen_state(device: Device, cfg: Config, world_dir: str) -> str:
    """判定当前画面：``world`` / ``world_list`` / ``main_menu`` / ``login`` / ``unknown``。

    MCBE 的 UI 是 OpenGL 直接渲染，``uiautomator dump`` 只能看到一个空 View，因此用
    原始截图的区域颜色做状态判定：世界列表顶部是浅灰标题栏且右侧有绿色「创建新世界」
    按钮；主菜单中间是绿色「游戏」按钮。分辨率按 1920x1080 基准等比缩放。
    """
    if _world_open(device, world_dir):
        return "world"
    if _login_activity(device):
        return "login"
    shot = _capture_rgba(device)
    if shot is None:
        return "unknown"
    width, height, body = shot
    top = _region_mean(body, width, height, _scaled_box(cfg, (600, 40, 1200, 120), width, height))
    create = _region_mean(body, width, height,
                          _scaled_box(cfg, (1300, 320, 1800, 400), width, height))
    play = _region_mean(body, width, height, _scaled_box(cfg, (880, 440, 1040, 490), width, height))
    if top[0] > 150 and top[1] > 150 and create[1] > 100 and create[1] > create[0] + 20:
        return "world_list"
    if play[1] > 90 and play[1] > play[0] + 40 and play[1] > play[2] + 40:
        return "main_menu"
    if sum(top) / 3 > 150 and sum(play) / 3 < 120:
        # 浅色标题栏但绿色按钮不在预期位置：仍按世界列表处理（例如按钮位移）。
        return "world_list"
    return "unknown"


def wake_device(device: Device) -> None:
    """点亮屏幕并消除 keyguard；屏幕已亮时这些命令是幂等的。"""
    with contextlib.suppress(SmokeError):
        device.shell("input", "keyevent", "224", check=False)  # KEYCODE_WAKEUP
    with contextlib.suppress(SmokeError):
        device.shell("wm", "dismiss-keyguard", check=False)
    with contextlib.suppress(SmokeError):
        device.shell("input", "keyevent", "82", check=False)  # KEYCODE_MENU


def enter_world(device: Device, cfg: Config, game: Game, world_dir: str) -> None:
    wake_device(device)
    launch_game(device)
    # 启动到主菜单通常 <30s，进入世界后加载还要 30-60s；两段预算相加，
    # 否则慢设备会在「正在加载」阶段被误判为进世界失败。
    deadline = time.monotonic() + cfg.launch_wait + cfg.world_wait
    print(f"[INFO] 启动 MC，到主菜单 {cfg.launch_wait:.0f}s + 世界加载 "
          f"{cfg.world_wait:.0f}s，轮询画面状态直到进入世界")
    last_tap_at = 0.0
    last_state = ""
    while time.monotonic() < deadline:
        state = _screen_state(device, cfg, world_dir)
        if state == "world":
            # LevelDB fd 在「正在加载」阶段就已出现；给世界几秒真正加载完，
            # /wsserver 重试循环仍会覆盖剩余时间。
            time.sleep(5)
            print("[PASS] 世界已打开")
            return
        if state == "login":
            raise EnvBlocked(
                "Minecraft 正在等待 Microsoft/Xbox 登录。Android 版进入世界必须登录；"
                "请在设备上完成登录（或修复该 APK 的许可证校验）后重试。"
            )
        if _license_denied(device):
            print("[WARN] logcat 出现 MinecraftLicenseCheckerCallback: denied；"
                  "若世界点不开，先修复许可证/登录。")
        now = time.monotonic()
        # 只有画面稳定在已知状态时才点击，且同一状态至少间隔 4s，避免连点。
        if state in ("main_menu", "world_list") and (
            state != last_state or now - last_tap_at >= 4.0
        ):
            point = cfg.play_button if state == "main_menu" else cfg.world_card
            print(f"[INFO] 画面={state}，点击 {point}")
            game.tap(point)
            last_tap_at = now
            last_state = state
        elif state == "unknown" and _screen_off(device):
            # 启动/Loading 画面：保持等待，屏幕若熄灭则重新点亮。
            wake_device(device)
        time.sleep(1.5)
    if _world_open(device, world_dir):
        print("[PASS] 世界已打开")
        return
    raise EnvBlocked(
        f"{cfg.launch_wait:.0f}s + {cfg.world_wait:.0f}s 内没有进入世界"
        f"（最后画面 {last_state or 'unknown'}）。"
        "常见原因：Xbox 未登录、世界卡片坐标不对"
        "（用 --play-button / --world-card 覆盖）、或设备过慢。"
    )


def _screen_off(device: Device) -> bool:
    out = device.shell("dumpsys", "power", check=False)
    return "mWakefulness=Asleep" in out or "Display Power: state=OFF" in out


def connect_server(device: Device, cfg: Config, endpoint: str, game: Game) -> None:
    host_port = cfg.port
    deadline = time.monotonic() + cfg.enter_timeout
    started = _iso_now()
    attempt = 0
    while time.monotonic() < deadline:
        attempt += 1
        # 连接可能只存活到 admission 阶段（Addon 版本不匹配时握手会失败并立刻断开），
        # 8s 一次的 TCP 快照很容易错过；Host 的 connection_created 才是可靠证据。
        connection_id = _latest_connection_id(started)
        if _tcp_established(device, host_port) or connection_id is not None:
            print(f"[PASS] 已连接 {endpoint}（第 {attempt} 次尝试）")
            time.sleep(1.5)
            game.connection_id = _latest_connection_id(started) or connection_id
            return
        if _login_activity(device):
            raise EnvBlocked("连接前弹出了 Xbox 登录页；请先完成登录。")
        game.submit(f"wsserver {endpoint}", slash=True)
        print(f"[INFO] 已发送 /wsserver {endpoint}（第 {attempt} 次），等待连接")
        time.sleep(8)
    raise EnvBlocked(
        f"{cfg.enter_timeout:.0f}s 内没有连上 {endpoint}。常见原因：世界未进入、"
        "Xbox 未登录、`/wsserver` 未执行。请确认世界已加载后加 --in-world 重试。"
    )


# ---------------------------------------------------------------------------
# 回复与延迟
# ---------------------------------------------------------------------------


def _log_dir() -> Path:
    logging_cfg = load_json_config().get("logging") or {}
    log_dir = Path(logging_cfg.get("log_dir") or "logs")
    return log_dir if log_dir.is_absolute() else REPO_ROOT / log_dir


def _raw_log_path() -> Path:
    logging_cfg = load_json_config().get("logging") or {}
    files = logging_cfg.get("files") or {}
    return _log_dir() / (files.get("websocket_raw") or "websocket.log")


def _latest_connection_id(since: str) -> str | None:
    """从共享 app.log 找 ``since`` 之后最新的 connection_id。

    Host 可能不是本脚本启动的，app.log 会被多个进程写入；用时间窗口取最新一条，
    后续 tellraw 再按 connection_id 过滤，避免把用户并发聊天的回复算进延迟。
    """
    path = _log_dir() / "app.log"
    if not path.exists():
        return None
    pattern = re.compile(
        r"^(\S+) \[info\] connection_created \[[^\]]+\] connection_id=(\S+)"
    )
    found: str | None = None
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            match = pattern.match(line)
            if match and match.group(1) >= since:
                found = match.group(2)
    return found


def _iso_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _events_since(path: Path, since: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    if not path.exists():
        return events
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(item, dict):
                continue
            timestamp = item.get("timestamp")
            if isinstance(timestamp, str) and timestamp >= since:
                events.append(item)
    return events


def wait_reply(since: str, timeout: float,
               quiet: float = 2.5,
               connection_id: str | None = None) -> tuple[float, float, str, int] | None:
    """返回 (首个 tellraw 时间, 最后一个 tellraw 时间, 文本, chunk 数)。

    原始 websocket 日志只记录 outbound tellraw，没有 ``text.done``。首字用第一条
    tellraw，总耗时用最后一个 chunk；连续 ``quiet`` 秒没有新 chunk 视为本轮结束。
    传入 ``connection_id`` 时只统计该连接，避免把共享日志里其他玩家的回复算进来。
    """
    path = _raw_log_path()
    start = time.monotonic()
    first_ts: float | None = None
    last_ts: float | None = None
    last_change = start
    text = ""
    chunk_count = 0
    while time.monotonic() - start < timeout:
        tellraws = [event for event in _events_since(path, since)
                    if event.get("event") == "websocket_response_sent"
                    and event.get("command_type") == "tellraw"
                    and (event.get("source") in {"agent", "agent_chunked"}
                         or "请先登录" in (event.get("command_line") or ""))
                    and (connection_id is None
                         or event.get("connection_id") == connection_id)]
        if tellraws:
            stamps = [event.get("timestamp") for event in tellraws]
            if all(isinstance(stamp, str) for stamp in stamps):
                parsed = [datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
                          for stamp in stamps]  # type: ignore[union-attr]
                text = "".join(str(event.get("command_line") or "") for event in tellraws)
                chunk_count = max(chunk_count, len(tellraws))
                if first_ts is None:
                    first_ts = parsed[0]
                if last_ts is None or parsed[-1] > last_ts:
                    last_ts = parsed[-1]
                    last_change = time.monotonic()
        if (first_ts is not None and last_ts is not None
                and time.monotonic() - last_change >= quiet):
            return first_ts, last_ts, text, chunk_count
        time.sleep(0.3)
    if first_ts is None or last_ts is None:
        return None
    return first_ts, last_ts, text, chunk_count


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def run_case(device: Device, game: Game, cfg: Config, case: str) -> dict[str, Any]:
    slash = case.startswith("/")
    out: dict[str, Any] = {"case": case, "status": FAIL}
    if not game.adb_keyboard and any(ord(ch) > 127 for ch in case):
        out["status"] = SKIP
        out["detail"] = "ADBKeyboard 未安装，跳过 CJK"
        print(f"[SKIP] {case} — ADBKeyboard 未安装")
        return out
    since = _iso_now()
    t0 = game.submit(case[1:] if slash else case, slash=slash)
    reply = wait_reply(since, cfg.reply_timeout, connection_id=game.connection_id)
    if reply is None:
        out["detail"] = f"{cfg.reply_timeout:.0f}s 内没有 tellraw 回复"
        print(f"[FAIL] {case} — {out['detail']}")
        return out
    first_ts, last_ts, text, chunks = reply
    if "请先登录" in text:
        out["detail"] = "Host 返回未登录提示；换 --dev Host 或先在聊天框发送 #login <password>"
        print(f"[FAIL] {case} — {out['detail']}")
        return out
    first_ms = max(0.0, (first_ts - t0) * 1000)
    total_ms = max(first_ms, (last_ts - t0) * 1000)
    out.update({
        "status": PASS,
        "first_token_ms": round(first_ms, 1),
        "total_ms": round(total_ms, 1),
        "chunks": chunks,
    })
    print(f"[PASS] {case} — 首字 {first_ms:.0f}ms，总 {total_ms:.0f}ms")
    return out


def print_plan(cfg: Config) -> None:
    print("计划：")
    print(f"  serial       : {cfg.serial or cfg.adb_connect or '<第一个在线设备>'}"
          f"{' (adb connect)' if cfg.adb_connect else ''}")
    print(f"  host         : 0.0.0.0:{cfg.port}"
          f"{' (复用已有)' if cfg.no_start_host else ''}")
    print(f"  世界         : {cfg.world_name or '<唯一世界>'}")
    build = "构建 + " if not cfg.skip_build and not cfg.skip_deploy else ""
    deploy = "部署 + " if not cfg.skip_deploy else ""
    print(f"  流程         : {build}{deploy}"
          f"{'自动进世界 + ' if cfg.enter_world else ''}聊天")
    print(f"  消息         : {cfg.messages}")
    print(f"  证据目录     : {cfg.evidence_dir}")


def main(argv: list[str] | None = None) -> int:
    cfg = build_config(argv)
    if cfg.dry_run:
        print_plan(cfg)
        return 0
    cfg.evidence_dir.mkdir(parents=True, exist_ok=True)
    try:
        serial = resolve_serial(cfg)
        device = Device(serial)
        device.run("get-state", timeout=15)
    except (EnvBlocked, SmokeError) as exc:
        print(f"[BLOCKED] {exc}", file=sys.stderr)
        return 2
    print(f"[PASS] adb 设备 {serial}")

    results: dict[str, Any] = {"serial": serial, "port": cfg.port,
                               "cases": [], "deployed": {}}
    host: Host | None = None
    game: Game | None = None
    try:
        layout = detect_layout(device, cfg)
        print(f"[PASS] 数据根 {layout.root} / 世界 {layout.world_name}")
        results["world"] = layout.world_name
        results["world_dir"] = layout.world_dir
        if not cfg.skip_deploy:
            results["deployed"] = deploy_packs(device, layout, cfg, cfg.evidence_dir)
        elif not cfg.enter_world:
            print("[SKIP] --in-world：跳过部署（避免改运行中的世界）；"
                  "需要更新先跑 --deploy-only")
        else:
            print("[SKIP] development 包部署（--skip-deploy）")
        if cfg.deploy_only:
            print("[DONE] --deploy-only：包已部署，游戏已关闭。")
            print(f"[NEXT] 进入世界并聊天：{sys.argv[0]} --serial {serial} --enter-world "
                  f"--skip-build --port {cfg.port}")
            return 0

        host = start_host(cfg, cfg.evidence_dir)
        endpoint = prepare_endpoint(device, cfg)
        print(f"[INFO] 游戏内连接地址 {endpoint}")

        game = Game(device, chat_key=cfg.chat_key, slash_key=cfg.slash_key,
                    chat_button=cfg.chat_button, chat_field=cfg.chat_field)
        game.prepare_ime()
        if cfg.enter_world:
            enter_world(device, cfg, game, layout.world_dir)
        else:
            print("[INFO] --in-world：跳过启动/导航")
        connect_server(device, cfg, endpoint, game)
        results["endpoint"] = endpoint
        results["connection_id"] = game.connection_id
        if cfg.connect_only:
            results["connected"] = True
            print(f"[PASS] --connect-only：已连接 {endpoint}，停止")
            return 0

        for message in cfg.messages:
            results["cases"].append(run_case(device, game, cfg, message))
    except EnvBlocked as exc:
        print(f"[BLOCKED] {exc}", file=sys.stderr)
        results["blocked"] = str(exc)
        return 2
    except SmokeError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        results["error"] = str(exc)
        return 1
    finally:
        if game is not None:
            game.restore_ime()
        if host is not None and not cfg.keep_host:
            host.stop()
        (cfg.evidence_dir / "results.json").write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    if not results["cases"]:
        print("[FAIL] 没有执行任何聊天用例", file=sys.stderr)
        return 1
    return 0 if all(case.get("status") == PASS for case in results["cases"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
