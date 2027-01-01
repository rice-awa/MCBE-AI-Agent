"""世界级共享工作区、请求级 Harness 文件能力和源码快照。"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import AbstractAsyncContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import ToolFailed
from pydantic_ai.tools import RunContext
from pydantic_ai.toolsets import AbstractToolset, ToolsetTool, WrapperToolset
from pydantic_ai_harness.file_system import DEFAULT_TOOL_NAMES, FileSystem

from config.settings import DEFAULT_DYNAMIC_JS_CODE_BYTES, Settings
from services.agent.dynamic_js.guards import GuardRules, load_guard_rules
from services.agent.export.compiler import (
    CompileError,
    parse_diagnostics,
    validate_execution_inputs,
    workspace_entry,
)
from services.agent.script_preflight import INPUT_LIMIT, check_workspace
from services.agent.tools.deps import AgentDeps
from services.agent.workspace_compiler import WorkspaceCompiler
from services.agent.workspace_files import (
    WorkspaceDraft,
    WorkspaceFileConflict,
    WorkspaceFiles,
)
from services.agent.workspace_inputs import discover_inputs
from services.agent.workspace_io import async_snapshot, compiler_output, disk_io
from services.agent.workspace_maps import SourceMap, WorkspaceCode

#: Harness 默认注册的八个文件工具。
FILE_TOOL_NAMES: frozenset[str] = frozenset(DEFAULT_TOOL_NAMES)

#: 保存到本轮草稿的文件工具。
WRITE_FILE_TOOL_NAMES: frozenset[str] = frozenset(
    {"write_file", "edit_file", "create_directory"}
)

#: 导出工具同样只对管理员可见；服务层还会再查一次 ``is_admin``。
EXPORT_TOOL_NAMES: frozenset[str] = frozenset({"export_workspace"})
RUN_WORKSPACE_TOOL_NAMES: frozenset[str] = frozenset({"run_workspace"})

#: 非管理员看不到的全部工作区工具。
WORKSPACE_TOOL_NAMES: frozenset[str] = (
    FILE_TOOL_NAMES
    | {"workspace_status"}
    | EXPORT_TOOL_NAMES
    | RUN_WORKSPACE_TOOL_NAMES
)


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
    preflight: dict[str, Any] = field(default_factory=dict)


_SNAPSHOT_IGNORED_DIRS = frozenset({".git", "build", "node_modules"})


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


def resolve_workspace_root(root_dir: Path | str) -> Path:
    """把配置里的根目录解析成绝对路径（相对路径基于当前工作目录）。"""

    root = Path(root_dir).expanduser()
    if not root.is_absolute():
        root = Path.cwd() / root
    return root.resolve()


def _is_admin(ctx: RunContext[Any]) -> bool:
    deps = getattr(ctx, "deps", None)
    return bool(getattr(deps, "is_admin", False))


@dataclass
class WorkspaceToolsetGuard(WrapperToolset[AgentDeps]):
    """仅允许管理员使用本轮的文件后端。"""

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
        if name not in FILE_TOOL_NAMES:
            return await super().call_tool(name, tool_args, ctx, tool)
        if ctx.deps.workspace_draft is None:
            raise ToolFailed("本轮没有可用的工作区。")
        try:
            with ctx.deps.workspace_draft.file_tool(name):
                result = await super().call_tool(name, tool_args, ctx, tool)
        except WorkspaceFileConflict as exc:
            return exc.result()
        if name in WRITE_FILE_TOOL_NAMES:
            return {"ok": True, "status": "draft_saved", "result": result}
        return result


@dataclass
class WorkspaceAccessCapability(AbstractCapability[AgentDeps]):
    """把工作区门禁挂到本次运行已组装的工具集上。"""

    def get_wrapper_toolset(
        self, toolset: AbstractToolset[AgentDeps]
    ) -> AbstractToolset[AgentDeps]:
        return WorkspaceToolsetGuard(wrapped=toolset)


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
    """每个世界独立的工作区：根目录、文件能力与发布协调。"""

    root: Path
    filesystem: WorkspaceFileSystem
    files: WorkspaceFiles
    rules: GuardRules
    world_id: UUID | None = None
    compiler: WorkspaceCompiler = field(default_factory=WorkspaceCompiler)
    entry: str = "src/main.ts"
    esbuild_path: str = "esbuild"
    compile_timeout_seconds: float = 60.0
    typecheck_timeout_seconds: float = 15.0
    max_execution_bytes: int = DEFAULT_DYNAMIC_JS_CODE_BYTES

    def new_draft(self) -> WorkspaceDraft:
        return WorkspaceDraft(self.files)

    @contextmanager
    def snapshot(
        self, draft: WorkspaceDraft | None = None, *, publish: bool = False,
    ) -> Iterator[Path]:
        """只在发布和复制期间保留根路径，编译、打包使用独立副本。"""
        if draft and draft.files is not self.files:
            raise ValueError("草稿不属于当前工作区")
        with tempfile.TemporaryDirectory(prefix="mcbe-workspace-snapshot-") as tmp:
            snapshot = Path(tmp) / "workspace"
            with self.files.reserve(Path(".")):
                if self.root.is_symlink():
                    raise WorkspaceSnapshotConflict("世界工作区不能是符号链接")
                if draft and publish:
                    draft.publish_reserved()
                elif draft and draft.pending:
                    draft.validate_reserved()
                before = _workspace_digest(self.root)
                shutil.copytree(self.root, snapshot, ignore=_snapshot_ignore)
                if before != _workspace_digest(self.root):
                    raise WorkspaceSnapshotConflict("工作区在建立快照期间发生变化。")
                if draft and draft.pending:
                    shutil.copytree(draft.directory, snapshot, dirs_exist_ok=True, ignore=_snapshot_ignore)
            yield snapshot

    def async_snapshot(
        self, draft: WorkspaceDraft | None = None, *, publish: bool = False,
    ) -> AbstractAsyncContextManager[Path]:
        return async_snapshot(self.snapshot(draft, publish=publish))

    async def compile_execution_target(
        self, entry: str | None = None, *, draft: WorkspaceDraft | None = None,
        publish: bool = False,
    ) -> WorkspaceCompileResult:
        """从稳定快照编译选定入口，生成可交给 eval 的 IIFE。"""

        raw = self.entry if entry is None else entry
        selected = workspace_entry(raw)
        entry_path = selected.as_posix() if selected else raw
        report: dict[str, Any] = {
            "entry": entry_path, "source_published": False, "compile_ms": None,
        }

        def failed(
            reason: str, message: str, location: dict[str, Any] | None = None,
        ) -> WorkspaceCompileResult:
            diagnostic: dict[str, object] = {
                "file": entry_path, "line": None, "column": None, "message": message,
            }
            if location:
                diagnostic.update(location)
            return WorkspaceCompileResult(None, (diagnostic,), reason, report)

        if selected is None:
            return failed("INVALID_ENTRY", "入口必须是工作区内的脚本相对路径。")
        esbuild = self.compiler.path
        if esbuild is None:
            return failed("ESBUILD_MISSING", self.compiler.error or "未找到 esbuild。")

        publishing = publish and draft is not None and draft.pending
        try:
            async with self.async_snapshot(draft, publish=publish) as snapshot_root:
                report["source_published"] = publishing
                if not (snapshot_root / selected).is_file():
                    return failed("ENTRY_MISSING", "选定入口不存在。")
                report.update(await check_workspace(snapshot_root, entry_path))
                api_exports = report.pop("imports", {})
                sources = set(report.pop("sources", ()))
                edges = report.pop("edges", ())
                if report["typecheck_status"] not in ("passed", "unavailable"):
                    return WorkspaceCompileResult(
                        None, tuple(report["diagnostics"]), report["reason"], report,
                    )
                # 只给 esbuild 可达脚本，避免本地 tsconfig、package.json 或重名 JS 改写依赖图。
                build = snapshot_root.parent / "bundle"
                loop = asyncio.get_running_loop()
                started = loop.time()
                if report["typecheck_status"] == "unavailable":
                    try:
                        sources, api_exports, edges = await discover_inputs(
                            snapshot_root, build, entry_path, esbuild, self.compile_timeout_seconds, INPUT_LIMIT,
                        )
                    except CompileError as exc:
                        if not exc.diagnostics:
                            return failed(exc.code.value, exc.message)
                        return WorkspaceCompileResult(
                            None, tuple(d.as_dict() for d in exc.diagnostics), exc.code.value, report,
                        )
                    except TimeoutError:
                        return failed("COMPILE_TIMEOUT", "工作区编译超时。")
                else:
                    def copy_sources() -> None:
                        for relative in sources:
                            target = build / relative
                            target.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copyfile(snapshot_root / relative, target)

                    await disk_io(copy_sources)
                snapshot_root = build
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
                try:
                    process = await asyncio.create_subprocess_exec(
                        esbuild,
                        "./" + entry_path,
                        "--bundle",
                        "--format=iife",
                        "--platform=neutral",
                        "--target=es2022",
                        "--outfile=workspace.js",
                        "--metafile=workspace.meta.json",
                        "--sourcemap=external",
                        "--sources-content=false",
                        "--ignore-annotations",
                        "--tsconfig-raw={}",
                        "--log-level=warning",
                        "--log-limit=20",
                        "--color=false",
                        *alias_args,
                        cwd=str(snapshot_root),
                        stdin=asyncio.subprocess.DEVNULL,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                    stdout, stderr = await compiler_output(
                        process, self.compile_timeout_seconds - (loop.time() - started),
                    )
                except TimeoutError:
                    return failed("COMPILE_TIMEOUT", "工作区编译超时。")
                finally:
                    report["compile_ms"] = round((loop.time() - started) * 1000, 2)
                if process.returncode:
                    diagnostic = (stdout + b"\n" + stderr).decode(
                        "utf-8", errors="replace"
                    )[:8192]
                    parsed = parse_diagnostics(diagnostic, snapshot_root, entry_path)
                    if not parsed:
                        return failed("COMPILE_FAILED", diagnostic.strip() or "TypeScript 编译失败。")
                    return WorkspaceCompileResult(
                        None, tuple(item.as_dict() for item in parsed), "COMPILE_FAILED", report,
                    )
                try:
                    await disk_io(lambda: validate_execution_inputs(
                        snapshot_root, set(aliases.values()), edges,
                    ))
                except CompileError as exc:
                    return failed("COMPILE_FAILED", exc.message)
                code = (snapshot_root / "workspace.js").read_text(encoding="utf-8")
                size = len(code.encode("utf-8"))
                if size > self.max_execution_bytes:
                    return failed(
                        "SIZE_EXCEEDED",
                        f"编译产物 {size} B，超过 {self.max_execution_bytes} B 执行上限。",
                    )
                source_map = SourceMap.read(snapshot_root / "workspace.js.map", sources)
                artifact = WorkspaceCode(code, source_map, report)
                violation = artifact._admit(self.rules)
                if violation:
                    location = (
                        source_map.resolve(violation.line, violation.column)
                        if violation.line is not None else None
                    )
                    return failed(violation.reason, violation.detail, location)
                return WorkspaceCompileResult(artifact, preflight=report)
        except WorkspaceFileConflict as exc:
            report.update(exc.result())
            return WorkspaceCompileResult(None, reason=exc.reason, preflight=report)
        except (WorkspaceSnapshotConflict, OSError, UnicodeError) as exc:
            # 草稿提交之后复制快照仍可能失败；此时源码已生效。
            if publishing and draft is not None and not draft.pending:
                report["source_published"] = True
            if isinstance(exc, WorkspaceSnapshotConflict):
                return failed("SOURCE_CHANGED", str(exc))
            return failed("COMPILE_IO_ERROR", f"工作区编译输入/输出失败：{type(exc).__name__}")

    def capabilities(self) -> Sequence[AbstractCapability[AgentDeps]]:
        return (self.filesystem, WorkspaceAccessCapability())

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
        files=WorkspaceFiles(root),
        filesystem=filesystem,
        rules=rules or load_guard_rules(settings.agent.dynamic_js.guards_file),
        entry=config.export.entry,
        esbuild_path=config.export.esbuild_path,
        compile_timeout_seconds=config.export.compile_timeout_seconds,
        max_execution_bytes=settings.agent.dynamic_js.max_code_bytes,
    )


__all__ = [
    "EXPORT_TOOL_NAMES",
    "FILE_TOOL_NAMES",
    "WorkspaceDraft",
    "WorkspaceFileConflict",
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
