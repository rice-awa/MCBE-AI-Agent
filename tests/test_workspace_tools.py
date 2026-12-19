"""工作区文件工具与写锁工具：开关、管理员过滤、写锁门禁与路径边界。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic_ai import Tool
from pydantic_ai.exceptions import ToolFailed
from pydantic_ai.messages import ModelMessage, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.toolsets import AbstractToolset, ToolsetTool

from config.settings import Settings
from services.agent.application import AgentApplication
from services.agent.contracts import (
    DynamicCodeBinding,
    PlayerSnapshotOutcome,
    SnapshotStatus,
)
from services.agent.export.service import WorkspaceExporter
from services.agent.tools import AgentDeps
from services.agent.tools.workspace import (
    workspace_lock as lock_tool,
)
from services.agent.tools.workspace import (
    workspace_status as status_tool,
)
from services.agent.tools.workspace import (
    workspace_unlock as unlock_tool,
)
from services.agent.wiki import UnavailableWikiGateway
from services.agent.workspace import WorkspaceToolsetGuard
from services.agent.workspace_lock import WorkspaceLock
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
LOCK_TOOL_NAMES = {"workspace_lock", "workspace_unlock", "workspace_status"}
# 按需加载 Skill 正文的常开工具。
SKILL_TOOL_NAMES = {"read_skill"}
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
                    "lock_lease_seconds": 300,
                }
            },
            "dev_mode": admin,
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
    assert set(driver.offered[0]) == set(BASE_TOOL_NAMES) | SKILL_TOOL_NAMES
    assert not (tmp_path / "ws").exists()
    await app.shutdown()


@pytest.mark.asyncio
async def test_admin_sees_harness_file_tools_and_lock_tools(tmp_path: Path) -> None:
    app, driver = await _run(tmp_path, [], admin=True)

    offered = set(driver.offered[0])
    assert offered == (
        set(BASE_TOOL_NAMES) | FILE_TOOL_NAMES | LOCK_TOOL_NAMES | SKILL_TOOL_NAMES
    )
    assert str(tmp_path / "ws" / WORLD_ID) in driver.instructions[0]
    assert (tmp_path / "ws").is_dir()
    await app.shutdown()


@pytest.mark.asyncio
async def test_non_admin_sees_no_workspace_tools(tmp_path: Path) -> None:
    app, driver = await _run(tmp_path, [], admin=False)

    assert set(driver.offered[0]) == set(BASE_TOOL_NAMES) | SKILL_TOOL_NAMES
    # 文件工具隐藏时也不泄露工作区绝对路径。
    assert str(tmp_path / "ws") not in driver.instructions[0]
    assert app._workspaces is not None
    await app.shutdown()


# ---------------------------------------------------------------------------
# 端到端：写锁门禁与 Harness 路径边界
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_write_without_lock_is_rejected_but_read_is_allowed(
    tmp_path: Path,
) -> None:
    app, driver = await _run(
        tmp_path,
        [
            ("write_file", {"path": "a.txt", "content": "hi"}),
            ("list_directory", {"path": "."}),
        ],
        admin=True,
    )

    write, listing = driver.results[0], driver.results[1]
    assert write.outcome == "failed"
    assert "workspace_lock" in str(write.content)
    assert listing.outcome == "success"
    assert not (tmp_path / "ws" / WORLD_ID / "a.txt").exists()
    await app.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["other", "expired", "replaced"])
async def test_real_files_require_current_request_lease(tmp_path: Path, case: str) -> None:
    driver = _ToolDriver([
        ("workspace_lock", {}),
        ("read_file", {"path": "base.txt"}),
        ("write_file", {"path": "new.txt", "content": "added"}),
        ("edit_file", {"path": "base.txt", "old_text": "before", "new_text": "after"}),
        ("create_directory", {"path": "added"}),
        ("workspace_status", {}),
        ("workspace_unlock", {}),
    ])
    now = 0.0

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        nonlocal now
        if driver.index == 1 and case != "other":
            now += lock.lease_seconds
            if case == "replaced":
                assert (await lock.acquire("Alice", request_id="another")).acquired
        async for event in driver.stream(messages, info):
            yield event

    app = AgentApplication(
        _settings(tmp_path, admin=True), _Snapshots(),
        model_factory=lambda config: FunctionModel(stream_function=stream, model_name=config.model),
    )
    await app.start()
    try:
        assert app._workspaces
        binding = await app._workspaces.bind(WORLD_ID)
        assert binding
        lock = binding.runtime.lock
        lock._clock = lambda: now
        root = tmp_path / "ws" / WORLD_ID
        (root / "base.txt").write_text("before")
        if case == "other":
            other = _deps(lock=lock)
            other.deps.request_id = "another"
            assert (await lock_tool(other))["ok"]
        collector = _Collector()
        app.submit(connection_id=uuid4(), player_name="Alice", conversation_id=None,
                   text="开始", sink=collector)
        await collector.wait_terminal()
        acquire, read, write, edit, mkdir, status, unlock = driver.results
        assert acquire.content["ok"] == (case != "other")
        assert read.outcome == "success"
        for result in (write, edit, mkdir):
            assert result.outcome == "failed" and "workspace_lock" in str(result.content)
        assert not (root / "new.txt").exists() and not (root / "added").exists()
        assert (root / "base.txt").read_text() == "before"
        assert status.content["mine"] is False
        assert unlock.content["status"] == "not_held"
        if case != "expired":
            assert "Alice" in unlock.content["message"]
            assert (await lock.status()).request_id == "another"
    finally:
        await app.shutdown()


@pytest.mark.asyncio
async def test_disconnect_releases_automatic_export_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = asyncio.Event()

    async def blocked(self: WorkspaceExporter, **kwargs: Any) -> None:
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(WorkspaceExporter, "_export_locked", blocked)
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
        assert (await binding.runtime.lock.status()).holder == "Alice"
        await app.cancel_connection(connection)
        assert not (await binding.runtime.lock.status()).held
        assert not list(binding.exporter.output_root.glob("*"))
    finally:
        await app.shutdown()


@pytest.mark.asyncio
async def test_lock_then_write_succeeds_and_unlock_releases(tmp_path: Path) -> None:
    app, driver = await _run(
        tmp_path,
        [
            ("workspace_lock", {}),
            ("write_file", {"path": "a.txt", "content": "hi"}),
            ("workspace_unlock", {}),
        ],
        admin=True,
    )

    acquired, written, released = driver.results
    assert acquired.outcome == "success"
    assert isinstance(acquired.content, dict)
    assert acquired.content["ok"] is True
    assert acquired.content["holder"] == "Alice"
    assert written.outcome == "success"
    assert released.outcome == "success"

    target = tmp_path / "ws" / WORLD_ID / "a.txt"
    assert target.read_text(encoding="utf-8") == "hi"
    assert app._workspaces is not None
    binding = app._workspaces.current(WORLD_ID)
    assert binding is not None
    assert (await binding.runtime.lock.status()).held is False
    await app.shutdown()


@pytest.mark.asyncio
async def test_path_escape_is_rejected_by_harness(tmp_path: Path) -> None:
    app, driver = await _run(
        tmp_path,
        [
            ("workspace_lock", {}),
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
    *, admin: bool = True, lock: WorkspaceLock | None = None, player: str = "Alice"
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
            is_admin=admin,
            workspace_lock=lock,
        )
    )


def test_lock_tool_schemas_have_no_arguments() -> None:
    for func in (lock_tool, unlock_tool, status_tool):
        schema = Tool(func).function_schema.json_schema
        assert schema["properties"] == {}
        assert schema.get("required", []) == []


@pytest.mark.asyncio
async def test_lock_tools_report_unavailable_and_non_admin() -> None:
    unavailable = await lock_tool(_deps(lock=None))
    rejected = await lock_tool(_deps(admin=False, lock=WorkspaceLock(300)))

    assert unavailable["ok"] is False
    assert unavailable["status"] == "unavailable"
    assert rejected["ok"] is False
    assert rejected["status"] == "rejected"


@pytest.mark.asyncio
async def test_lock_tools_report_busy_status_without_force_release() -> None:
    lock = WorkspaceLock(300)
    await lock.acquire("Bob")

    busy = await lock_tool(_deps(lock=lock))
    assert busy["ok"] is False
    assert busy["status"] == "busy"
    assert busy["holder"] == "Bob"

    status = await status_tool(_deps(lock=lock))
    assert status["ok"] is True
    assert status["held"] is True
    assert status["holder"] == "Bob"
    assert status["mine"] is False

    released = await unlock_tool(_deps(lock=lock))
    assert released["ok"] is True
    assert released["status"] == "not_held"
    assert (await lock.status()).holder == "Bob"


class _EchoToolset(AbstractToolset[AgentDeps]):
    """最小透传工具集；``call_tool`` 只回显，测试写锁门禁。"""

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
async def test_guard_rejects_write_without_lock_and_allows_read() -> None:
    lock = WorkspaceLock(300)
    guard = WorkspaceToolsetGuard(wrapped=_EchoToolset(), lock=lock)
    ctx = _deps(lock=lock)

    with pytest.raises(ToolFailed, match="workspace_lock"):
        await guard.call_tool("write_file", {}, ctx, None)
    with pytest.raises(ToolFailed, match="workspace_lock"):
        await guard.call_tool("create_directory", {}, ctx, None)

    assert await guard.call_tool("read_file", {"path": "x"}, ctx, None) == (
        "read_file",
        {"path": "x"},
    )

    acquired = await lock.acquire("Alice", request_id="a")
    ctx.deps.workspace_lease_token = acquired.state.lease_token
    with pytest.raises(ToolFailed, match="workspace_lock"):
        await guard.call_tool("write_file", {}, ctx, None)
    ctx.deps.request_id = "a"
    assert await guard.call_tool("write_file", {}, ctx, None) == ("write_file", {})


@pytest.mark.asyncio
async def test_guard_rejects_workspace_tools_for_non_admin() -> None:
    guard = WorkspaceToolsetGuard(wrapped=_EchoToolset(), lock=WorkspaceLock(300))
    ctx = _deps(admin=False, lock=WorkspaceLock(300))

    for name in ("read_file", "workspace_lock"):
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
            ("workspace_lock", {}),
            ("write_file", {"path": "src/main.ts", "content": content}),
            ("workspace_unlock", {}),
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
        assert not set(chat.offered[0]) & (FILE_TOOL_NAMES | LOCK_TOOL_NAMES | {"export_workspace"})
        assert str(tmp_path / "ws") not in chat.instructions[0]
        for connection, world, source in [(first, a, "console.warn(1);"), (second, b, "console.warn(2);")]:
            written = await turn(connection, source)
            assert written.results[1].outcome == "success"
            assert written.results[-1].content["world_id"] == world
            assert str(tmp_path / "ws" / world) in written.instructions[0]
            binding = manager.current(world)
            assert binding and binding.exporter
            assert binding.exporter.output_root == tmp_path / "exports" / "default" / world
            assert binding.exporter.output_root.parent.is_dir()
            assert not binding.exporter.output_root.exists()
            assert binding.exporter.root == tmp_path / "ws" / world
            outcome = await binding.exporter.export(
                connection_id=connection, player_name="Alice", is_admin=True, mode="dev",
            )
            assert outcome.ok and outcome.export_dir
            artifact = Path(outcome.export_dir)
            assert artifact.parent == binding.exporter.output_root
            assert next(artifact.glob("payload/*/scripts/src/main.ts")).read_text() == source
        left, right = manager.current(a), manager.current(b)
        assert left and right
        assert (await left.runtime.lock.acquire("Alice")).acquired
        assert (await right.runtime.lock.acquire("Alice")).acquired
        await app.cancel_connection(first)
        assert manager.current(a) is None
        assert (await right.runtime.lock.status()).holder == "Alice"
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
                assert not offered & (FILE_TOOL_NAMES | LOCK_TOOL_NAMES)
                assert not (tmp_path / "ws" / "default").exists()
                assert any(log["event"] == "world_identity_unavailable" for log in logs)
            else:
                assert offered >= LOCK_TOOL_NAMES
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
