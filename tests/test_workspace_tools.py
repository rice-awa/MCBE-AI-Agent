"""工作区文件工具：开关、管理员过滤、草稿发布与路径边界。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from pydantic_ai import Tool
from pydantic_ai.exceptions import ToolFailed
from pydantic_ai.messages import ModelMessage, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.toolsets import AbstractToolset, ToolsetTool
from test_workspace_execution import binary as binary

from config.settings import Settings
from services.agent.application import AgentApplication
from services.agent.contracts import (
    DynamicCodeBinding,
    DynamicCodeOutcome,
    DynamicCodeStatus,
    PlayerSnapshotOutcome,
    SnapshotStatus,
)
from services.agent.export.service import WorkspaceExporter
from services.agent.tools import AgentDeps
from services.agent.tools.workspace import workspace_status as status_tool
from services.agent.wiki import UnavailableWikiGateway
from services.agent.workspace import WorkspaceToolsetGuard, build_workspace
from services.gateway.agent_gateway import V2SnapshotGateway

FILE_TOOL_NAMES = {
    "read_file",
    "write_file",
    "edit_file",
    "list_directory",
    "search_files",
    "find_files",
    "create_directory",
    "file_info",
}
STATUS_TOOL_NAMES = {"workspace_status"}
BASE_TOOL_NAMES = [
    "get_player_snapshot",
    "get_look_block",
    "get_inventory_snapshot",
    "find_entities",
    "run_command",
    "wiki_search",
    "wiki_get_page",
    "todo",
]


# ---------------------------------------------------------------------------
# 端到端驱动：真实 Agent + FunctionModel + 真实 FileSystem capability
# ---------------------------------------------------------------------------


WORLD_ID = str(uuid4())


class _Snapshots:
    async def world_identity(self, connection_id: UUID) -> str:
        return WORLD_ID

    async def fetch_player_snapshot(
        self, connection_id: UUID, player_name: str
    ) -> PlayerSnapshotOutcome:
        return PlayerSnapshotOutcome(
            status=SnapshotStatus.UNAVAILABLE, target=player_name
        )


class _Collector:
    def __init__(self) -> None:
        self.events: list[Any] = []
        self.condition = asyncio.Condition()
        self.terminals: list[Any] = []

    async def __call__(self, event: Any) -> None:
        async with self.condition:
            self.events.append(event)
            if type(event).__name__ in {"RunCompleted", "RunFailed"}:
                self.terminals.append(event)
            self.condition.notify_all()

    async def wait_terminal(self, timeout: float = 5.0) -> None:
        async def _wait() -> None:
            async with self.condition:
                await self.condition.wait_for(lambda: bool(self.terminals))

        await asyncio.wait_for(_wait(), timeout)


def _last_tool_return(messages: list[ModelMessage]) -> ToolReturnPart | None:
    if not messages:
        return None
    for part in reversed(getattr(messages[-1], "parts", ())):
        if isinstance(part, ToolReturnPart):
            return part
    return None


class _ToolDriver:
    """按顺序发出工具调用，并记录模型实际看到的工具与每次工具结果。"""

    def __init__(self, calls: list[tuple[str, dict[str, object]]]) -> None:
        self.calls = calls
        self.index = 0
        self.offered: list[list[str]] = []
        self.instructions: list[str] = []
        self.results: list[ToolReturnPart] = []

    async def stream(
        self, messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        self.offered.append([tool.name for tool in info.function_tools])
        self.instructions.append(info.instructions or "")
        returned = _last_tool_return(messages)
        if returned is not None:
            self.results.append(returned)
        if self.index < len(self.calls):
            name, args = self.calls[self.index]
            self.index += 1
            yield {
                0: DeltaToolCall(
                    name=name,
                    json_args=json.dumps(args, ensure_ascii=False),
                    tool_call_id=f"call-{self.index}",
                )
            }
            return
        yield "done"


def _settings(
    tmp_path: Path, *, admin: bool, workspace: bool = True
) -> Settings:
    return Settings.model_validate(
        {
            "providers": {
                "default": "main",
                "main": {
                    "protocol": "openai-chat-completions",
                    "model": "test-model",
                },
            },
            "storage": {"conversations_dir": str(tmp_path / "conversations")},
            "agent": {
                "mcp": {"enabled": False},
                "workspace": {
                    "enabled": workspace,
                    "root_dir": str(tmp_path / "ws"),
                }
            },
            "auth": {"admins": ["Alice"] if admin else []},
        }
    )


async def _run(
    tmp_path: Path,
    calls: list[tuple[str, dict[str, object]]],
    *,
    admin: bool,
    workspace: bool = True,
) -> tuple[AgentApplication, _ToolDriver]:
    driver = _ToolDriver(calls)
    app = AgentApplication(
        _settings(tmp_path, admin=admin, workspace=workspace),
        _Snapshots(),
        model_factory=lambda config: FunctionModel(
            stream_function=driver.stream, model_name=config.model
        ),
    )
    await app.start()
    collector = _Collector()
    app.submit(
        connection_id=uuid4(),
        player_name="Alice",
        conversation_id=None,
        text="开始",
        sink=collector,
    )
    await collector.wait_terminal()
    # 留出最后一个工具结果写入消息历史的窗口。
    for _ in range(50):
        if len(driver.results) >= len(calls):
            break
        await asyncio.sleep(0.01)
    return app, driver


# ---------------------------------------------------------------------------
# 端到端：开关与管理员过滤
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_disabled_workspace_offers_no_tools_and_creates_no_directory(
    tmp_path: Path,
) -> None:
    app, driver = await _run(tmp_path, [], admin=True, workspace=False)

    assert app._workspaces is None
    assert set(driver.offered[0]) == set(BASE_TOOL_NAMES)
    assert not (tmp_path / "ws").exists()
    await app.shutdown()


@pytest.mark.asyncio
async def test_admin_sees_harness_file_tools_and_status(tmp_path: Path) -> None:
    app, driver = await _run(tmp_path, [], admin=True)

    offered = set(driver.offered[0])
    assert offered == (
        set(BASE_TOOL_NAMES) | FILE_TOOL_NAMES | STATUS_TOOL_NAMES | {"read_skill"}
    )
    assert str(tmp_path / "ws") not in driver.instructions[0]
    assert (tmp_path / "ws").is_dir()
    await app.shutdown()


@pytest.mark.asyncio
async def test_non_admin_sees_no_workspace_tools(tmp_path: Path) -> None:
    app, driver = await _run(tmp_path, [], admin=False)

    assert set(driver.offered[0]) == set(BASE_TOOL_NAMES) - {"run_command"}
    # 文件工具隐藏时也不泄露工作区绝对路径。
    assert str(tmp_path / "ws") not in driver.instructions[0]
    assert app._workspaces is not None
    await app.shutdown()


# ---------------------------------------------------------------------------
# 端到端：草稿边界与 Harness 路径边界
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_harness_reads_own_draft_and_publishes_at_turn_end(tmp_path: Path) -> None:
    root = tmp_path / "ws" / WORLD_ID
    root.mkdir(parents=True)
    (root / "base.txt").write_text("before")
    app, driver = await _run(tmp_path, [
        ("write_file", {"path": "base.txt", "content": "blind"}),
        ("read_file", {"path": "base.txt"}),
        ("edit_file", {"path": "./base.txt", "old_text": "before", "new_text": "after"}),
        ("create_directory", {"path": "p"}),
        ("create_directory", {"path": "p"}),
        ("write_file", {"path": "p/a.txt", "content": "hello"}),
        ("list_directory", {"path": "p"}),
        ("read_file", {"path": "p/a.txt"}),
        ("workspace_status", {}),
    ], admin=True)
    try:
        blind, read, edit, mkdir, repeat, write, listing, own, status = driver.results
        assert blind.content == {"ok": False, "reason": "FILE_CHANGED", "path": "base.txt"}
        assert "before" in str(read.content)
        for result in (edit, mkdir, repeat, write):
            assert result.content["status"] == "draft_saved"
        assert "a.txt" in str(listing.content) and "hello" in str(own.content)
        assert status.content["entry"] == "src/main.ts" and "held" not in status.content
        assert (root / "p/a.txt").read_text() == "hello"
        assert (root / "base.txt").read_text() == "after"
    finally:
        await app.shutdown()


@pytest.mark.parametrize("disconnect", [False, True])
async def test_unpublished_group_survives_conflict_or_disconnect(tmp_path: Path, disconnect: bool) -> None:
    root = tmp_path / "ws" / WORLD_ID
    driver = _ToolDriver([("write_file", {"path": "new.ts", "content": "draft"})])
    saved = asyncio.Event()

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        if driver.index:
            saved.set()
            if disconnect:
                await asyncio.Event().wait()
            (root / "new.ts").write_text("published")
        async for part in driver.stream(messages, info):
            yield part

    app = AgentApplication(
        _settings(tmp_path, admin=True), _Snapshots(),
        model_factory=lambda config: FunctionModel(stream_function=stream, model_name=config.model),
    )
    await app.start()
    connection = uuid4()
    collector = _Collector()
    try:
        app.submit(connection_id=connection, player_name="Alice", conversation_id=None,
                   text="开发", sink=collector)
        await asyncio.wait_for(saved.wait(), 5)
        if disconnect:
            await app.cancel_connection(connection)
            assert not (root / "new.ts").exists()
        else:
            await collector.wait_terminal()
            assert collector.terminals[0].code == "FILE_CHANGED"
            assert "new.ts" in collector.terminals[0].message
            assert (root / "new.ts").read_text() == "published"
        recovery, = (root.parent / ".drafts" / WORLD_ID).glob("*/new.ts")
        assert recovery.read_text() == "draft"
    finally:
        await app.shutdown()


@pytest.mark.asyncio
async def test_disconnect_cancels_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = asyncio.Event()

    async def blocked(self: WorkspaceExporter, **kwargs: Any) -> None:
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(WorkspaceExporter, "_build_export", blocked)
    settings = _settings(tmp_path, admin=True)
    settings.agent.workspace.export.enabled = True
    settings.agent.workspace.export.output_dir = tmp_path / "exports"
    settings.agent.dynamic_js.audit_file = tmp_path / "audit.jsonl"
    driver = _ToolDriver([("export_workspace", {})])
    app = AgentApplication(
        settings, _Snapshots(),
        model_factory=lambda config: FunctionModel(
            stream_function=driver.stream, model_name=config.model
        ),
    )
    await app.start()
    try:
        assert app._workspaces
        binding = await app._workspaces.bind(WORLD_ID)
        assert binding and binding.exporter
        entry = binding.exporter.root / "src/main.ts"
        entry.parent.mkdir(exist_ok=True)
        entry.write_text("console.warn(1);")
        connection = uuid4()
        app.submit(connection_id=connection, player_name="Alice", conversation_id=None,
                   text="导出", sink=_Collector())
        await asyncio.wait_for(entered.wait(), timeout=10)
        await app.cancel_connection(connection)
        assert not list(binding.exporter.output_root.glob("*"))
    finally:
        await app.shutdown()


@pytest.mark.asyncio
async def test_path_escape_is_rejected_by_harness(tmp_path: Path) -> None:
    app, driver = await _run(
        tmp_path,
        [
            ("write_file", {"path": "../escape.txt", "content": "x"}),
        ],
        admin=True,
    )

    escaped = driver.results[-1]
    assert escaped.outcome in {"failed", "retried"}
    assert "outside root_dir" in str(escaped.content)
    assert not (tmp_path / "ws" / "escape.txt").exists()
    await app.shutdown()


# ---------------------------------------------------------------------------
# 工具 schema 与直接调用
# ---------------------------------------------------------------------------


def _deps(
    *, admin: bool = True, player: str = "Alice"
) -> Any:
    class _UnusedWorld:
        async def fetch_look_block(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("not used")

        async def fetch_inventory(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("not used")

        async def find_entities(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("not used")

        async def run_command(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("not used")

    return SimpleNamespace(
        deps=AgentDeps(
            connection_id=uuid4(),
            player_name=player,
            snapshots=DynamicCodeBinding(),
            world=_UnusedWorld(),
            wiki=UnavailableWikiGateway(),
            capabilities=lambda: frozenset({"mcai.workspace", "mcai.workspace.export", "mcai.script"}) if admin else frozenset(),
        )
    )


async def test_status_requires_authorized_workspace() -> None:
    schema = Tool(status_tool).function_schema.json_schema
    assert schema["properties"]["entry"]["type"] == "string"
    assert "entry" not in schema.get("required", [])
    assert (await status_tool(_deps()))["status"] == "unavailable"
    assert (await status_tool(_deps(admin=False), entry="game.ts"))["status"] == "rejected"


async def test_status_compares_only_matching_world_artifacts_without_publishing(
    tmp_path: Path, binary: Path,
) -> None:
    settings = _settings(tmp_path, admin=True)
    settings.agent.workspace.export.esbuild_path = str(binary)
    runtime = build_workspace(settings)
    assert runtime is not None
    runtime.ensure_root()
    ctx = _deps()
    deps = ctx.deps
    deps.workspace_runtime = runtime
    deps.workspace_draft = draft = runtime.new_draft(allows=lambda *nodes: True)
    deps.conversation_id = "game-chat"
    deps.dynamic_js = AsyncMock()
    query = deps.dynamic_js.list_deployments
    entry = "src/game.ts"
    await draft.write_bytes(entry, b'console.log("PRIVATE_SOURCE");')

    original = await status_tool(ctx)
    assert original["entry"] == runtime.entry and "compile_hash" not in original
    local = await status_tool(ctx, entry="./src/game.ts")
    assert local["entry"] == entry and local["preflight_status"] == "succeeded", local
    assert local["list_status"] == "disabled" and local["source_changed"] is None
    query.assert_not_awaited()

    deps.workspace_list_allowed = True
    row = {"kind": "workspace", "entry": entry, "deployment_id": "game", "version": 3,
           "compile_hash": local["compile_hash"], "status": "ready", "runtime_status": "running"}
    rows = [
        {**row, "code": "PRIVATE_SOURCE", "runtime": {"instance_id": "PRIVATE_INSTANCE"}},
        {**row, "entry": "src/other.ts"}, {**row, "kind": "event"},
        {"kind": "workspace", "deployment_id": "legacy", "version": 1},
    ]
    query.return_value = DynamicCodeOutcome(
        DynamicCodeStatus.EXECUTED, data={"deployments": rows, "errors": ["PRIVATE_ERROR"]},
    )
    await draft.write_bytes(entry, b'// comment\nconsole.log("PRIVATE_SOURCE");')
    same = await status_tool(ctx, entry=entry)
    query.assert_awaited_once_with(deps.connection_id, "Alice", conversation_id="game-chat")
    assert same["source_changed"] is False and same["comparison"] == "compile_hash"
    assert same["deployments"] == [{
        "entry": entry, "deployment_id": "game", "version": 3, "compile_hash": local["compile_hash"],
        "status": "ready", "runtime_status": "running", "source_changed": False,
    }]
    assert "PRIVATE" not in str(same) and str(tmp_path) not in str(same)

    await draft.write_bytes(entry, b'console.log("changed");')
    rows.append({"kind": "workspace", "deployment_id": "older", "entry": entry, "version": 1})
    changed = await status_tool(ctx, entry=entry)
    assert [item["source_changed"] for item in changed["deployments"]] == [True, None]
    assert changed["source_changed"] is None
    assert draft.pending and not (runtime.root / entry).exists()

    query.return_value = DynamicCodeOutcome(
        DynamicCodeStatus.UNKNOWN, reason="TIMEOUT", message="PRIVATE_ERROR",
    )
    failed = await status_tool(ctx, entry=entry)
    assert failed["list_status"] == "unknown" and failed["reason"] == "TIMEOUT"
    assert failed["source_changed"] is None and "PRIVATE_ERROR" not in str(failed)
    query.reset_mock()
    invalid = await status_tool(ctx, entry=str(tmp_path / "private.ts"))
    assert invalid["reason"] == "INVALID_ENTRY" and invalid["source_changed"] is None
    assert str(tmp_path) not in str(invalid)
    query.assert_not_awaited()


class _EchoToolset(AbstractToolset[AgentDeps]):
    """最小透传工具集；``call_tool`` 只回显，测试草稿边界。"""

    @property
    def id(self) -> str | None:
        return "echo"

    async def get_tools(
        self, ctx: Any
    ) -> dict[str, ToolsetTool[AgentDeps]]:
        return {}

    async def call_tool(
        self,
        name: str,
        tool_args: dict[str, Any],
        ctx: Any,
        tool: ToolsetTool[AgentDeps],
    ) -> Any:
        return (name, tool_args)


@pytest.mark.asyncio
async def test_guard_rejects_workspace_tools_for_non_admin() -> None:
    guard = WorkspaceToolsetGuard(wrapped=_EchoToolset())
    ctx = _deps(admin=False)

    for name in FILE_TOOL_NAMES:
        with pytest.raises(ToolFailed):
            await guard.call_tool(name, {}, ctx, None)


@pytest.mark.asyncio
async def test_world_workspace_isolation_and_reconnect(tmp_path: Path) -> None:
    first, second, reconnect, unknown = (uuid4() for _ in range(4))
    a, b = str(uuid4()), str(uuid4())
    ids = {first: a, second: b, reconnect: a}
    queries: list[UUID] = []

    class Bridge:
        async def request(
            self, connection_id: UUID, method: str, params: dict[str, Any]
        ) -> dict[str, Any]:
            assert method == "get_world_identity"
            queries.append(connection_id)
            return {"result": {"ok": True, "world_id": ids.get(connection_id, "../default")}}

    settings = _settings(tmp_path, admin=True)
    export = settings.agent.workspace.export
    export.enabled = True
    export.output_dir = tmp_path / "exports"
    settings.agent.dynamic_js.audit_file = tmp_path / "audit.jsonl"
    legacy = tmp_path / "ws" / "default" / "src" / "main.ts"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("legacy")
    driver = _ToolDriver([])
    app = AgentApplication(
        settings, V2SnapshotGateway(Bridge()),
        model_factory=lambda config: FunctionModel(
            stream_function=driver.stream, model_name=config.model
        ),
    )
    await app.start()

    async def turn(connection: UUID, content: str | None = None) -> _ToolDriver:
        nonlocal driver
        driver = _ToolDriver([
            ("write_file", {"path": "src/main.ts", "content": content}),
            ("workspace_status", {}),
        ] if content else [])
        collector = _Collector()
        app.submit(connection_id=connection, player_name="Alice", conversation_id=None,
                   text="开始", sink=collector)
        await collector.wait_terminal()
        assert type(collector.terminals[0]).__name__ == "RunCompleted"
        return driver

    try:
        manager = app._workspaces
        assert manager
        chat = await turn(unknown)
        assert not set(chat.offered[0]) & (FILE_TOOL_NAMES | STATUS_TOOL_NAMES | {"export_workspace"})
        assert str(tmp_path / "ws") not in chat.instructions[0]
        for connection, world, source in [(first, a, "console.warn(1);"), (second, b, "console.warn(2);")]:
            written = await turn(connection, source)
            assert written.results[0].outcome == "success"
            assert written.results[-1].content["world_id"] == world
            assert all(str(tmp_path / "ws") not in text for text in written.instructions)
            binding = manager.current(world)
            assert binding and binding.exporter
            assert binding.exporter.output_root == tmp_path / "exports" / "default" / world
            assert binding.exporter.output_root.parent.is_dir()
            assert not binding.exporter.output_root.exists()
            assert binding.exporter.root == tmp_path / "ws" / world
            outcome = await binding.exporter.export(
                connection_id=connection, player_name="Alice", allows=lambda *nodes: True, mode="dev",
            )
            assert outcome.ok and outcome.export_dir
            artifact = Path(outcome.export_dir)
            assert artifact.parent == binding.exporter.output_root
            assert next(artifact.glob("payload/*/scripts/src/main.ts")).read_text() == source
        left, right = manager.current(a), manager.current(b)
        assert left and right
        await app.cancel_connection(first)
        assert manager.current(a) is None
        assert manager.current(b) is right
        await turn(reconnect)
        await turn(reconnect)
        assert queries.count(reconnect) == 1
        assert (tmp_path / "ws" / a / "src/main.ts").read_text() == "console.warn(1);"
        assert (tmp_path / "ws" / b / "src/main.ts").read_text() == "console.warn(2);"
        assert legacy.read_text() == "legacy"
        assert await manager.bind("../default") is None
        alias = str(uuid4())
        (tmp_path / "ws" / alias).symlink_to(tmp_path / "ws" / a, target_is_directory=True)
        assert await manager.bind(alias) is None
        shared = str(uuid4())
        one, two = await asyncio.gather(manager.bind(shared), manager.bind(shared))
        assert one and one is two
    finally:
        await app.shutdown()


@pytest.mark.asyncio
async def test_world_identity_failure_keeps_chat_and_retries_next_round(tmp_path: Path) -> None:
    from structlog.testing import capture_logs

    world = str(uuid4())
    attempts: list[UUID] = []
    outcomes = [
        {"result": {"ok": False, "reason": "WORLD_ID_UNAVAILABLE", "stage": "readback_mismatch"}},
        {"result": {"ok": True, "world_id": world, "source": "created"}},
    ]

    class Bridge:
        async def request(
            self, connection_id: UUID, method: str, params: dict[str, Any]
        ) -> dict[str, Any]:
            assert method == "get_world_identity"
            attempts.append(connection_id)
            return outcomes[min(len(attempts) - 1, len(outcomes) - 1)]

    settings = _settings(tmp_path, admin=True)
    driver = _ToolDriver([])
    app = AgentApplication(
        settings, V2SnapshotGateway(Bridge()),
        model_factory=lambda config: FunctionModel(
            stream_function=driver.stream, model_name=config.model
        ),
    )
    await app.start()
    connection = uuid4()
    try:
        for _ in range(2):
            driver = _ToolDriver([])
            collector = _Collector()
            with capture_logs() as logs:
                app.submit(connection_id=connection, player_name="Alice",
                           conversation_id=None, text="开始", sink=collector)
                await collector.wait_terminal()
            assert type(collector.terminals[0]).__name__ == "RunCompleted"
            assert not driver.results
            offered = set(driver.offered[0])
            if len(attempts) == 1:
                assert not offered & (FILE_TOOL_NAMES | STATUS_TOOL_NAMES)
                assert not (tmp_path / "ws" / "default").exists()
                assert any(log["event"] == "world_identity_unavailable" for log in logs)
            else:
                assert offered >= STATUS_TOOL_NAMES
                bound = [log for log in logs if log["event"] == "workspace_bound"]
                assert bound and bound[0]["world_id"] == world
                assert (tmp_path / "ws" / world / "src").is_dir()
        assert attempts == [connection, connection]
    finally:
        await app.shutdown()


@pytest.mark.asyncio
async def test_world_identity_is_resolved_again_after_disconnect(tmp_path: Path) -> None:
    world = str(uuid4())
    queries: list[UUID] = []

    class Bridge:
        async def request(
            self, connection_id: UUID, method: str, params: dict[str, Any]
        ) -> dict[str, Any]:
            assert method == "get_world_identity"
            queries.append(connection_id)
            return {"result": {"ok": True, "world_id": world, "source": "existing"}}

    settings = _settings(tmp_path, admin=True)
    driver = _ToolDriver([])
    app = AgentApplication(
        settings, V2SnapshotGateway(Bridge()),
        model_factory=lambda config: FunctionModel(
            stream_function=driver.stream, model_name=config.model
        ),
    )
    await app.start()
    connection = uuid4()
    reconnect = uuid4()
    try:
        for active in (connection, reconnect):
            collector = _Collector()
            app.submit(connection_id=active, player_name="Alice",
                       conversation_id=None, text="开始", sink=collector)
            await collector.wait_terminal()
            assert type(collector.terminals[0]).__name__ == "RunCompleted"
            if active == connection:
                await app.cancel_connection(connection)
        assert queries == [connection, reconnect]
    finally:
        await app.shutdown()


async def test_failed_harness_read_does_not_allow_overwrite(tmp_path: Path) -> None:
    target = tmp_path / "ws" / WORLD_ID / "base.txt"
    target.parent.mkdir(parents=True)
    target.write_text("unseen")
    app, driver = await _run(tmp_path, [
        ("read_file", {"path": "base.txt", "offset": 999999}),
        ("write_file", {"path": "base.txt", "content": "overwrite"}),
    ], admin=True)
    try:
        assert driver.results[-1].content == {"ok": False, "reason": "FILE_CHANGED", "path": "base.txt"}
        assert target.read_text() == "unseen"
    finally:
        await app.shutdown()


@pytest.mark.parametrize("node", ["mcai.workspace", "mcai.workspace.export"])
async def test_revoke_before_old_export_call_retains_turn_draft(tmp_path: Path, node: str) -> None:
    settings = _settings(tmp_path, admin=False)
    settings.auth.admins = ["Owner"]
    settings.permissions.file = str(tmp_path / "permissions.json")
    settings.agent.workspace.export.enabled = True
    settings.agent.workspace.export.output_dir = tmp_path / "exports"
    settings.agent.dynamic_js.audit_file = tmp_path / "audit.jsonl"
    policy = settings.permissions.path
    policy.write_text('{"users":{"Alice":{"role":"developer"}}}')
    driver = _ToolDriver([
        ("write_file", {"path": "demo.ts", "content": "console.log(1)"}),
        ("export_workspace", {"entry": "demo.ts"}),
    ])

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        if driver.index == 1:
            # 工具定义已经发给模型，调用返回前收回权限。
            policy.write_text(json.dumps({"users": {"Alice": {
                "role": "developer", "permissions": {node: False},
            }}}))
            await app._permissions.reload("Owner", guard=lambda: True)
        async for part in driver.stream(messages, info):
            yield part

    app = AgentApplication(
        settings, _Snapshots(),
        model_factory=lambda config: FunctionModel(stream_function=stream, model_name=config.model),
    )
    await app.start()
    collector = _Collector()
    try:
        app.submit(connection_id=uuid4(), player_name="Alice", conversation_id=None,
                   text="开发", sink=collector)
        await collector.wait_terminal(15)
        root = tmp_path / "ws" / WORLD_ID
        assert "export_workspace" in driver.offered[1]
        assert "export_workspace" not in driver.offered[2]
        if node == "mcai.workspace":
            assert not FILE_TOOL_NAMES.intersection(driver.offered[2])
        assert str(root) not in driver.instructions[2]
        assert collector.terminals[0].code == "FORBIDDEN"
        recovery, = (root.parent / ".drafts" / WORLD_ID).glob("*/demo.ts")
        assert recovery.parent.name in collector.terminals[0].message
        assert recovery.read_text() == "console.log(1)" and not (root / "demo.ts").exists()
        assert not list((tmp_path / "exports").rglob("export_meta.json"))
    finally:
        await app.shutdown()
