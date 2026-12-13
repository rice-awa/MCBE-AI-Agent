"""工作区外准备并验证 esbuild。只把平台原生可执行文件放入缓存。"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from services.agent.export.compiler import find_esbuild

VERSION = "0.27.7"
_BINARY = "esbuild.exe" if os.name == "nt" else "esbuild"
_RECOVERY = "请检查 npm 和网络，或设置 agent.workspace.export.esbuild_path 后重启。"


def _version(binary: Path) -> str | None:
    if not binary.is_file():
        return None
    try:
        result = subprocess.run(
            [str(binary), "--version"], cwd=binary.parent, capture_output=True,
            timeout=5, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    version = result.stdout.decode("ascii", errors="replace").strip()
    return version if re.fullmatch(r"\d+\.\d+\.\d+", version) else None


def _install(folder: Path) -> Path:
    npm = shutil.which("npm")
    if not npm:
        raise RuntimeError("未找到 npm")
    result = subprocess.run(
        [npm, "install", "--prefix", str(folder), "--ignore-scripts",
         "--include=optional", "--no-audit", "--no-fund", "--fetch-retries=1",
         f"esbuild@{VERSION}"],
        cwd=folder, timeout=60, capture_output=True,
    )
    if result.returncode:
        # npm 的原始错误可能包含私有仓库地址或访问凭据。
        code = re.search(rb"\bcode ([A-Z][A-Z0-9_]+)\b", result.stderr)
        reason = code[1].decode("ascii") if code else str(result.returncode)
        raise RuntimeError(f"npm 安装失败（{reason}）")
    for binary in (folder / "node_modules" / "@esbuild").glob(f"*/**/{_BINARY}"):
        if _version(binary) == VERSION:
            return binary
    raise RuntimeError(f"未找到匹配当前平台的 esbuild {VERSION}")


@dataclass(slots=True)
class WorkspaceCompiler:
    path: str | None = None
    version: str | None = None
    error: str | None = None

    def prepare(self, configured: str, root: Path) -> None:
        self.path = self.version = self.error = None
        try:
            candidate = find_esbuild(configured)
            if candidate:
                binary = Path(candidate).resolve()
                if not binary.is_relative_to(root) and (version := _version(binary)):
                    self.path, self.version = str(binary), version
                    return
            if configured != "esbuild":
                raise RuntimeError("指定的 esbuild 不存在、位于工作区内或版本检查失败")
            base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
            cache = (base / "mcbe-ai-agent" / "esbuild" / VERSION / _BINARY).resolve()
            if cache.is_relative_to(root):
                raise RuntimeError("编译器缓存不能位于工作区内")
            if _version(cache) != VERSION:
                cache.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=cache.parent) as stage:
                    binary = _install(Path(stage))
                    binary.replace(cache)
            self.path, self.version = str(cache), VERSION
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
            cause = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
            self.error = f"{cause}。{_RECOVERY}"
            logging.getLogger(__name__).warning("工作区编译器不可用：%s", self.error)
