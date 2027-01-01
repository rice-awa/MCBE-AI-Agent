"""导出全流程不发起网络请求：runtime 与 dev 在断网断言下都能完成。"""

from __future__ import annotations

import json
import socket
from pathlib import Path
from uuid import uuid4

import pytest

from services.agent.export.service import WorkspaceExporter


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("导出过程不应创建网络连接")

    # 事件循环自己的 self-pipe 需要 socketpair，因此只拦真正的出站调用。
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


async def _export(exporter: WorkspaceExporter, mode: str):
    return await exporter.export(
        connection_id=uuid4(),
        player_name="Admin",
        allows=lambda *nodes: True,
        mode=mode,
    )


@pytest.mark.asyncio
async def test_runtime_export_needs_no_network(
    make_exporter, no_network: None
) -> None:
    exporter = make_exporter()
    exporter.ensure_output_root()

    outcome = await _export(exporter, "runtime")

    assert outcome.ok is True
    meta = json.loads(
        (Path(outcome.export_dir) / "export_meta.json").read_text(
            encoding="utf-8"
        )
    )
    assert (
        Path(outcome.export_dir)
        / "payload"
        / "behavior_packs"
        / meta["pack_name"]
        / "manifest.json"
    ).is_file()


@pytest.mark.asyncio
async def test_dev_export_needs_no_network(
    make_exporter, no_network: None
) -> None:
    exporter = make_exporter()
    exporter.ensure_output_root()

    outcome = await _export(exporter, "dev")

    assert outcome.ok is True
    assert any(
        (Path(outcome.export_dir) / "payload").rglob("package.json")
    )
