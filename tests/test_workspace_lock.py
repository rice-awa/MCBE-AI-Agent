"""同世界文件并发、请求草稿与发布边界。"""

import asyncio
import os
import threading
from pathlib import Path
from uuid import uuid4

import pytest

from config.settings import Settings
from services.agent.workspace import WorkspaceFileConflict, WorkspaceRuntime, build_workspace


@pytest.fixture
def workspace(tmp_path: Path) -> WorkspaceRuntime:
    settings = Settings.model_validate(
        {"agent": {"workspace": {"enabled": True, "root_dir": str(tmp_path)}}}
    )
    runtime = build_workspace(settings, world_id=uuid4())
    assert runtime
    runtime.ensure_root()
    return runtime


async def test_group_isolation_and_stale_publication(workspace: WorkspaceRuntime) -> None:
    a, b = workspace.new_draft(allows=lambda *nodes: True), workspace.new_draft(allows=lambda *nodes: True)
    root = workspace.root
    target = root / "src/main.ts"
    target.write_bytes(b"old")
    with pytest.raises(WorkspaceFileConflict):
        await a.write_bytes("src/main.ts", b"unread")
    for draft in (a, b):
        assert await draft.read_bytes("src/main.ts") == b"old"
    await a.write_bytes("src/./main.ts", b"new")
    with workspace.snapshot() as snapshot:
        assert (snapshot / "src/main.ts").read_bytes() == b"old"
        assert not (snapshot / "src/game.ts").exists()
    await a.write_bytes("src/game.ts", b"game")
    await b.write_bytes("src/main.ts", b"other")
    await b.write_bytes("src/b.ts", b"b")
    with workspace.snapshot(b) as preview:
        assert (preview / "src/main.ts").read_bytes() == b"other"
        assert not (preview / "src/game.ts").exists()
    with workspace.snapshot(a, publish=True) as snapshot:
        assert (snapshot / "src/main.ts").read_bytes() == b"new"
        assert (snapshot / "src/game.ts").read_bytes() == b"game"
        with pytest.raises(WorkspaceFileConflict) as error:
            await b.publish()
        assert error.value.result() == {
            "ok": False,
            "path": "src/main.ts",
            "reason": "FILE_CHANGED",
        }
        assert not (root / "src/b.ts").exists()
        assert await b.read_bytes("src/main.ts") == b"new"
        assert (await b.stat("src/main.ts")).size == len(b"new")
        with pytest.raises(WorkspaceFileConflict), workspace.snapshot(b):
            pytest.fail("未合并的草稿不得用于预检")
        await b.write_bytes("src/main.ts", b"merged")
        await b.publish()
        assert (snapshot / "src/main.ts").read_bytes() == b"new"
    assert target.read_bytes() == b"merged"
    assert not b.directory.exists()


async def test_parallel_writes_and_create_race(
    workspace: WorkspaceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = workspace.new_draft(allows=lambda *nodes: True), workspace.new_draft(allows=lambda *nodes: True)
    original = os.replace
    barrier = threading.Barrier(2, timeout=3)

    def simultaneous(src: Path, dst: Path) -> None:
        barrier.wait()
        original(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", simultaneous)
        await asyncio.gather(a.write_bytes("src/a", b"a"), b.write_bytes("src/b", b"b"))
        await asyncio.gather(a.publish(), b.publish())
    await asyncio.gather(a.make_dir("p"), b.make_dir("p"))
    await asyncio.gather(a.write_bytes("p/file", b"a"), b.write_bytes("p/file", b"b"))
    outcomes = await asyncio.gather(a.publish(), b.publish(), return_exceptions=True)
    assert sum(isinstance(result, WorkspaceFileConflict) for result in outcomes) == 1
    assert (workspace.root / "p/file").read_bytes() in (b"a", b"b")


async def test_cancel_preserves_draft_across_restart(
    workspace: WorkspaceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = workspace.new_draft(allows=lambda *nodes: True)
    started, release = threading.Event(), threading.Event()
    original = os.replace

    def blocked(src: Path, dst: Path) -> None:
        started.set()
        assert release.wait(5)
        original(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", blocked)
        task = asyncio.create_task(draft.write_bytes("src/a", b"saved"))
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    settings = Settings.model_validate(
        {"agent": {"workspace": {"enabled": True, "root_dir": str(workspace.root.parent)}}}
    )
    restarted = build_workspace(settings, world_id=workspace.world_id)
    assert restarted
    with restarted.snapshot() as snapshot:
        assert not (snapshot / "src/a").exists()
    assert (draft.directory / "src/a").read_bytes() == b"saved"
    await restarted.new_draft(allows=lambda *nodes: True).write_bytes("src/a", b"fresh")


async def test_interrupted_publication_rolls_back_and_keeps_draft(
    workspace: WorkspaceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = workspace.new_draft(allows=lambda *nodes: True)
    target = workspace.root / "src/a"
    target.write_bytes(b"original")
    await draft.read_bytes("src/a")
    await draft.write_bytes("src/a", b"new")
    await draft.write_bytes("src/b", b"also new")
    original = os.replace

    def fail_second(src: Path, dst: Path) -> None:
        if dst.name == "b":
            raise OSError("disk error")
        original(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_second)
        with pytest.raises(OSError, match="disk error"):
            await draft.publish()
    assert list(target.parent.iterdir()) == [target]
    assert target.read_bytes() == b"original"
    assert (draft.directory / "src/a").read_bytes() == b"new"
    assert (draft.directory / "src/b").read_bytes() == b"also new"
    await draft.publish()
    assert target.read_bytes() == b"new"


async def test_alias_stale_parent_and_symlink_conflicts(workspace: WorkspaceRuntime) -> None:
    a, b = workspace.new_draft(allows=lambda *nodes: True), workspace.new_draft(allows=lambda *nodes: True)
    target = workspace.root / "src/a"
    target.write_bytes(b"old")
    assert await a.read_bytes("src/a") == b"old"
    assert await b.read_bytes(str(target)) == b"old"
    await a.write_bytes("src/../src/a", b"new")
    await a.publish()
    with pytest.raises(WorkspaceFileConflict):
        await b.write_bytes("src/a", b"lost update")
    with pytest.raises(WorkspaceFileConflict):
        await b.make_dir("src/a")
    await a.make_dir("games/demo")
    await b.write_bytes("games", b"file")
    await b.publish()
    with pytest.raises(WorkspaceFileConflict):
        await a.publish()
    assert (workspace.root / "games").read_bytes() == b"file"
    (workspace.root / "link").symlink_to(workspace.root.parent, target_is_directory=True)
    for path in ("../escaped", "link/escaped"):
        with pytest.raises(PermissionError):
            await a.write_bytes(path, b"not allowed")
    assert not (workspace.root.parent / "escaped").exists()


async def test_cleanup_failure_keeps_commit_and_detaches_old_draft(
    workspace: WorkspaceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = workspace.new_draft(allows=lambda *nodes: True)
    await draft.write_bytes("src/a", b"saved")
    old = draft.directory

    def fail_cleanup(path: Path) -> None:
        raise OSError("cleanup failed")

    with monkeypatch.context() as patch:
        patch.setattr("services.agent.workspace_files.shutil.rmtree", fail_cleanup)
        await draft.publish()
    assert not draft.pending and draft.directory != old
    assert (workspace.root / "src/a").read_bytes() == b"saved"
    (workspace.root / "src/a").write_bytes(b"newer")
    await draft.write_bytes("src/b", b"next")
    with workspace.snapshot(draft) as snapshot:
        assert (snapshot / "src/a").read_bytes() == b"newer"


async def test_backup_cleanup_failure_does_not_undo_publication(
    workspace: WorkspaceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = workspace.new_draft(allows=lambda *nodes: True)
    target = workspace.root / "src/a"
    target.write_bytes(b"old")
    await draft.read_bytes("src/a")
    await draft.write_bytes("src/a", b"new")
    unlink = Path.unlink
    failed: list[Path] = []

    def fail_backup(path: Path, missing_ok: bool = False) -> None:
        if path.exists() and path.read_bytes() == b"old":
            failed.append(path)
            raise PermissionError("backup busy")
        unlink(path, missing_ok=missing_ok)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail_backup)
        await draft.publish()
    assert len(failed) == 1 and not draft.pending
    assert target.read_bytes() == b"new" and list(target.parent.iterdir()) == [target]
    await draft.write_bytes("src/a", b"next")
    await draft.publish()
    assert target.read_bytes() == b"next"
