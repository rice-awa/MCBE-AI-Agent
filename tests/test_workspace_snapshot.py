"""工作区快照隔离、稳定性与生命周期。"""

from __future__ import annotations

from pathlib import Path

import pytest

from config.settings import Settings
from services.agent.workspace import (
    WorkspaceSnapshotConflict,
    build_workspace,
)


def _workspace(root: Path):
    settings = Settings.model_validate(
        {"agent": {"workspace": {"enabled": True, "root_dir": str(root)}}}
    )
    runtime = build_workspace(settings)
    assert runtime is not None
    runtime.ensure_root()
    return runtime


def test_snapshot_is_a_stable_independent_tree_and_cleans_up(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    source = root / "src" / "main.ts"
    source.parent.mkdir(parents=True)
    source.write_text("export const value = 1", encoding="utf-8")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "ignored.ts").write_text("ignored", encoding="utf-8")
    runtime = _workspace(root)

    with runtime.snapshot() as snapshot_root:
        assert (snapshot_root / "src" / "main.ts").read_text() == (
            "export const value = 1"
        )
        assert not (snapshot_root / "node_modules").exists()
        source.write_text("export const value = 2", encoding="utf-8")
        assert (snapshot_root / "src" / "main.ts").read_text() == (
            "export const value = 1"
        )
        snapshot_path = snapshot_root

    assert not snapshot_path.exists()


def test_snapshot_rejects_concurrent_source_changes(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "workspace"
    source = root / "main.ts"
    root.mkdir()
    source.write_text("const value = 1", encoding="utf-8")
    runtime = _workspace(root)
    original_digest = __import__(
        "services.agent.workspace", fromlist=["_workspace_digest"]
    )._workspace_digest
    calls = 0

    def changing_digest(path: Path) -> str:
        nonlocal calls
        calls += 1
        if calls == 2:
            source.write_text("const value = 2", encoding="utf-8")
        return original_digest(path)

    monkeypatch.setattr("services.agent.workspace._workspace_digest", changing_digest)
    with pytest.raises(WorkspaceSnapshotConflict), runtime.snapshot():
        pytest.fail("不稳定快照不能交给调用方")
