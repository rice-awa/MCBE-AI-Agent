"""真实数据通路：产品启动配置 + FunctionModel（不上网）写入本地审计库。"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic_ai.models.function import FunctionModel

from config import observability
from config.settings import Settings
from services.agent.application import AgentApplication
from services.agent.contracts import PlayerSnapshotOutcome, SnapshotStatus
from services.agent.events import RunCompleted
from tools.audit.store import AuditStore

ROOT = Path(__file__).resolve().parents[1]

_SUBPROCESS_RUN = r"""
import asyncio
import os
from uuid import uuid4

import logfire
from pydantic_ai.messages import ToolReturnPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

from config.observability import setup_logfire
from config.settings import LogfireConfig, Settings
from services.agent.agent_core import build_agent, run_agent
from services.agent.contracts import PlayerSnapshotOutcome, SnapshotStatus, WorldBinding
from services.agent.tools import AgentDeps, ToolManager
from services.agent.wiki import UnavailableWikiGateway


class Snapshots:
    async def fetch_player_snapshot(self, connection_id, player_name):
        return PlayerSnapshotOutcome(
            status=SnapshotStatus.OK,
            target=player_name,
            data={"position": "1, 2, 3"},
            message="",
        )


def last_tool(messages):
    for message in reversed(messages):
        for part in reversed(getattr(message, "parts", ())):
            if isinstance(part, ToolReturnPart):
                return part
    return None


async def stream(messages, info):
    if last_tool(messages) is None:
        yield {0: DeltaToolCall(name="get_player_snapshot", json_args="{}", tool_call_id="c1")}
        return
    yield "你在 1, 2, 3。"


async def main():
    settings = Settings(
        logfire=LogfireConfig(
            audit_db=os.environ["AUDIT_DB"],
            send_to_logfire="never",
            console=False,
            send_logs=False,
        )
    )
    assert setup_logfire(settings) is True
    agent = build_agent(
        settings,
        instructions="你是测试助手。",
        tools=ToolManager.from_settings(settings.agent),
    )
    model = FunctionModel(stream_function=stream, model_name="real-model")
    outcome = await run_agent(
        agent,
        model=model,
        model_settings=None,
        prompt="我在哪",
        history=[],
        deps=AgentDeps(
            connection_id=uuid4(),
            player_name="Alex",
            snapshots=Snapshots(),
            world=WorldBinding(),
            wiki=UnavailableWikiGateway(),
        ),
        settings=settings,
        sink=None,
        player_name="Alex",
        conversation_id="conv-x",
        response_id="req-real",
        provider_name="main",
    )
    assert outcome.success
    logfire.shutdown(flush=True)


asyncio.run(main())
"""


def test_product_setup_writes_a_real_run(tmp_path: Path) -> None:
    """setup_logfire 默认审计配置能把一次真实 span 写入 SQLite。"""

    db = tmp_path / "audit.sqlite3"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    env["AUDIT_DB"] = str(db)
    env.pop("LOGFIRE_TOKEN", None)
    env.pop("MCBE_AUDIT_DB", None)
    result = subprocess.run(
        [sys.executable, "-c", _SUBPROCESS_RUN],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr

    store = AuditStore(db)
    try:
        listing = store.list_requests()
        assert listing["total"] == 1
        request = listing["items"][0]
        assert request["id"] == "req-real"
        assert request["player"] == "Alex"
        assert request["conversation"] == "conv-x"
        assert request["provider"] == "main"
        assert request["model"] == "real-model"
        assert request["status"] == "ok"
        assert request["tool_call_count"] == 1
        assert request["input_preview"] == "我在哪"
        assert "1, 2, 3" in request["output_text"]
        assert {
            span["operation"] for span in store.get_spans(request["trace_id"])
        } == {"invoke_agent", "chat", "execute_tool"}
    finally:
        store.close()


class _Snapshots:
    async def fetch_player_snapshot(
        self, connection_id, player_name
    ) -> PlayerSnapshotOutcome:
        return PlayerSnapshotOutcome(
            status=SnapshotStatus.OK,
            target=player_name,
            data={"position": "0, 64, 0"},
            message="",
        )


async def _stream(messages, info):
    yield "收到。"


async def _exercise_app(app: AgentApplication, store: AuditStore) -> None:
    await app.start()
    finished = asyncio.Event()

    async def sink(event) -> None:
        if isinstance(event, RunCompleted):
            finished.set()

    try:
        result = app.submit(
            connection_id=uuid4(),
            player_name="Alex",
            conversation_id="conv-app",
            text="你好",
            sink=sink,
        )
        assert result.accepted
        running = store.get_request(result.response_id)
        assert running is not None
        assert running["status"] == "running"

        await asyncio.wait_for(finished.wait(), timeout=10)
        done = store.get_request(result.response_id)
        assert done is not None
        assert done["status"] == "ok"
        assert done["player"] == "Alex"
        assert done["conversation"] == "conv-app"
        assert done["provider"] == app._settings.default_provider
        assert done["output_text"] == "收到。"
    finally:
        await app.shutdown()


def test_agent_application_records_running_then_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Host 受理即写 running；运行结束写终态，不依赖 span 导出时序。"""

    store = AuditStore(tmp_path / "audit.sqlite3")
    monkeypatch.setattr(observability, "_audit_store", store)
    try:
        app = AgentApplication(
            Settings(),
            _Snapshots(),
            model_factory=lambda config: FunctionModel(
                stream_function=_stream, model_name="app-model"
            ),
        )
        asyncio.run(_exercise_app(app, store))
    finally:
        store.close()
