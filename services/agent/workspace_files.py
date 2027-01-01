"""按世界协调文件提交。Harness 只访问请求自己的草稿和已发布的文件。"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path
from threading import Condition
from uuid import uuid4

from pydantic_ai.workspaces import FileEntry

from config.logging import get_logger
from services.agent.workspace_io import disk_io

logger = get_logger(__name__)

# Harness 写入时也会内部读取旧内容作 diff，不能将这种读取算作模型的基线。
_file_tool: ContextVar[tuple[str, dict[Path, bytes | None] | None]] = ContextVar(
    "file_tool", default=("read_file", None)
)


class WorkspacePermissionDenied(RuntimeError):
    reason = "FORBIDDEN"


def require_workspace(allows: Callable[..., bool], *extra: str) -> None:
    nodes = ("mcai.workspace", *extra)
    if not allows(*nodes):
        missing = next((node for node in nodes if not allows(node)), "、".join(nodes))
        raise WorkspacePermissionDenied(f"工作区操作需要 {missing}")


class WorkspaceFileConflict(RuntimeError):
    reason = "FILE_CHANGED"

    def __init__(self, path: Path) -> None:
        self.path = path.as_posix()
        super().__init__(self.path)

    def result(self) -> dict[str, object]:
        return {"ok": False, "reason": self.reason, "path": self.path}


class WorkspaceFiles:
    """一次保留整组路径，父子互斥、同级并行。根路径仅用于快照取样。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._condition = Condition()
        self._active: set[Path] = set()

    @contextmanager
    def reserve(self, *paths: Path) -> Iterator[None]:
        def available() -> bool:
            return not any(
                a.is_relative_to(b) or b.is_relative_to(a)
                for a in self._active for b in paths
            )

        with self._condition:
            self._condition.wait_for(available)
            self._active.update(paths)
        try:
            yield
        finally:
            with self._condition:
                self._active.difference_update(paths)
                self._condition.notify_all()


@contextmanager
def _staged(target: Path, content: bytes) -> Iterator[Path]:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=target.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
        yield tmp
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("workspace_temp_cleanup_failed", path=str(tmp), error=str(exc))


class WorkspaceDraft:
    """请求级 SupportsFilesystem 后端；磁盘目录只存本轮尚未发布的改动。"""

    ref = None

    def __init__(self, files: WorkspaceFiles, *, allows: Callable[..., bool]) -> None:
        self._allows = allows
        self._blocked: str | None = None
        self.files = files
        self.root = files.root
        self.directory = self.root.parent / ".drafts" / self.root.name / uuid4().hex
        self._reads: dict[Path, bytes | None] = {}
        self._changes: dict[Path, bytes | None] = {}
        self._directories: set[Path] = set()

    @property
    def pending(self) -> bool:
        return bool(self._changes or self._directories)

    def block_auto_publish(self, message: str) -> None:
        # 只有显式、重新授权的发布才能提交被拦下的这批改动。
        if self.pending:
            self._blocked = message

    def require_access(self) -> None:
        try:
            require_workspace(self._allows)
        except WorkspacePermissionDenied as exc:
            self.block_auto_publish(str(exc))
            raise

    async def working_dir(self) -> str:
        self.require_access()
        return str(self.root)

    async def realpath(self, path: str) -> str:
        self.require_access()
        return await disk_io(lambda: str(Path(path).resolve()))

    def _key(self, path: str) -> Path:
        target = Path(os.path.normpath(self.root / path))
        if not target.is_relative_to(self.root):
            raise PermissionError("outside root_dir")
        return target.relative_to(self.root)

    def _validate(self, key: Path) -> None:
        self.require_access()
        for base in (self.root, self.directory):
            target = base / key
            if target.resolve() != target:
                raise PermissionError("工作区路径不能包含符号链接")
            for parent in key.parents:
                if (base / parent).exists() and not (base / parent).is_dir():
                    raise WorkspaceFileConflict(key)

    def _published(self, key: Path) -> bytes | None:
        target = self.root / key
        if not target.exists():
            return None
        if not target.is_file():
            raise WorkspaceFileConflict(key)
        return target.read_bytes()

    @contextmanager
    def file_tool(self, name: str) -> Iterator[None]:
        # Harness 读取字节后还会校验行号和编码。仅成功交付的读取可更新基线。
        reads: dict[Path, bytes | None] = {}
        token = _file_tool.set((name, reads))
        try:
            yield
            self._reads.update(reads)
        finally:
            _file_tool.reset(token)

    def _read(self, key: Path) -> bytes:
        with self.files.reserve(key):
            self._validate(key)
            current = self._published(key)
            name, reads = _file_tool.get()
            if name == "read_file":
                if reads is None:
                    reads = self._reads
                reads[key] = current
            elif name in ("write_file", "edit_file") and self._reads.get(key) != current:
                raise WorkspaceFileConflict(key)
            if key in self._changes and self._changes[key] == current:
                return (self.directory / key).read_bytes()
            if current is None:
                raise FileNotFoundError(key)
            return current

    async def read_bytes(self, path: str) -> bytes:
        return await disk_io(lambda: self._read(self._key(path)))

    def _save(self, key: Path, data: bytes | None) -> None:
        with self.files.reserve(key):
            self._validate(key)
            target = self.directory / key
            if data is None:
                if (self.root / key).is_file() or target.is_file():
                    raise WorkspaceFileConflict(key)
                self.require_access()
                target.mkdir(parents=True, exist_ok=True)
                self._directories.add(key)
                return
            current = self._published(key)
            if target.is_dir() or self._reads.get(key) != current:
                raise WorkspaceFileConflict(key)
            with _staged(target, data) as tmp:
                self.require_access()
                os.replace(tmp, target)
            self._changes[key] = current
            self._reads[key] = current

    async def write_bytes(self, path: str, data: bytes) -> None:
        await disk_io(lambda: self._save(self._key(path), data))

    async def make_dir(self, path: str) -> None:
        await disk_io(lambda: self._save(self._key(path), None))

    async def remove(self, path: str) -> None:
        raise PermissionError("工作区不支持删除")

    def _entry(self, key: Path) -> FileEntry:
        target = self.directory / key
        if not target.exists() or (key in self._changes and self._changes[key] != self._published(key)):
            target = self.root / key
        info = target.stat()
        return FileEntry(
            name=target.name, path=str(self.root / key), is_dir=target.is_dir(), size=info.st_size
        )

    async def stat(self, path: str) -> FileEntry:
        def inspect() -> FileEntry:
            key = self._key(path)
            with self.files.reserve(key):
                self._validate(key)
                entry = self._entry(key)
                if _file_tool.get()[0] == "create_directory" and not entry.is_dir:
                    raise WorkspaceFileConflict(key)
                return entry

        return await disk_io(inspect)

    async def exists(self, path: str) -> bool:
        try:
            await self.stat(path)
        except FileNotFoundError:
            return False
        return True

    async def list_dir(self, path: str) -> list[FileEntry]:
        def listing() -> list[FileEntry]:
            key = self._key(path)
            with self.files.reserve(key):
                self._validate(key)
                if not self._entry(key).is_dir:
                    raise NotADirectoryError(path)
                names = {
                    item.name
                    for base in (self.root, self.directory)
                    if (base / key).is_dir()
                    for item in (base / key).iterdir()
                    if not item.is_symlink()
                }
                return [self._entry(key / name) for name in sorted(names)]

        return await disk_io(listing)

    def validate_reserved(self) -> None:
        """预检与发布必须看到同一组未冲突的改动。"""
        for key in sorted(self._changes):
            self._validate(key)
            if self._published(key) != self._changes[key]:
                raise WorkspaceFileConflict(key)
        for key in self._directories:
            self._validate(key)
            if (self.root / key).is_file():
                raise WorkspaceFileConflict(key)

    def publish_reserved(self, check: Callable[[], None] | None = None) -> None:
        """调用方已保留整组路径。先验证全部基线，磁盘错误时恢复已替换项。"""
        if not self.pending:
            return
        self.validate_reserved()

        def authorize() -> None:
            self.require_access()
            if check:
                check()

        authorize()
        # 在首个替换前写完全部临时文件。磁盘写满时无需再分配空间回滚。
        sources: dict[Path, bytes] = {}
        created: list[Path] = []
        replaced: list[Path] = []
        with ExitStack() as temps:
            staged: dict[Path, Path] = {}
            backups: dict[Path, Path] = {}
            try:
                directories = self._directories | {key.parent for key in self._changes}
                for key in sorted({p for d in directories for p in (d, *d.parents)}):
                    if not (self.root / key).exists():
                        authorize()
                        (self.root / key).mkdir(exist_ok=True)
                        created.append(self.root / key)
                for key in sorted(self._changes):
                    sources[key] = (self.directory / key).read_bytes()
                    staged[key] = temps.enter_context(_staged(self.root / key, sources[key]))
                    old = self._changes[key]
                    if old is not None:
                        backups[key] = temps.enter_context(_staged(self.directory / key, old))
                self.validate_reserved()
                authorize()
                for key, tmp in staged.items():
                    os.replace(tmp, self.root / key)
                    replaced.append(key)
            except (OSError, WorkspacePermissionDenied, WorkspaceFileConflict):
                for key in reversed(replaced):
                    if key in backups:
                        os.replace(backups[key], self.root / key)
                    else:
                        (self.root / key).unlink()
                temps.close()
                for path in reversed(created):
                    with suppress(OSError):
                        path.rmdir()
                raise
        self._reads.update(sources)
        self._blocked = None
        self._changes.clear()
        self._directories.clear()
        try:
            shutil.rmtree(self.directory)
        except OSError as exc:
            logger.warning("workspace_draft_cleanup_failed", directory=str(self.directory), error=str(exc))
            self.directory = self.directory.with_name(uuid4().hex)

    async def publish(self) -> None:
        def commit() -> None:
            with self.files.reserve(*sorted(self._changes.keys() | self._directories)):
                if self._blocked:
                    raise WorkspacePermissionDenied(self._blocked)
                self.publish_reserved()

        await disk_io(commit)
