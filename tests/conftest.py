"""导出测试共享夹具：假 esbuild、工作区样本与 exporter 工厂。

全部夹具只使用 ``tmp_path`` 与仓库内资产，不访问网络或真实 TypeScript 工具链。
"""

from __future__ import annotations

import shutil
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path

import pytest

from config.settings import ExportConfig, Settings
from services.agent.export.service import WorkspaceExporter
from services.agent.workspace import build_workspace

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "config" / "templates" / "addon"
EXPORT_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "export"


@pytest.fixture(autouse=True)
def offline_workspace_compiler(monkeypatch: pytest.MonkeyPatch) -> None:
    def offline(folder: Path) -> Path:
        raise RuntimeError("离线测试禁止 npm 联网")

    monkeypatch.setattr("services.agent.workspace_compiler._install", offline)


def _copy_workspace(source: Path, target: Path) -> Path:
    shutil.copytree(source, target)
    return target


@pytest.fixture
def workspace_root(tmp_path: Path) -> Path:
    return _copy_workspace(
        EXPORT_FIXTURES / "workspace", tmp_path / "ws"
    )


@pytest.fixture
def third_party_workspace(tmp_path: Path) -> Path:
    return _copy_workspace(
        EXPORT_FIXTURES / "workspace_third_party",
        tmp_path / "ws-third-party",
    )


@pytest.fixture
def fake_esbuild(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """把假 esbuild 拷成可执行文件，默认成功模式并记录调用。"""

    binary = tmp_path / "fake_esbuild"
    source = (EXPORT_FIXTURES / "fake_esbuild.py").read_text(encoding="utf-8")
    binary.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.setenv("FAKE_ESBUILD_MODE", "ok")
    monkeypatch.setenv("FAKE_ESBUILD_LOG", str(tmp_path / "fake_esbuild.log"))
    return str(binary)


@pytest.fixture
def esbuild_mode(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    def select(mode: str) -> None:
        monkeypatch.setenv("FAKE_ESBUILD_MODE", mode)

    return select


@pytest.fixture
def esbuild_log(tmp_path: Path) -> Path:
    return tmp_path / "fake_esbuild.log"


@pytest.fixture
def templates_copy(tmp_path: Path) -> Path:
    target = tmp_path / "templates"
    shutil.copytree(TEMPLATES, target)
    return target


@pytest.fixture
def make_exporter(
    tmp_path: Path,
    workspace_root: Path,
    fake_esbuild: str,
) -> Callable[..., WorkspaceExporter]:
    """按需构造 exporter；``overrides`` 覆盖 ``agent.workspace.export`` 字段。"""

    def factory(
        *,
        root: Path | None = None,
        audit_file: Path | None = None,
        template_dir: Path | None = None,
        esbuild_path: str | None = None,
        snapshot: Callable[..., AbstractContextManager[Path]] | None = None,
        **overrides: object,
    ) -> WorkspaceExporter:
        values: dict[str, object] = {
            "enabled": True,
            "template_dir": str(template_dir or TEMPLATES),
            "output_dir": str(tmp_path / "exports"),
            "server_id": "default",
            "esbuild_path": esbuild_path or fake_esbuild,
            "compile_timeout_seconds": 5,
        }
        values.update(overrides)
        config = ExportConfig.model_validate(values)
        if snapshot is None:
            runtime = build_workspace(Settings.model_validate({
                "agent": {"workspace": {"enabled": True, "root_dir": str(root or workspace_root)}}
            }))
            assert runtime is not None
            snapshot = runtime.snapshot
        return WorkspaceExporter(
            config,
            root=root or workspace_root,
            audit_file=audit_file or (tmp_path / "export_audit.jsonl"),
            snapshot=snapshot,
        )

    return factory
