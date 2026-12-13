"""世界级工作区：Harness ``FileSystem`` 接入、管理员过滤与写锁门禁。

文件能力完全来自 ``pydantic_ai_harness.file_system.FileSystem``，本模块只负责：

* 解析并创建世界级单根目录；
* 将当前世界的根目录挂成本轮 workspace backend；
* 非管理员看不到文件工具与锁工具；
* 写类文件工具在未持有 ``WorkspaceLock`` 时返回 ``ToolFailed``。

多玩家隔离是提示词层的目录约定，不是 harness 沙箱。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import re
import shutil
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import ToolFailed
from pydantic_ai.tools import RunContext
from pydantic_ai.toolsets import AbstractToolset, ToolsetTool, WrapperToolset
from pydantic_ai.workspaces import LocalWorkspaceBackend
from pydantic_ai_harness.file_system import DEFAULT_TOOL_NAMES, FileSystem

from config.settings import Settings
from services.agent.dynamic_js.guards import GuardRules, check_code, load_guard_rules
from services.agent.export.compiler import (
    parse_diagnostics,
    scan_workspace_imports,
)
from services.agent.tools.deps import AgentDeps
from services.agent.workspace_compiler import WorkspaceCompiler
from services.agent.workspace_lock import WORKSPACE_LOCK_TOOL_NAMES, WorkspaceLock

#: Harness 默认注册的八个文件工具。
FILE_TOOL_NAMES: frozenset[str] = frozenset(DEFAULT_TOOL_NAMES)

#: 需要持有写锁才能调用的文件工具。
WRITE_FILE_TOOL_NAMES: frozenset[str] = frozenset(
    {"write_file", "edit_file", "create_directory"}
)

#: 导出工具同样只对管理员可见；服务层还会再查一次 ``is_admin``。
EXPORT_TOOL_NAMES: frozenset[str] = frozenset({"export_workspace"})
RUN_WORKSPACE_TOOL_NAMES: frozenset[str] = frozenset({"run_workspace"})

#: 非管理员看不到的全部工作区工具（文件工具 + 三个锁工具 + 导出工具）。
WORKSPACE_TOOL_NAMES: frozenset[str] = (
    FILE_TOOL_NAMES
    | WORKSPACE_LOCK_TOOL_NAMES
    | EXPORT_TOOL_NAMES
    | RUN_WORKSPACE_TOOL_NAMES
)

LOCK_REQUIRED_MESSAGE = "先调用 workspace_lock 获取工作区写锁，再修改工作区文件。"


class WorkspaceConfigurationError(RuntimeError):
    """工作区目录无法创建或不可用；``serve`` 在监听前退出。"""


class WorkspaceSnapshotConflict(RuntimeError):
    """源码复制期间工作区被修改，当前快照不能保证来自单一版本。"""


@dataclass(frozen=True, slots=True)
class WorkspaceCompileResult:
    """固定入口编译出的当前世界执行目标。"""

    code: str | None
    diagnostics: tuple[dict[str, object], ...] = ()
    reason: str | None = None


_SNAPSHOT_IGNORED_DIRS = frozenset({".git", "build", "node_modules"})
_SAPI_IMPORT = re.compile(
    r"import\s*\{([^}]+)\}\s*from\s*['\"](@minecraft/[^'\"]+)['\"]",
    re.MULTILINE,
)
_SAPI_MODULES = {"@minecraft/server", "@minecraft/server-ui", "@minecraft/agent"}


def _workspace_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for directory, names, filenames in os.walk(root, followlinks=False):
        names[:] = sorted(
            name
            for name in names
            if name not in _SNAPSHOT_IGNORED_DIRS
            and not (Path(directory) / name).is_symlink()
        )
        for filename in sorted(filenames):
            path = Path(directory) / filename
            if path.is_symlink():
                continue
            relative = path.relative_to(root).as_posix()
            digest.update(relative.encode("utf-8"))
            digest.update(b"\0")
            try:
                digest.update(path.read_bytes())
            except OSError as exc:
                raise WorkspaceSnapshotConflict(
                    f"读取工作区文件失败: {relative}"
                ) from exc
            digest.update(b"\0")
    return digest.hexdigest()


def _snapshot_ignore(directory: str, names: list[str]) -> set[str]:
    current = Path(directory)
    return {
        name
        for name in names
        if name in _SNAPSHOT_IGNORED_DIRS or (current / name).is_symlink()
    }


@contextmanager
def _snapshot_workspace(root: Path) -> Iterator[Path]:
    """复制工作区并确认复制期间源码未改变，退出时清理临时快照。"""

    before = _workspace_digest(root)
    with tempfile.TemporaryDirectory(prefix="mcbe-workspace-snapshot-") as tmp:
        snapshot_root = Path(tmp) / "workspace"
        shutil.copytree(
            root,
            snapshot_root,
            ignore=_snapshot_ignore,
        )
        after = _workspace_digest(root)
        if before != after:
            raise WorkspaceSnapshotConflict(
                "工作区在建立快照期间发生变化，请重新读取后再运行。"
            )
        yield snapshot_root


def resolve_workspace_root(root_dir: Path | str) -> Path:
    """把配置里的根目录解析成绝对路径（相对路径基于当前工作目录）。"""

    root = Path(root_dir).expanduser()
    if not root.is_absolute():
        root = Path.cwd() / root
    return root.resolve()


def _is_admin(ctx: RunContext[Any]) -> bool:
    deps = getattr(ctx, "deps", None)
    return bool(getattr(deps, "is_admin", False))


def _player_name(ctx: RunContext[Any]) -> str:
    deps = getattr(ctx, "deps", None)
    return str(getattr(deps, "player_name", "") or "")


@dataclass
class WorkspaceToolsetGuard(WrapperToolset[AgentDeps]):
    """对已组装工具集做工作区门禁。

    ``get_tools`` 对非管理员隐藏全部工作区工具；``call_tool`` 对写类文件工具检查
    写锁。其余工具原样透传。
    """

    lock: WorkspaceLock

    async def get_tools(
        self, ctx: RunContext[AgentDeps]
    ) -> dict[str, ToolsetTool[AgentDeps]]:
        tools = await self.wrapped.get_tools(ctx)
        if _is_admin(ctx):
            return tools
        return {
            name: tool
            for name, tool in tools.items()
            if name not in WORKSPACE_TOOL_NAMES
        }

    async def call_tool(
        self,
        name: str,
        tool_args: dict[str, Any],
        ctx: RunContext[AgentDeps],
        tool: ToolsetTool[AgentDeps],
    ) -> Any:
        if name in WORKSPACE_TOOL_NAMES and not _is_admin(ctx):
            raise ToolFailed("工作区工具仅管理员可用。")
        if name in WRITE_FILE_TOOL_NAMES:
            lock = getattr(ctx.deps, "workspace_lock", None) or self.lock
            if not await lock.held_by(
                _player_name(ctx), ctx.deps.workspace_lease_token
            ):
                raise ToolFailed(LOCK_REQUIRED_MESSAGE)
        return await super().call_tool(name, tool_args, ctx, tool)


@dataclass
class WorkspaceAccessCapability(AbstractCapability[AgentDeps]):
    """把工作区门禁挂到本次运行已组装的工具集上。"""

    lock: WorkspaceLock

    def get_wrapper_toolset(
        self, toolset: AbstractToolset[AgentDeps]
    ) -> AbstractToolset[AgentDeps]:
        return WorkspaceToolsetGuard(wrapped=toolset, lock=self.lock)


@dataclass
class WorkspaceFileSystem(FileSystem[AgentDeps]):
    """只在管理员运行时附带工作目录说明。

    ``FileSystem.for_run`` 会追加 ``AnnounceWorkingDirectory``，把服务器绝对路径写进
    指令；非管理员看不到文件工具，也不应该看到这个路径。
    """

    async def for_run(
        self, ctx: RunContext[AgentDeps]
    ) -> AbstractCapability[AgentDeps]:
        if not _is_admin(ctx):
            return self
        return await super().for_run(ctx)


@dataclass(frozen=True, slots=True)
class WorkspaceRuntime:
    """每个世界独立的工作区：根目录、backend、文件能力与写锁。"""

    root: Path
    backend: LocalWorkspaceBackend
    filesystem: WorkspaceFileSystem
    lock: WorkspaceLock
    rules: GuardRules
    world_id: UUID | None = None
    compiler: WorkspaceCompiler = field(default_factory=WorkspaceCompiler)
    entry: str = "src/main.ts"
    esbuild_path: str = "esbuild"
    compile_timeout_seconds: float = 60.0
    max_execution_bytes: int = 16384

    def snapshot(self) -> Any:
        """创建稳定、独立且自动清理的工作区源码快照。

        使用 ``with workspace.snapshot() as snapshot_root``。普通读取不需要写锁。
        """

        return _snapshot_workspace(self.root)

    async def compile_execution_target(self) -> WorkspaceCompileResult:
        """从稳定快照编译工作区配置入口，生成可交给 eval 的 IIFE。"""

        entry = Path(self.entry)
        if entry.is_absolute() or ".." in entry.parts:
            return WorkspaceCompileResult(None, reason="INVALID_ENTRY")
        esbuild = self.compiler.path
        if esbuild is None:
            return WorkspaceCompileResult(
                None, reason="ESBUILD_MISSING",
                diagnostics=({"file": self.entry, "message": self.compiler.error},),
            )

        try:
            with self.snapshot() as snapshot_root:
                entry_path = snapshot_root / entry
                if not entry_path.is_file():
                    return WorkspaceCompileResult(
                        None,
                        diagnostics=(
                            {
                                "file": entry.as_posix(),
                                "line": None,
                                "column": None,
                                "message": "工作区配置入口不存在。",
                            },
                        ),
                        reason="ENTRY_MISSING",
                    )
                import_scan = scan_workspace_imports(snapshot_root)
                if import_scan.third_party:
                    return WorkspaceCompileResult(
                        None,
                        reason="THIRD_PARTY_IMPORT",
                        diagnostics=(
                            {
                                "file": entry.as_posix(),
                                "line": None,
                                "column": None,
                                "message": "不支持第三方依赖: "
                                + ", ".join(import_scan.third_party),
                            },
                        ),
                    )
                api_exports: dict[str, set[str]] = {}
                for source_path in snapshot_root.rglob("*"):
                    if not source_path.is_file() or source_path.suffix not in {
                        ".ts",
                        ".tsx",
                        ".mts",
                    }:
                        continue
                    relative = source_path.relative_to(snapshot_root)
                    if any(part in _SNAPSHOT_IGNORED_DIRS for part in relative.parts):
                        continue
                    source = source_path.read_text(encoding="utf-8")
                    for match in _SAPI_IMPORT.finditer(source):
                        module = match.group(2)
                        if module not in _SAPI_MODULES:
                            return WorkspaceCompileResult(
                                None,
                                reason="UNSUPPORTED_SAPI_MODULE",
                                diagnostics=(
                                    {
                                        "file": relative.as_posix(),
                                        "line": source[: match.start()].count("\n") + 1,
                                        "column": None,
                                        "message": f"未支持的 Minecraft 模块：{module}",
                                    },
                                ),
                            )
                        names = []
                        for item in match.group(1).split(","):
                            if not item.strip() or item.strip().startswith("type "):
                                continue
                            imported_name = re.split(r"\s+as\s+", item.strip(), maxsplit=1)[0]
                            if not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", imported_name):
                                return WorkspaceCompileResult(
                                    None,
                                    reason="UNSUPPORTED_SAPI_IMPORT",
                                    diagnostics=(
                                        {
                                            "file": relative.as_posix(),
                                            "line": source[: match.start()].count("\n") + 1,
                                            "column": None,
                                            "message": "当前运行目标只支持命名 SAPI 导入。",
                                        },
                                    ),
                                )
                            names.append(imported_name)
                        if not names:
                            continue
                        api_exports.setdefault(module, set()).update(names)
                aliases: dict[str, Path] = {}
                for module, exports in api_exports.items():
                    shim = (
                        snapshot_root
                        / ".mcbe-sapi"
                        / f"{module.rsplit('/', 1)[-1]}.js"
                    )
                    shim.parent.mkdir(parents=True, exist_ok=True)
                    bindings = (
                        "export const ctx = __ctx;"
                        if module == "@minecraft/agent"
                        else "\n".join(
                            f"export const {name} = __mc.{name};"
                            for name in sorted(exports)
                        )
                    )
                    shim.write_text(bindings + "\n", encoding="utf-8")
                    aliases[module] = shim
                alias_args = [
                    f"--alias:{module}=./{shim.relative_to(snapshot_root).as_posix()}"
                    for module, shim in sorted(aliases.items())
                ]
                process = await asyncio.create_subprocess_exec(
                    esbuild,
                    "./" + entry.as_posix(),
                    "--bundle",
                    "--format=iife",
                    "--platform=neutral",
                    "--target=es2022",
                    "--outfile=workspace.js",
                    "--log-level=warning",
                    "--log-limit=20",
                    "--color=false",
                    *alias_args,
                    cwd=str(snapshot_root),
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                try:
                    stdout, stderr = await asyncio.wait_for(
                        process.communicate(), self.compile_timeout_seconds
                    )
                except (TimeoutError, asyncio.CancelledError) as exc:
                    with contextlib.suppress(ProcessLookupError):
                        process.kill()
                    with contextlib.suppress(Exception):
                        await process.wait()
                    if isinstance(exc, asyncio.CancelledError):
                        raise
                    return WorkspaceCompileResult(None, reason="COMPILE_TIMEOUT")
                if process.returncode:
                    diagnostic = (stdout + b"\n" + stderr).decode(
                        "utf-8", errors="replace"
                    )[:8192]
                    parsed = parse_diagnostics(diagnostic, snapshot_root, entry.as_posix())
                    return WorkspaceCompileResult(
                        None,
                        diagnostics=tuple(item.as_dict() for item in parsed)
                        or (
                            {
                                "file": entry.as_posix(),
                                "line": None,
                                "column": None,
                                "message": diagnostic.strip()
                                or "TypeScript 编译失败。",
                            },
                        ),
                        reason="COMPILE_FAILED",
                    )
                code = (snapshot_root / "workspace.js").read_text(encoding="utf-8")
                if len(code.encode("utf-8")) > self.max_execution_bytes:
                    return WorkspaceCompileResult(
                        None,
                        reason="SIZE_EXCEEDED",
                        diagnostics=(
                            {
                                "file": entry.as_posix(),
                                "line": None,
                                "column": None,
                                "message": (
                                    f"编译产物 {len(code.encode('utf-8'))} B，超过"
                                    f" {self.max_execution_bytes} B 执行上限。"
                                ),
                            },
                        ),
                    )
                violation = check_code(code, self.rules)
                if violation:
                    culprit = self.entry
                    for path in snapshot_root.rglob("*.ts"):
                        if check_code(path.read_text(encoding="utf-8"), self.rules) == violation:
                            culprit = path.relative_to(snapshot_root).as_posix()
                            break
                    return WorkspaceCompileResult(
                        None, reason=violation.reason,
                        diagnostics=({"file": culprit, "message": violation.detail},),
                    )
                return WorkspaceCompileResult(code)
        except WorkspaceSnapshotConflict as exc:
            return WorkspaceCompileResult(
                None,
                reason="SOURCE_CHANGED",
                diagnostics=(
                    {
                        "file": entry.as_posix(),
                        "line": None,
                        "column": None,
                        "message": str(exc),
                    },
                ),
            )
        except (OSError, UnicodeError) as exc:
            return WorkspaceCompileResult(
                None,
                reason="COMPILE_IO_ERROR",
                diagnostics=(
                    {
                        "file": entry.as_posix(),
                        "line": None,
                        "column": None,
                        "message": f"工作区编译输入/输出失败：{type(exc).__name__}",
                    },
                ),
            )

    def capabilities(self) -> Sequence[AbstractCapability[AgentDeps]]:
        return (self.filesystem, WorkspaceAccessCapability(lock=self.lock))

    def ensure_root(self, *, prepare_compiler: bool = True) -> None:
        """创建根目录；失败时抛出 ``WorkspaceConfigurationError`` 让 ``serve`` 退出。"""

        try:
            self.root.mkdir(parents=True, exist_ok=True)
            parent = (self.root / self.entry).parent
            if not parent.resolve().is_relative_to(self.root) or ".." in Path(self.entry).parts:
                raise WorkspaceConfigurationError("工作区入口目录越界")
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise WorkspaceConfigurationError(
                f"无法创建工作区目录 {self.root}: {exc}"
            ) from exc
        if not self.root.is_dir():
            raise WorkspaceConfigurationError(f"工作区路径不是目录: {self.root}")
        if prepare_compiler:
            self.compiler.prepare(self.esbuild_path, self.root)


def build_workspace(
    settings: Settings, *, world_id: UUID | None = None,
    compiler: WorkspaceCompiler | None = None, rules: GuardRules | None = None,
) -> WorkspaceRuntime | None:
    """按配置构造工作区；关闭时不建目录、不构造任何能力。"""

    config = settings.agent.workspace
    if not config.enabled:
        return None

    root = resolve_workspace_root(config.root_dir)
    if world_id is not None:
        root = root / str(world_id)
        if root.is_symlink():
            raise WorkspaceConfigurationError("世界工作区不能是符号链接")
    filesystem = WorkspaceFileSystem(
        root_dir=root,
        read_only=False,
        tools=DEFAULT_TOOL_NAMES,
        max_read_lines=config.max_read_lines,
        max_read_chars=config.max_read_chars,
        max_list_results=config.max_list_results,
        max_search_results=config.max_search_results,
    )
    return WorkspaceRuntime(
        root=root,
        world_id=world_id,
        compiler=compiler or WorkspaceCompiler(),
        backend=LocalWorkspaceBackend(root),
        filesystem=filesystem,
        lock=WorkspaceLock(config.lock_lease_seconds),
        rules=rules or load_guard_rules(settings.agent.dynamic_js.guards_file),
        entry=config.export.entry,
        esbuild_path=config.export.esbuild_path,
        compile_timeout_seconds=config.export.compile_timeout_seconds,
        max_execution_bytes=settings.agent.dynamic_js.max_code_bytes,
    )


__all__ = [
    "EXPORT_TOOL_NAMES",
    "FILE_TOOL_NAMES",
    "LOCK_REQUIRED_MESSAGE",
    "RUN_WORKSPACE_TOOL_NAMES",
    "WORKSPACE_TOOL_NAMES",
    "WRITE_FILE_TOOL_NAMES",
    "WorkspaceAccessCapability",
    "WorkspaceConfigurationError",
    "WorkspaceFileSystem",
    "WorkspaceRuntime",
    "WorkspaceCompileResult",
    "WorkspaceSnapshotConflict",
    "WorkspaceToolsetGuard",
    "build_workspace",
    "resolve_workspace_root",
]
