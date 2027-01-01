"""没有类型服务时，用本地 esbuild 发现入口依赖，不执行脚本或加载工作区配置。"""

from __future__ import annotations

import asyncio
import json
import posixpath
import re
import shutil
from functools import partial
from pathlib import Path

from services.agent.export.compiler import CompileError, Edge, parse_diagnostics, workspace_entry
from services.agent.export.models import ExportErrorCode
from services.agent.workspace_io import compiler_output, disk_io

_MODULES = {"@minecraft/agent", "@minecraft/server", "@minecraft/server-ui"}
# 只读 esbuild 擦除类型、展开具名转出后的标准 ESM 导入；模块路径以 metafile 为准。
_NAMED_IMPORT = re.compile(r'^import \{ ([^}]+) \} from "(@minecraft/[\w-]+)";', re.M)
_EXTENSIONS = (".tsx", ".ts", ".jsx", ".js")


def _resolve(root: Path, source: str, specifier: str) -> str:
    """仅在快照内按 esbuild 顺序选文件；最终构建再用 metafile 核对每条边。"""
    if not specifier.startswith(("./", "../")):
        raise CompileError(ExportErrorCode.THIRD_PARTY_IMPORT, f"{source} 不支持导入 {specifier}。")
    base = posixpath.normpath(posixpath.join(posixpath.dirname(source), specifier))
    candidates = [base, *(base + ext for ext in _EXTENSIONS)]
    candidates.extend(base + "/index" + ext for ext in _EXTENSIONS)
    if base.endswith((".js", ".jsx")):
        candidates.extend(posixpath.splitext(base)[0] + ext for ext in (".ts", ".tsx"))
    elif base.endswith(".mjs"):
        candidates.append(base[:-4] + ".mts")
    for name in candidates:
        path = workspace_entry(name)
        if path and (root / path).is_file():
            return path.as_posix()
    raise CompileError(ExportErrorCode.COMPILE_FAILED, f"{source} 无法解析 {specifier}。")


async def discover_inputs(
    root: Path, build: Path, entry: str, esbuild: str, timeout: float, limit: int,
) -> tuple[set[str], dict[str, set[str]], list[Edge]]:
    """先将所有引用标为外部，只解析单文件。校验引用后才把可达脚本放进构建目录。"""
    sources: set[str] = set()
    modules: dict[str, set[str]] = {}
    edges: list[Edge] = []
    pending = [entry]
    metadata = build.parent / "imports.json"
    deadline = asyncio.get_running_loop().time() + timeout
    while pending:
        source = pending.pop()
        if source in sources:
            continue
        sources.add(source)
        limit -= (root / source).stat().st_size
        if limit < 0:
            raise CompileError(ExportErrorCode.SIZE_EXCEEDED, "入口依赖超过 8 MiB。")
        target = build / source
        target.parent.mkdir(parents=True, exist_ok=True)
        await disk_io(partial(shutil.copyfile, root / source, target))
        process = await asyncio.create_subprocess_exec(
            esbuild, "./" + source, "--bundle", "--external:*", "--format=esm", "--platform=neutral",
            "--tsconfig-raw={}", "--tree-shaking=false", "--log-level=error", "--log-limit=20", "--color=false",
            "--log-override:unsupported-dynamic-import=error", "--log-override:unsupported-require-call=error",
            "--outfile=../scan.js", f"--metafile={metadata}", cwd=build,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await compiler_output(process, deadline - asyncio.get_running_loop().time())
        if process.returncode:
            message = stderr[:8192].decode("utf-8", errors="replace")
            diagnostics = parse_diagnostics(message, build, source)
            raise CompileError(ExportErrorCode.COMPILE_FAILED, message, diagnostics)
        imports = json.loads(metadata.read_bytes())["inputs"][source]["imports"]
        for item in imports:
            name = item["path"]
            if item["kind"] != "import-statement" or "*" in name:
                raise CompileError(ExportErrorCode.COMPILE_FAILED, f"{source} 只支持静态导入。")
            if name in _MODULES:
                modules.setdefault(name, set())
                continue
            relative = _resolve(root, source, name)
            edges.append((source, name, relative))
            pending.append(relative)
        for names, module in _NAMED_IMPORT.findall((build.parent / "scan.js").read_text("utf-8")):
            if module in modules:
                for binding in names.split(","):
                    symbol = binding.strip().partition(" as ")[0]
                    if re.fullmatch(r"[A-Za-z_$][\w$]*", symbol):
                        modules[module].add(symbol)
    return sources, modules, edges
