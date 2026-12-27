"""从本次隔离快照编译入口，产物仅在本次导出内使用。

入口路径相对于快照根目录，避免在产物的模块注释中泄露主机路径。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from services.agent.export.models import (
    CompileArtifact,
    CompileDiagnostic,
    ExportErrorCode,
)
from services.agent.preflight.prepare import NODE, ROOT
from services.agent.workspace_io import compiler_output, disk_io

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


def workspace_entry(raw: str) -> Path | None:
    """规范化工作区相对入口；存在性在本次无链接快照内校验。"""
    path = Path(raw.strip())
    if (path.is_absolute() or ".." in path.parts or path.suffix not in SCRIPT_SUFFIXES
            or path.name.endswith((".d.ts", ".d.mts"))
            or re.search(r'[\\:"*?\x00-\x1f]', raw)):
        return None
    return path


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


def _rescue_sources(root: Path) -> list[Path]:
    """缺少解析器时保留脚本与 JSON，同时向调用者报告未裁剪。"""
    return [
        path for path in _workspace_files(root)
        if path.suffix in _SOURCE_SUFFIXES or path.suffix == ".json"
    ]


Edge = tuple[str, str, str]


def _dependencies(
    root: Path, metadata: Path, shims: set[Path],
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[Edge, ...]]:
    """只消费 esbuild 从入口解析出的图，不解析注释或已擦除的类型引用。"""
    modules: set[str] = set()
    paths = []
    edges = []
    root = root.resolve()
    try:
        inputs = json.loads(metadata.read_text(encoding="utf-8"))["inputs"]
        for name, data in inputs.items():
            path = (root / name).resolve()
            if path in shims:
                continue
            if (not path.is_relative_to(root)
                    or path.suffix not in _SOURCE_SUFFIXES | {".json"}
                    or any(p in _SKIP_DIRS for p in Path(name).parts[:-1])):
                raise CompileError(ExportErrorCode.COMPILE_FAILED,
                                   f"入口引用了工作区外或不支持的文件：{name}")
            paths.append(path.relative_to(root).as_posix())
            for edge in data["imports"]:
                if edge.get("external"):
                    module = edge["path"]
                    if not module.startswith("@minecraft/"):
                        raise CompileError(ExportErrorCode.THIRD_PARTY_IMPORT,
                                           f"{name} 引用了不支持的第三方依赖：{module}")
                    modules.add(module)
                elif (root / edge["path"]).resolve() not in shims:
                    target = edge["path"]
                    original = edge.get("original")
                    if not original or target.endswith((".d.ts", ".d.mts", ".d.cts")):
                        raise CompileError(ExportErrorCode.COMPILE_FAILED,
                                           f"{name} 的引用 {original or target} 不是可独立构建的运行模块：{target}")
                    edges.append((name, original, target))
    except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
        raise CompileError(ExportErrorCode.COMPILE_FAILED, "无法读取 esbuild 输入清单。") from exc
    return tuple(sorted(modules)), tuple(paths), tuple(edges)


def _compare_edges(actual: tuple[Edge, ...], selected: Iterable[Edge]) -> None:
    expected = {(source, specifier): target for source, specifier, target in selected}
    for source, specifier, target in actual:
        choice = expected.get((source, specifier))
        if choice != target:
            raise CompileError(
                ExportErrorCode.COMPILE_FAILED,
                f"{source} 引用 {specifier} 的解析不一致：{choice or '未解析'} / {target}",
            )


def validate_execution_inputs(root: Path, shims: set[Path], selected: Iterable[Edge]) -> None:
    _, _, edges = _dependencies(root, root / "workspace.meta.json", shims)
    _compare_edges(edges, selected)


@dataclass(frozen=True)
class DevInputs:
    files: list[Path]
    modules: tuple[str, ...]
    runtime: tuple[str, ...]
    warnings: tuple[str, ...] = ()


def _type_parser() -> tuple[str, Path] | None:
    local = ROOT / "node_modules"
    node = str(local / NODE) if (local / NODE).is_file() else shutil.which("node")
    if node:
        for modules in (local, ROOT.parents[2] / "MCBE-AI-Agent-addon/node_modules"):
            ts = modules / "typescript/lib/typescript.js"
            if ts.is_file():
                return node, ts
    return None


async def dev_inputs(
    root: Path, entry: str, artifact: CompileArtifact | None, timeout: float,
    *, explicit_entry: bool,
) -> DevInputs:
    """复用本次编译的输入及引用边，补齐仅用于开发的类型依赖。"""
    parser = _type_parser()
    if not parser:
        if explicit_entry:
            raise CompileError(
                ExportErrorCode.COMPILE_FAILED,
                f"缺少本地 TypeScript 解析器，无法确定 {entry} 的源码依赖范围。",
            )
        return DevInputs(
            await disk_io(lambda: _rescue_sources(root)),
            ("@minecraft/agent", "@minecraft/server-ui"),
            artifact.modules if artifact else ("@minecraft/server-ui",),
            ("缺少本地 TypeScript 解析器，已保留整个工作区的脚本和 JSON，未裁剪或验证独立构建。",),
        )
    node, ts = parser
    process = await asyncio.create_subprocess_exec(
        node, "--max-old-space-size=384", ROOT / "dev-inputs.cjs", ts, entry,
        json.dumps(sorted(_SOURCE_SUFFIXES | {".json"})),
        cwd=root, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={k: v for k, v in os.environ.items() if k in ("SystemRoot", "SYSTEMROOT")},
    )
    try:
        stdout, _ = await compiler_output(process, timeout)
    except TimeoutError as exc:
        raise CompileError(ExportErrorCode.COMPILE_TIMEOUT, "开发工程依赖解析超时。") from exc
    if process.returncode:
        raise CompileError(ExportErrorCode.COMPILE_FAILED, f"{entry} 开发工程依赖解析失败。")
    graph = json.loads(stdout)
    names = set(graph["files"])
    if artifact:
        _compare_edges(artifact.edges, graph["edges"])
        names.update(artifact.inputs)
    for source, specifier, target in graph["edges"]:
        if not target:
            raise CompileError(ExportErrorCode.COMPILE_FAILED, f"{source} 无法解析 {specifier}")
    return DevInputs(
        [root / name for name in sorted(names)], tuple(graph["modules"]),
        artifact.modules if artifact else tuple(graph["runtime"]),
    )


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
        "./" + entry_rel,
        "--bundle",
        "--format=esm",
        "--platform=neutral",
        "--target=es2022",
        "--packages=external",
        "--ignore-annotations",
        "--tsconfig-raw={}",
        "--log-override:unsupported-dynamic-import=error",
        "--log-override:unsupported-require-call=error",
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
) -> CompileArtifact:
    """编译当前工作区入口；失败时抛 :class:`CompileError`。"""

    esbuild = find_esbuild(esbuild_path)
    if esbuild is None:
        raise CompileError(
            ExportErrorCode.ESBUILD_MISSING,
            f"host 未找到 esbuild（{esbuild_path}），无法编译 TypeScript。",
        )
    adapter = standalone_scheduler() if _SCHEDULER.is_file() else ""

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
            modules, inputs, edges = await disk_io(
                lambda: _dependencies(root, outfile.with_suffix(".json"), {module.resolve()})
            )
            js = outfile.read_bytes()
            # esbuild 在模块边界写入相对路径；只替换本次适配器的临时目录注释。
            if adapter:
                relative = os.path.relpath(module, root) if module.drive == root.drive else module
                shim_path = Path(relative).as_posix().encode()
                js = js.replace(b"// " + shim_path + b"\n", b"// agent.ts\n", 1)
        except OSError as exc:
            raise CompileError(
                ExportErrorCode.IO_ERROR, f"读取编译产物失败: {exc}"
            ) from exc
    if not js:
        raise CompileError(
            ExportErrorCode.COMPILE_FAILED, "esbuild 没有产出任何内容。"
        )
    compile_hash = hashlib.sha256(js).hexdigest()[:16]
    return CompileArtifact(
        js=js, compile_hash=compile_hash, byte_count=len(js), modules=modules, inputs=inputs, edges=edges,
    )


__all__ = [
    "CompileError",
    "compile_workspace",
    "find_esbuild",
    "parse_diagnostics",
    "dev_inputs",
    "validate_execution_inputs",
    "workspace_entry",
]
