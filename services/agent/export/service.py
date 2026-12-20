"""导出编排：门禁、写锁、临时目录构建、校验、原子改名、保留份数清理与审计。

失败语义固定：除 ``DEST_EXISTS`` 外任何失败都删除临时目录；最终导出目录只有在
payload 与 ``export_meta.json`` 都写完后才通过一次 ``rename`` 出现，所以调用方不会
看到半成品。
"""

from __future__ import annotations

import asyncio
import errno
import re
import secrets
import shutil
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

from config.logging import get_logger
from services.agent.export.audit import append_export_audit
from services.agent.export.compiler import (
    CompileError,
    artifact_dir,
    compile_workspace,
    find_esbuild,
    source_files,
)
from services.agent.export.dev_project import build_dev_project
from services.agent.export.models import (
    CompileArtifact,
    CompileDiagnostic,
    ExportCompileMeta,
    ExportErrorCode,
    ExportMeta,
    ExportMode,
    ExportOutcome,
    ExportSourceMeta,
    ExportStatus,
)
from services.agent.export.runtime_pack import build_runtime_payload
from services.agent.export.templates import (
    DEFAULT_DEV_DESCRIPTION,
    DEFAULT_RUNTIME_DESCRIPTION,
    AddonTemplates,
    ExportTemplateError,
    load_templates,
    workspace_module_versions,
)
from services.agent.workspace_io import async_snapshot, disk_io

if TYPE_CHECKING:
    from config.settings import ExportConfig, Settings
    from services.agent.workspace import WorkspaceRuntime
    from services.agent.workspace_lock import WorkspaceLock

logger = get_logger(__name__)

EXPORT_ID_PATTERN = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")
_MAX_ID_ATTEMPTS = 3
_SUPPORTED_MODES = frozenset({"runtime", "dev"})
MAX_DISPLAY_NAME_CHARS = 48
MAX_DESCRIPTION_CHARS = 200
_WHITESPACE_PATTERN = re.compile(r"[\s\x00-\x1f\x7f]+")


def _normalize_text(value: object) -> str:
    """把换行 / 制表 / 控制字符折叠为空格并压缩连续空白。"""

    if not isinstance(value, str):
        return ""
    return _WHITESPACE_PATTERN.sub(" ", value).strip()


class ExportConfigurationError(RuntimeError):
    """产物目录无法创建或模板不可用；``serve`` 在监听前退出。"""


class _ExportFailure(Exception):
    """内部失败信号：携带稳定错误码、诊断与已产生的 warning。"""

    def __init__(
        self,
        code: ExportErrorCode,
        message: str,
        *,
        warnings: tuple[str, ...] = (),
        diagnostics: tuple[CompileDiagnostic, ...] = (),
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.warnings = warnings
        self.diagnostics = diagnostics


def _resolve_path(value: Path | str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    return path.resolve()


def _directory_stats(root: Path) -> tuple[int, int]:
    file_count = 0
    byte_count = 0
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        file_count += 1
        byte_count += path.stat().st_size
    return file_count, byte_count


def export_templates(config: ExportConfig) -> AddonTemplates:
    try:
        return load_templates(config.template_dir)
    except ExportTemplateError as exc:
        raise ExportConfigurationError(str(exc)) from exc


class WorkspaceExporter:
    """绑定单个工作区的导出服务；配置关闭时不会存在实例。"""

    def __init__(
        self,
        config: ExportConfig,
        *,
        root: Path,
        lock: WorkspaceLock,
        audit_file: Path | str,
        world_id: UUID | None = None,
        templates: AddonTemplates | None = None,
        snapshot: Callable[[], AbstractContextManager[Path]] | None = None,
        compiler_version: Callable[[], str | None] | None = None,
        compiler_path: Callable[[], str | None] | None = None,
    ) -> None:
        self._config = config
        self._root = _resolve_path(root)
        self._lock = lock
        self._snapshot_factory = snapshot
        self._compiler_version = compiler_version
        self._compiler_path = compiler_path
        self._audit_file = Path(audit_file)
        self._templates = templates or export_templates(config)
        self._output_root = _resolve_path(config.output_dir) / config.server_id
        self._world_id = world_id
        if world_id is not None:
            self._output_root /= str(world_id)
            if self._output_root.is_symlink():
                raise ExportConfigurationError("世界导出目录不能是符号链接")

    @property
    def enabled(self) -> bool:
        return self._config.enabled

    @property
    def root(self) -> Path:
        return self._root

    @property
    def output_root(self) -> Path:
        return self._output_root

    def ensure_output_root(self) -> None:
        """显式预建产物目录，配置错误由调用方处理。"""
        try:
            self._prepare_output_root()
        except OSError as exc:
            raise ExportConfigurationError(
                f"无法创建导出目录 {self._output_root}: {exc}"
            ) from exc

    def _prepare_output_root(self) -> None:
        # 绑定世界后路径仍可能变化，写入前再次检查。
        if self._world_id is not None and self._output_root.is_symlink():
            raise OSError("世界导出目录不能是符号链接")
        self._output_root.mkdir(parents=True, exist_ok=True)

    async def export(
        self,
        *,
        connection_id: UUID,
        player_name: str,
        is_admin: bool,
        mode: str = ExportMode.RUNTIME.value,
        name: str = "",
        description: str = "",
        lease_token: str | None = None,
        request_id: str | None = None,
    ) -> ExportOutcome:
        """执行一次导出；门禁与参数错误不触碰文件系统。"""

        normalized = mode.strip().lower() if isinstance(mode, str) else ""
        if not self._config.enabled:
            return ExportOutcome(
                status=ExportStatus.DISABLED,
                reason=ExportErrorCode.DISABLED,
                message="工作区导出未启用。",
                mode=normalized,
            )
        if not is_admin:
            return await self._audit(
                connection_id,
                player_name,
                normalized,
                ExportOutcome.rejected(
                    ExportErrorCode.NOT_ADMIN,
                    "工作区导出仅管理员可用。",
                    mode=normalized,
                ),
            )
        if normalized not in _SUPPORTED_MODES:
            return await self._audit(
                connection_id,
                player_name,
                normalized,
                ExportOutcome.rejected(
                    ExportErrorCode.INVALID_PARAMS,
                    "mode 只接受 runtime 或 dev。",
                    mode=normalized,
                ),
            )
        display_name = _normalize_text(name)
        if len(display_name) > MAX_DISPLAY_NAME_CHARS:
            return await self._audit(
                connection_id,
                player_name,
                normalized,
                ExportOutcome.rejected(
                    ExportErrorCode.INVALID_PARAMS,
                    f"name 最多 {MAX_DISPLAY_NAME_CHARS} 字符。",
                    mode=normalized,
                ),
            )
        display_description = _normalize_text(description)
        if len(display_description) > MAX_DESCRIPTION_CHARS:
            return await self._audit(
                connection_id,
                player_name,
                normalized,
                ExportOutcome.rejected(
                    ExportErrorCode.INVALID_PARAMS,
                    f"description 最多 {MAX_DESCRIPTION_CHARS} 字符。",
                    mode=normalized,
                ),
            )
        entry_rel = self._entry_rel(check_exists=False)
        if entry_rel is None:
            return await self._audit(
                connection_id,
                player_name,
                normalized,
                ExportOutcome.rejected(
                    ExportErrorCode.INVALID_PARAMS,
                    f"入口不存在或越出工作区: {self._config.entry}",
                    mode=normalized,
                ),
            )

        acquisition = await self._lock.acquire(
            player_name, lease_token, request_id=request_id
        )
        if not acquisition.acquired:
            holder = acquisition.state.holder
            return await self._audit(
                connection_id,
                player_name,
                normalized,
                ExportOutcome.rejected(
                    ExportErrorCode.BUSY,
                    f"工作区写锁由 {holder} 持有，导出未开始。"
                    if holder else "工作区写入租约已失效，导出未开始。",
                    mode=normalized,
                ),
            )
        newly_acquired = not acquisition.renewed
        acquired_token = acquisition.state.lease_token
        try:
            async with self._lock.maintain(
                player_name, lambda: acquired_token, request_id
            ):
                cleanup_warnings: list[str] = []
                snapshot_root: Path | None = None
                try:
                    async with async_snapshot(self._export_snapshot(cleanup_warnings)) as snapshot_root:
                        lease_valid = await self._lock.held_by(
                            player_name, acquired_token, request_id
                        )
                        snapshot_entry = self._entry_rel(snapshot_root)
                        if not lease_valid:
                            outcome = ExportOutcome.rejected(
                                ExportErrorCode.BUSY,
                                "工作区写入租约在创建快照期间失效，导出未开始。",
                                mode=normalized,
                            )
                        elif snapshot_entry is None:
                            outcome = ExportOutcome.rejected(
                                ExportErrorCode.INVALID_PARAMS,
                                f"快照入口不存在或越出工作区: {self._config.entry}",
                                mode=normalized,
                            )
                        else:
                            outcome = await self._export_locked(
                                source_root=snapshot_root,
                                entry_rel=snapshot_entry,
                                mode=ExportMode(normalized),
                                player_name=player_name,
                                lease_token=acquired_token,
                                request_id=request_id,
                                display_name=display_name,
                                description=display_description,
                            )
                except (RuntimeError, OSError):
                    outcome = ExportOutcome.failed(
                        ExportErrorCode.IO_ERROR,
                        "工作区快照创建失败，导出未开始。请重读工作区后重试。"
                        if snapshot_root is None else "读取工作区快照或导出时发生错误。",
                        mode=normalized,
                    )
                if cleanup_warnings:
                    outcome = replace(outcome, warnings=(*outcome.warnings, *cleanup_warnings))
        finally:
            if newly_acquired and acquired_token is not None:
                await self._lock.release(
                    player_name,
                    lease_token=acquired_token,
                    request_id=request_id,
                )
        return await self._audit(
            connection_id, player_name, normalized, outcome
        )

    # -- internals ---------------------------------------------------------

    def _entry_rel(
        self, root: Path | None = None, *, check_exists: bool = True
    ) -> str | None:
        raw = self._config.entry.strip()
        relative = Path(raw)
        if relative.is_absolute() or any(
            part == ".." for part in relative.parts
        ):
            return None
        workspace_root = root or self._root
        target = (workspace_root / relative).resolve()
        if not target.is_relative_to(workspace_root.resolve()):
            return None
        if target.suffix not in {".ts", ".tsx", ".mts"}:
            return None
        if check_exists and not target.is_file():
            return None
        return relative.as_posix()

    @contextmanager
    def _export_snapshot(self, warnings: list[str]) -> Iterator[Path]:
        """在线程内隔离退出错误，避免清理覆盖导出结果或取消。"""
        closing = False
        try:
            with self._snapshot() as root:
                yield root
                closing = True
        except (RuntimeError, OSError) as exc:
            if not closing:
                raise
            logger.warning("export_snapshot_cleanup_failed", error=type(exc).__name__)
            warnings.append("工作区快照清理失败，临时目录可能仍占用磁盘空间。")

    @contextmanager
    def _snapshot(self) -> Iterator[Path]:
        """提供一次导出期间稳定的源码树。"""

        if self._snapshot_factory is not None:
            with self._snapshot_factory() as root:
                yield root
            return
        with tempfile.TemporaryDirectory(prefix="mcbe-export-source-") as tmp:
            snapshot_root = Path(tmp) / "source"
            shutil.copytree(
                self._root,
                snapshot_root,
                ignore=shutil.ignore_patterns("node_modules", "build", ".git"),
            )
            yield snapshot_root

    def _new_export_id(self) -> str:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        return f"{stamp}-{secrets.token_hex(2)}"

    def _pick_export_id(self) -> str:
        export_id = self._new_export_id()
        for _ in range(_MAX_ID_ATTEMPTS):
            if not (self._output_root / export_id).exists():
                return export_id
            export_id = self._new_export_id()
        return export_id

    async def _export_locked(
        self,
        *,
        source_root: Path,
        entry_rel: str,
        mode: ExportMode,
        player_name: str,
        lease_token: str | None,
        request_id: str | None,
        display_name: str,
        description: str,
    ) -> ExportOutcome:
        config = self._config
        staging: Path | None = None
        warnings: tuple[str, ...] = ()
        try:
            versions = await disk_io(
                lambda: workspace_module_versions(source_root, installed_root=self._root)
            )
            esbuild = self._compiler_path() if self._compiler_path else find_esbuild(config.esbuild_path)
            artifact = None
            if esbuild is None:
                if mode is ExportMode.RUNTIME:
                    raise _ExportFailure(
                        ExportErrorCode.ESBUILD_MISSING,
                        "host 未找到 esbuild，纯使用模式无法编译 TypeScript；"
                        "请先安装 esbuild 或改用 dev 模式导出源码。",
                    )
                warnings = (
                    "host 未安装 esbuild，未做编译校验；"
                    "请在本机 pnpm install && pnpm build 后使用。",
                )
            else:
                artifact = await compile_workspace(
                    source_root,
                    entry_rel,
                    esbuild_path=esbuild,
                    timeout_seconds=config.compile_timeout_seconds,
                    cache_root=self._root,
                    compiler_version=self._compiler_version() if self._compiler_version else None,
                )

            self._prepare_output_root()
            export_id = self._pick_export_id()
            pack_name = f"{config.pack_name_prefix}-{export_id}"
            if mode is ExportMode.DEV:
                pack_name = f"{pack_name}-dev"
            pack_title = display_name or pack_name
            pack_description = description or (
                DEFAULT_RUNTIME_DESCRIPTION
                if mode is ExportMode.RUNTIME
                else DEFAULT_DEV_DESCRIPTION
            )
            staging = Path(
                tempfile.mkdtemp(
                    prefix=f".tmp-{export_id}-", dir=str(self._output_root)
                )
            )
            payload = staging / "payload"
            payload.mkdir()

            if mode is ExportMode.RUNTIME:
                if artifact is None:  # pragma: no cover - 上面的分支已拒绝
                    raise _ExportFailure(
                        ExportErrorCode.ESBUILD_MISSING,
                        "缺少编译产物。",
                    )
                header_uuid = build_runtime_payload(
                    payload,
                    self._templates,
                    pack_name=pack_name,
                    js=artifact.js,
                    modules=artifact.modules,
                    script_eval=config.script_eval,
                    include_pack_icon=config.include_pack_icon,
                    display_name=pack_title,
                    description=pack_description,
                    versions=versions,
                )
            else:
                sources = await disk_io(lambda: source_files(source_root))
                modules = artifact.modules if artifact else ()
                if not artifact and await disk_io(
                    lambda: any(b"@minecraft/server-ui" in p.read_bytes() for p in sources)
                ):
                    modules = ("@minecraft/server-ui",)
                header_uuid = await disk_io(lambda: build_dev_project(
                    payload,
                    self._templates,
                    pack_name=pack_name,
                    source_root=source_root,
                    entry_rel=entry_rel,
                    source_files=sources,
                    modules=modules,
                    include_pack_icon=config.include_pack_icon,
                    display_name=pack_title,
                    description=pack_description,
                    versions=versions,
                ))

            file_count, byte_count = await disk_io(lambda: _directory_stats(payload))
            if byte_count > config.max_export_bytes:
                self._discard_new_compile_cache(artifact)
                raise _ExportFailure(
                    ExportErrorCode.SIZE_EXCEEDED,
                    f"导出体积 {byte_count} 字节超过上限 "
                    f"{config.max_export_bytes} 字节。",
                    warnings=warnings,
                )

            meta = ExportMeta(
                export_id=export_id,
                mode=mode,
                pack_name=pack_name,
                uuid=header_uuid,
                compile_hash=(
                    artifact.compile_hash if artifact is not None else None
                ),
                compile=(
                    ExportCompileMeta(
                        status="ok",
                        hash=artifact.compile_hash,
                        bytes=artifact.byte_count,
                    )
                    if artifact is not None
                    else ExportCompileMeta(status="unavailable")
                ),
                file_count=file_count,
                bytes=byte_count,
                source=ExportSourceMeta(
                    entry=entry_rel, workspace=str(self._root)
                ),
                created_at=datetime.now().astimezone().isoformat(
                    timespec="microseconds"
                ),
                player=player_name,
            )
            (staging / "export_meta.json").write_text(
                meta.dumps() + "\n", encoding="utf-8"
            )

            final = self._output_root / export_id
            if final.exists():
                raise _ExportFailure(
                    ExportErrorCode.DEST_EXISTS,
                    f"导出目录已存在: {final}",
                    warnings=warnings,
                )
            if not await self._lock.held_by(player_name, lease_token, request_id):
                raise _ExportFailure(
                    ExportErrorCode.BUSY, "工作区写入租约已失效，未发布导出包。"
                )
            try:
                staging.rename(final)
            except OSError as exc:
                if exc.errno in (errno.EEXIST, errno.ENOTEMPTY):
                    raise _ExportFailure(
                        ExportErrorCode.DEST_EXISTS,
                        f"导出目录已存在: {final}",
                        warnings=warnings,
                    ) from exc
                raise
            staging = None
            self._prune(final)
        except asyncio.CancelledError:
            self._remove_staging(staging)
            raise
        except _ExportFailure as exc:
            self._remove_staging(staging)
            return ExportOutcome.failed(
                exc.code,
                exc.message,
                mode=mode.value,
                warnings=exc.warnings,
                diagnostics=exc.diagnostics,
            )
        except CompileError as exc:
            self._remove_staging(staging)
            return ExportOutcome.failed(
                exc.code,
                exc.message,
                mode=mode.value,
                warnings=warnings,
                diagnostics=exc.diagnostics,
            )
        except ExportTemplateError as exc:
            self._remove_staging(staging)
            return ExportOutcome.failed(
                exc.code,
                exc.message,
                mode=mode.value,
                warnings=warnings,
            )
        except OSError as exc:
            self._remove_staging(staging)
            code = (
                ExportErrorCode.DISK_FULL
                if exc.errno == errno.ENOSPC
                else ExportErrorCode.IO_ERROR
            )
            return ExportOutcome.failed(
                code,
                f"文件系统错误: {exc}",
                mode=mode.value,
                warnings=warnings,
            )

        return ExportOutcome(
            status=ExportStatus.EXPORTED,
            message=f"已导出到 {final}",
            mode=mode.value,
            export_dir=str(final),
            export_id=export_id,
            file_count=file_count,
            bytes=byte_count,
            compile_hash=(
                artifact.compile_hash if artifact is not None else None
            ),
            warnings=warnings,
        )

    def _remove_staging(self, staging: Path | None) -> None:
        if staging is None:
            return
        shutil.rmtree(staging, ignore_errors=True)

    def _discard_new_compile_cache(
        self, artifact: CompileArtifact | None
    ) -> None:
        """导出失败时清掉本次新写的编译缓存；命中既有缓存则保留。"""

        if artifact is None or not artifact.new_directory:
            return
        shutil.rmtree(
            artifact_dir(self._root, artifact.compile_hash), ignore_errors=True
        )

    def _prune(self, current: Path) -> None:
        """仅清理同世界可确认的历史产物，本次发布始终保留。"""
        entries = []
        try:
            for path in self._output_root.iterdir():
                if (path == current or path.is_symlink() or not path.is_dir()
                        or not EXPORT_ID_PATTERN.fullmatch(path.name)):
                    continue
                metadata = path / "export_meta.json"
                meta = ExportMeta.model_validate_json(metadata.read_bytes())
                if meta.export_id != path.name or not (path / "payload").is_dir():
                    raise ValueError("导出记录与目录不一致")
                entries.append((datetime.fromisoformat(meta.created_at).timestamp(),
                                metadata.stat().st_mtime_ns, path))
        except (OSError, ValueError, OverflowError) as exc:
            logger.warning(
                "export_prune_failed", path=str(self._output_root), error=type(exc).__name__
            )
            return
        entries.sort(key=lambda item: item[:2], reverse=True)
        keep = self._config.keep_exports - 1
        if 0 < keep < len(entries) and entries[keep - 1][:2] == entries[keep][:2]:
            logger.warning("export_prune_failed", path=str(self._output_root), error="历史导出时间相同")
            return
        for _, _, old in entries[keep:]:
            try:
                shutil.rmtree(old)
            except OSError as exc:
                logger.warning(
                    "export_prune_failed", path=str(old), error=str(exc)
                )

    async def _audit(
        self,
        connection_id: UUID,
        player_name: str,
        mode: str,
        outcome: ExportOutcome,
    ) -> ExportOutcome:
        """审计一行；写入失败只记 warning，不改变结果。"""

        try:
            await asyncio.to_thread(
                append_export_audit,
                self._audit_file,
                player=player_name,
                connection_id=connection_id,
                mode=mode,
                export_id=outcome.export_id,
                ok=outcome.ok,
                reason=(
                    outcome.reason.value
                    if outcome.reason is not None
                    else None
                ),
                files=outcome.file_count,
                bytes_used=outcome.bytes,
                compile_hash=outcome.compile_hash,
            )
        except Exception as exc:  # noqa: BLE001 - audit never changes the result
            logger.warning(
                "export_audit_failed",
                path=str(self._audit_file),
                error_type=type(exc).__name__,
            )
        return outcome


def build_exporter(
    settings: Settings, workspace: WorkspaceRuntime | None, *,
    templates: AddonTemplates | None = None,
) -> WorkspaceExporter | None:
    """按配置构造导出服务；关闭或工作区缺失时返回 ``None``。"""

    config = settings.agent.workspace.export
    if not config.enabled:
        return None
    if workspace is None:
        raise ExportConfigurationError(
            "agent.workspace.export.enabled=true 需要 agent.workspace.enabled=true"
        )
    return WorkspaceExporter(
        config,
        root=workspace.root,
        world_id=workspace.world_id,
        templates=templates,
        lock=workspace.lock,
        audit_file=settings.agent.dynamic_js.audit_file,
        snapshot=getattr(workspace, "snapshot", None),
        compiler_path=lambda: workspace.compiler.path,
        compiler_version=lambda: workspace.compiler.version,
    )


__all__ = [
    "EXPORT_ID_PATTERN",
    "ExportConfigurationError",
    "WorkspaceExporter",
    "build_exporter",
]
