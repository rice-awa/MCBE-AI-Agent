"""最小可降级的 TypeScript 编译步骤（esbuild）。

编译是导出的输入而不是新的运行时依赖：找不到 esbuild 时只有 TS 导出的
``runtime`` 模式失败（``ESBUILD_MISSING``），JS 执行与其他功能完全不受影响。
成功产物落在 ``<workspace>/build/<compile_hash>/main.js``；同一工作区的
``runtime`` / ``dev`` 导出复用这份缓存，第二次导出不再调用 esbuild。运行时执行
通道（``eval_execute``）直接执行 JS，不读取该缓存。编译以工作区为 cwd、入口用
相对路径，产物里的模块注释只含工作区相对路径。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

from services.agent.export.models import (
    CompileArtifact,
    CompileDiagnostic,
    ExportErrorCode,
)
from services.agent.workspace_io import compiler_output, disk_io

BUILD_DIR = "build"
_SCHEDULER = (
    Path(__file__).resolve().parents[3]
    / "MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/scheduler.ts"
)


def standalone_scheduler() -> str:
    """Bundle the Addon's actual scheduler, without bridge or host bindings."""
    return (
        'import { system } from "@minecraft/server";\n'
        + _SCHEDULER.read_text(encoding="utf-8")
        + "\nexport const ctx = new Scheduler(() => true).context(system);\n"
    )


SCRIPT_SUFFIXES = frozenset({".ts", ".tsx", ".mts", ".js", ".mjs", ".jsx"})
_SOURCE_SUFFIXES = SCRIPT_SUFFIXES | {".cjs", ".cts"}
_SKIP_DIRS = frozenset({"build", "node_modules", ".git"})
_LOG_LIMIT_BYTES = 8 * 1024
_MAX_DIAGNOSTICS = 20

_ERROR_MESSAGE_PATTERN = re.compile(r"\[ERROR\]\s*(.+)$")
_LOCATION_PATTERN = re.compile(r"^\s*(\S+?):(\d+):(\d+):\s*$")
_ANSI_PATTERN = re.compile(r"\x1b\[[0-9;]*m")


class CompileError(Exception):
    """编译失败 / 超时 / 工具链 I/O 错误；``code`` 是稳定错误码。"""

    def __init__(
        self,
        code: ExportErrorCode,
        message: str,
        diagnostics: tuple[CompileDiagnostic, ...] = (),
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.diagnostics = diagnostics


def find_esbuild(path: str) -> str | None:
    """定位 esbuild；含路径分隔符时按文件校验，否则按 ``PATH`` 查找。"""

    value = path.strip()
    if not value:
        return None
    if "/" in value or "\\" in value or os.sep in value:
        candidate = Path(value).expanduser()
        if (
            candidate.is_file()
            and os.access(candidate, os.X_OK)
        ):
            return str(candidate)
        return None
    return shutil.which(value)


def _workspace_files(root: Path) -> Iterable[Path]:
    for directory, names, files in os.walk(root):
        names[:] = [name for name in names if name not in _SKIP_DIRS]
        for name in files:
            yield Path(directory) / name


def source_files(root: Path) -> list[Path]:
    """源码工程保留脚本与 JSON；esbuild 的运行图不包含仅供类型检查的输入。"""
    return [
        path for path in _workspace_files(root)
        if path.suffix in _SOURCE_SUFFIXES or path.suffix == ".json"
    ]


def _dependencies(root: Path, metadata: Path, shim: Path) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """只消费 esbuild 从入口解析出的图，不解析注释或已擦除的类型引用。"""
    modules: set[str] = set()
    paths = []
    try:
        inputs = json.loads(metadata.read_text(encoding="utf-8"))["inputs"]
        for name, data in inputs.items():
            path = (root / name).resolve()
            if path == shim.resolve():
                continue
            if (not path.is_relative_to(root.resolve())
                    or path.suffix not in _SOURCE_SUFFIXES | {".json"}
                    or any(p in _SKIP_DIRS for p in Path(name).parts[:-1])):
                raise CompileError(ExportErrorCode.COMPILE_FAILED,
                                   f"入口引用了工作区外或不支持的文件：{name}")
            paths.append(path.relative_to(root.resolve()).as_posix())
            for edge in data["imports"]:
                if edge.get("external"):
                    module = edge["path"]
                    if not module.startswith("@minecraft/"):
                        raise CompileError(ExportErrorCode.THIRD_PARTY_IMPORT,
                                           f"{name} 引用了不支持的第三方依赖：{module}")
                    modules.add(module)
    except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
        raise CompileError(ExportErrorCode.COMPILE_FAILED, "无法读取 esbuild 输入清单。") from exc
    return tuple(sorted(modules)), tuple(paths)


def source_digest(
    root: Path, files: Iterable[Path] | None = None, *, adapter: str = ""
) -> str:
    """源码集合的内容摘要，用作编译缓存键（相对路径 + 字节）。"""

    selected = list(files) if files is not None else _workspace_files(root)
    digest = hashlib.sha256()
    if adapter:
        digest.update(adapter.encode("utf-8"))
        digest.update(b"\0")
    for path in sorted(
        selected, key=lambda item: item.relative_to(root).as_posix()
    ):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        data = path.read_bytes()
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


def artifact_dir(root: Path, compile_hash: str) -> Path:
    return root / BUILD_DIR / compile_hash


def cached_artifact(root: Path, compile_hash: str) -> CompileArtifact | None:
    """按产物 hash 读取 ``build/<hash>/main.js``（存在且非空时才算命中）。"""

    target = artifact_dir(root, compile_hash) / "main.js"
    try:
        js = target.read_bytes()
    except OSError:
        return None
    if not js:
        return None
    return CompileArtifact(
        js=js,
        compile_hash=compile_hash,
        byte_count=len(js),
        cached=True,
    )


def _load_cached_by_source(
    root: Path, digest: str, entry: str
) -> CompileArtifact | None:
    """在已有 ``build/*/meta.json`` 中找同入口、同源码的产物。"""

    build_root = root / BUILD_DIR
    if not build_root.is_dir():
        return None
    for meta_path in sorted(build_root.glob("*/meta.json")):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (
            not isinstance(meta, dict)
            or meta.get("source_hash") != digest
            or meta.get("entry") != entry
            or meta.get("target") != "esm-es2022-neutral-graph-v1"
        ):
            continue
        compile_hash = meta.get("compile_hash")
        if not isinstance(compile_hash, str) or compile_hash != meta_path.parent.name:
            continue
        modules, inputs = meta.get("modules"), meta.get("inputs")
        if not isinstance(modules, list) or not isinstance(inputs, list):
            continue
        if not all(isinstance(i, str) for i in modules + inputs):
            continue
        artifact = cached_artifact(root, compile_hash)
        if artifact is not None:
            return replace(artifact, modules=tuple(modules), inputs=tuple(inputs))
    return None


def _write_cache(
    root: Path,
    artifact: CompileArtifact,
    *,
    entry: str,
    source_hash: str,
) -> None:
    target_dir = artifact_dir(root, artifact.compile_hash)
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / "main.js").write_bytes(artifact.js)
    meta = {
        "entry": entry,
        "target": "esm-es2022-neutral-graph-v1",
        "compile_hash": artifact.compile_hash,
        "source_hash": source_hash,
        "bytes": artifact.byte_count,
        "modules": artifact.modules,
        "inputs": artifact.inputs,
        "created_at": _now(),
    }
    (target_dir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _truncate(value: bytes) -> str:
    text = value[:_LOG_LIMIT_BYTES].decode("utf-8", errors="replace")
    if len(value) > _LOG_LIMIT_BYTES:
        text += "\n...（输出已截断）"
    return _ANSI_PATTERN.sub("", text)


def parse_diagnostics(
    output: str, root: Path, entry: str
) -> tuple[CompileDiagnostic, ...]:
    """把 esbuild 的文本日志解析为 ``file/line/column/message``。"""

    diagnostics: list[CompileDiagnostic] = []
    pending: str | None = None
    for raw_line in output.splitlines():
        line = _ANSI_PATTERN.sub("", raw_line)
        message_match = _ERROR_MESSAGE_PATTERN.search(line)
        if message_match is not None:
            if pending is not None and len(diagnostics) < _MAX_DIAGNOSTICS:
                diagnostics.append(
                    CompileDiagnostic(
                        file=entry, line=None, column=None, message=pending
                    )
                )
            pending = message_match.group(1).strip()
            continue
        location = _LOCATION_PATTERN.match(line)
        if location is not None and pending is not None:
            file_value = _relative_display(root, location.group(1))
            diagnostics.append(
                CompileDiagnostic(
                    file=file_value,
                    line=int(location.group(2)),
                    column=int(location.group(3)),
                    message=pending,
                )
            )
            pending = None
            if len(diagnostics) >= _MAX_DIAGNOSTICS:
                break
    if pending is not None and len(diagnostics) < _MAX_DIAGNOSTICS:
        diagnostics.append(
            CompileDiagnostic(
                file=entry, line=None, column=None, message=pending
            )
        )
    return tuple(diagnostics)


def _relative_display(root: Path, value: str) -> str:
    path = Path(value)
    if not path.is_absolute():
        return path.as_posix()
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


def _command(
    esbuild: str, entry_rel: str, outfile: Path
) -> list[str]:
    return [
        esbuild,
        entry_rel,
        "--bundle",
        "--format=esm",
        "--platform=neutral",
        "--target=es2022",
        "--packages=external",
        f"--metafile={outfile.with_suffix('.json')}",
        f"--outfile={outfile}",
        "--log-level=warning",
        "--log-limit=20",
        "--color=false",
    ]


async def compile_workspace(
    root: Path,
    entry_rel: str,
    *,
    esbuild_path: str,
    timeout_seconds: float,
    cache_root: Path | None = None,
    compiler_version: str | None = None,
) -> CompileArtifact:
    """编译工作区入口并写入构建缓存；失败时抛 :class:`CompileError`。"""

    esbuild = find_esbuild(esbuild_path)
    if esbuild is None:
        raise CompileError(
            ExportErrorCode.ESBUILD_MISSING,
            f"host 未找到 esbuild（{esbuild_path}），无法编译 TypeScript。",
        )
    adapter = standalone_scheduler() if _SCHEDULER.is_file() else ""
    artifact_root = cache_root or root
    binary = Path(esbuild).resolve()
    stat = binary.stat()
    identity = f"{binary}:{compiler_version}:{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ctime_ns}"
    digest = await disk_io(lambda: source_digest(root, adapter=adapter + identity))
    cached = await disk_io(lambda: _load_cached_by_source(artifact_root, digest, entry_rel))
    if cached is not None:
        return cached

    with tempfile.TemporaryDirectory(prefix="mcbe-export-") as tmp:
        outfile = Path(tmp) / "main.js"
        try:
            command = _command(esbuild, entry_rel, outfile)
            module = Path(tmp) / "agent.ts"
            if adapter:
                module.write_text(adapter, encoding="utf-8")
                command.append(f"--alias:@minecraft/agent={module}")
            process = await asyncio.create_subprocess_exec(
                *command,
                cwd=str(root),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            raise CompileError(
                ExportErrorCode.IO_ERROR, f"无法启动 esbuild: {exc}"
            ) from exc
        try:
            stdout, stderr = await compiler_output(process, timeout_seconds)
        except TimeoutError as exc:
            raise CompileError(
                ExportErrorCode.COMPILE_TIMEOUT,
                f"编译超过 {timeout_seconds:g} 秒，已终止 esbuild。",
            ) from exc

        output = _truncate(stdout + b"\n" + stderr)
        if process.returncode != 0:
            diagnostics = parse_diagnostics(output, root, entry_rel)
            raise CompileError(
                ExportErrorCode.COMPILE_FAILED,
                (diagnostics[0].message if diagnostics else "TypeScript 编译失败。"),
                diagnostics,
            )
        try:
            modules, inputs = await disk_io(
                lambda: _dependencies(root, outfile.with_suffix(".json"), module)
            )
            js = outfile.read_bytes()
        except OSError as exc:
            raise CompileError(
                ExportErrorCode.IO_ERROR, f"读取编译产物失败: {exc}"
            ) from exc
    if not js:
        raise CompileError(
            ExportErrorCode.COMPILE_FAILED, "esbuild 没有产出任何内容。"
        )
    compile_hash = hashlib.sha256(js).hexdigest()[:16]
    artifact = CompileArtifact(
        js=js, compile_hash=compile_hash, byte_count=len(js), modules=modules, inputs=inputs,
        new_directory=not artifact_dir(artifact_root, compile_hash).exists(),
    )
    try:
        _write_cache(artifact_root, artifact, entry=entry_rel, source_hash=digest)
    except OSError as exc:
        raise CompileError(
            ExportErrorCode.IO_ERROR, f"写入构建缓存失败: {exc}"
        ) from exc
    return artifact


__all__ = [
    "BUILD_DIR",
    "CompileError",
    "artifact_dir",
    "cached_artifact",
    "compile_workspace",
    "find_esbuild",
    "parse_diagnostics",
    "source_digest",
    "source_files",
]
