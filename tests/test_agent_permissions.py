"""真实权限服务、玩家队列和 FunctionModel 的撤权时序。"""

import asyncio
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic_ai.models.function import DeltaToolCall, FunctionModel
from test_agent_minimal import Collector, FakeSnapshotGateway, _settings

from services.agent.application import AgentApplication
from services.agent.events import RunCompleted, RunFailed
from services.permissions import PermissionService


def _setup(tmp_path: Path, **options):
    settings = _settings(tmp_path, **options)
    settings.agent.mcp.enabled = False
    settings.auth.admins = ["Owner"]
    settings.permissions.file = str(tmp_path / "permissions.json")
    settings.permissions.path.write_text('{"users":{"Alex":{"role":"developer"}}}')
    settings.providers.instances["extra"] = settings.provider().model_copy(update={"model": "extra"})
    return settings, PermissionService(settings)


@pytest.mark.parametrize("steer", [False, True])
async def test_revoked_provider_does_not_receive_another_request(tmp_path, steer):
    settings, permissions = _setup(tmp_path, mid_turn={"mode": "steer" if steer else "queue"})
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    def factory(config):
        async def stream(messages, info):
            calls.append(config.model)
            if len(calls) == 1:
                entered.set()
                await release.wait()
                yield {0: DeltaToolCall("get_player_snapshot", "{}", tool_call_id="read")}
                return
            yield "ok"
        return FunctionModel(stream_function=stream)

    app = AgentApplication(settings, FakeSnapshotGateway(), permissions=permissions, model_factory=factory)
    cid, sink = uuid4(), Collector()

    def submit(text, provider="extra"):
        return app.submit(connection_id=cid, player_name="Alex", conversation_id=None,
                          text=text, provider_name=provider, sink=sink)

    try:
        assert submit("first").accepted
        await asyncio.wait_for(entered.wait(), 5)
        assert submit("second").reason == ("STEERED" if steer else "ACCEPTED")
        await permissions.update("Owner", "Alex", "reset", guard=lambda: True)
        assert submit("stale").reason == "MODEL_PERMISSION_DENIED"
        assert submit("new", None).reason == "ACCEPTED"
        release.set()
        await sink.wait_terminal(3, timeout=20)
        first, second, last = sink.terminals()
        assert all(isinstance(e, RunFailed) and e.code == "MODEL_PERMISSION_DENIED" for e in (first, second))
        assert isinstance(last, RunCompleted)
        assert calls == ["extra", settings.provider().model]
    finally:
        release.set()
        await app.shutdown()


async def test_request_permissions_shrink_and_grants_wait_for_next_turn(tmp_path):
    settings, permissions = _setup(tmp_path, dynamic_js={"enabled": True},
                                   workspace={"enabled": True, "root_dir": str(tmp_path / "ws")})
    world = str(uuid4())

    class Snapshots(FakeSnapshotGateway):
        async def world_identity(self, connection_id):
            return world

    views = []

    async def stream(messages, info):
        views.append(({t.name: t for t in info.function_tools}, info.instructions, str(messages)))
        if len(views) == 1:
            yield {0: DeltaToolCall("read_skill", '{"name":"dynamic-js"}', tool_call_id="guide")}
        elif len(views) in (2, 3):
            if len(views) == 2:
                await permissions.update("Owner", "Alex", "reset", guard=lambda: True)
            else:
                await permissions.update("Owner", "Alex", "set", node="mcai.script.deploy", value=True, guard=lambda: True)
                await permissions.update("Owner", "Alex", "role", role="developer", guard=lambda: True)
            yield {0: DeltaToolCall("get_player_snapshot", "{}", tool_call_id=str(len(views)))}
        else:
            yield "ok"

    app = AgentApplication(settings, Snapshots(), model_factory=lambda _: FunctionModel(stream_function=stream),
                           permissions=permissions)
    cid = uuid4()
    await app.start()
    try:
        for _ in range(2):
            sink = Collector()
            app.submit(connection_id=cid, player_name="Alex", conversation_id=None, text="查阅", sink=sink)
            await sink.wait_terminal(1)
            assert isinstance(sink.terminals()[0], RunCompleted), sink.terminals()
        start, guide, revoked, restored, new = views
        assert "run_command" in start[0] and "subscribe_js" not in start[0]
        assert "subscribe_js" in guide[0] and "put_js_deployment" not in guide[0]
        assert "ctx.repeat(n, fn)" in guide[2]
        assert "players/" not in revoked[1] and "dynamic-js" not in revoked[1]
        assert "ctx.repeat(n, fn)" not in revoked[2] and "历史指南已省略" in revoked[2]
        assert {"read_skill", "run_command", "execute_js", "read_file", "run_workspace"}.isdisjoint(revoked[0])
        assert "persistent" not in restored[1] and 'lifecycle="persistent"' in new[1]
    finally:
        await app.shutdown()


async def test_disconnect_drops_late_identity_without_blocking_new_connection(tmp_path):
    old, new = uuid4(), uuid4()
    entered, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    world = str(uuid4())

    class Snapshots(FakeSnapshotGateway):
        async def world_identity(self, connection_id):
            if connection_id == old:
                entered.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancelled.set()
                    await release.wait()
                return str(uuid4())
            return world

    app = AgentApplication(_settings(tmp_path), Snapshots())
    assert app.world_id_nowait(old) is None
    await asyncio.wait_for(entered.wait(), 5)
    close = asyncio.create_task(app.cancel_connection(old))
    try:
        await asyncio.wait_for(cancelled.wait(), 5)
        assert app.world_id_nowait(old) is None
        assert await app._resolve_world(new) == world
        release.set()
        await close
        assert app._world_ids == {new: world}
    finally:
        release.set()
        await close
        await app.shutdown()


async def test_revocation_scrubs_plan_and_listing_before_next_request(tmp_path):
    from services.agent.contracts import DynamicCodeBinding, DynamicCodeOutcome, DynamicCodeStatus

    settings, permissions = _setup(tmp_path, dynamic_js={"enabled": True},
                                   enabled_tools=["todo", "list_js_subscriptions", "get_player_snapshot"])
    seen = []

    class Scripts(DynamicCodeBinding):
        async def list_subscriptions(self, *args, **kwargs):
            return DynamicCodeOutcome(DynamicCodeStatus.EXECUTED, data={"entries": [{"key": "private-key"}]})

    async def stream(messages, info):
        seen.append(str(messages))
        if len(seen) == 1:
            yield {0: DeltaToolCall("todo", '{"action":"update","expected_revision":0,"steps":'
                                   '[{"id":"s","title":"private-plan","status":"pending"}]}',
                                   tool_call_id="plan")}
        elif len(seen) == 2:
            yield {0: DeltaToolCall("list_js_subscriptions", "{}", tool_call_id="listing")}
        elif len(seen) == 3:
            await permissions.update("Owner", "Alex", "reset", guard=lambda: True)
            yield {0: DeltaToolCall("get_player_snapshot", "{}", tool_call_id="trigger")}
        else:
            yield "ok"

    app = AgentApplication(settings, FakeSnapshotGateway(), dynamic_code=Scripts(), permissions=permissions,
                           model_factory=lambda _: FunctionModel(stream_function=stream))
    cid = uuid4()
    app._world_ids[cid] = str(uuid4())
    try:
        for _ in range(2):
            sink = Collector()
            app.submit(connection_id=cid, player_name="Alex", conversation_id=None, text="检查", sink=sink)
            await sink.wait_terminal(1)
            assert isinstance(sink.terminals()[0], RunCompleted), sink.terminals()
        assert len(seen) == 5
        assert "private-plan" in seen[2] and "private-key" in seen[2]
        for view in seen[3:]:
            assert "private-plan" not in view and "private-key" not in view
            assert "任务详情已省略" in view and "当前无权查看" in view
            assert view.count("tool_call_id='plan'") == view.count("tool_call_id='listing'") == 2
    finally:
        await app.shutdown()
