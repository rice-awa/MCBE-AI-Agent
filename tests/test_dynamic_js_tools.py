"""动态 JS 工具的 schema、身份绑定与结果形状。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from pydantic_ai import Agent, Tool
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from config.settings import AgentConfig
from services.agent.contracts import (
    DeploymentTarget,
    DynamicCodeBinding,
    DynamicCodeOutcome,
    DynamicCodeStatus,
)
from services.agent.tools import (
    AgentDeps,
    ToolFunc,
    ToolManager,
    delete_js_deployment,
    disable_js_deployment,
    execute_js,
    export_workspace,
    list_js_deployments,
    list_js_subscriptions,
    put_js_deployment,
    run_workspace,
    subscribe_js,
    unsubscribe_js,
)
from services.agent.wiki import UnavailableWikiGateway

ROOT = Path(__file__).resolve().parents[1]
GUARDS_FILE = (
    ROOT
    / "MCBE-AI-Agent-addon/scripts/bridge/capabilities/eval/guards.rules.json"
)


class FakeDynamicCode:
    def __init__(self, outcome: DynamicCodeOutcome | None = None) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.outcome = outcome or DynamicCodeOutcome(
            status=DynamicCodeStatus.EXECUTED,
            value_preview="3",
            value_type="number",
        )

    async def execute(
        self, connection_id: UUID, player_name: str, *, code: str, mode: str,
        deployment_id: str | None = None, turn_id: str = "", execution_id: str = "", command_allowed: bool = True,
    ) -> DynamicCodeOutcome:
        self.calls.append(
            (
                "execute",
                {
                    "connection_id": connection_id,
                    "player_name": player_name,
                    "code": code,
                    "mode": mode,
                },
            )
        )
        return self.outcome

    async def subscribe(
        self,
        connection_id: UUID,
        player_name: str,
        *,
        key: str,
        signal: str,
        code: str,
        temporary: bool = False,
        request_id: str = "",
    ) -> DynamicCodeOutcome:
        self.calls.append(
            (
                "subscribe",
                {
                    "connection_id": connection_id,
                    "player_name": player_name,
                    "key": key,
                    "signal": signal,
                    "code": code,
                    "temporary": temporary,
                    "request_id": request_id,
                },
            )
        )
        return self.outcome

    async def cleanup(self, player_name: str, request_id: str) -> DynamicCodeOutcome:
        return self.outcome

    async def put_deployment(self, connection_id: UUID, player_name: str, *, deployment_id: str, signal: str = "", code: str, kind: str = "event") -> DynamicCodeOutcome:
        self.calls.append(("put", {"deployment_id": deployment_id, "code": code, "kind": kind}))
        return self.outcome

    async def put_workspace_deployment(self, connection_id: UUID, player_name: str, *, deployment_id: str, code: str, request_id: str = "", execution_id: str = "") -> DynamicCodeOutcome:
        self.calls.append(("put_workspace", {"deployment_id": deployment_id, "code": code}))
        return self.outcome

    async def list_deployments(self, connection_id: UUID, player_name: str, *, conversation_id: str = "") -> DynamicCodeOutcome:
        return self.outcome

    async def disable_deployment(
        self, connection_id: UUID, player_name: str, *, deployment_id: str,
        target: DeploymentTarget = "world",
    ) -> DynamicCodeOutcome:
        self.calls.append(("disable", {"target": target, "player": player_name, "deployment_id": deployment_id}))
        return self.outcome

    async def delete_deployment(
        self, connection_id: UUID, player_name: str, *, deployment_id: str,
        target: DeploymentTarget = "world",
    ) -> DynamicCodeOutcome:
        self.calls.append(("delete", {"target": target, "player": player_name, "deployment_id": deployment_id}))
        return self.outcome

    async def unsubscribe(
        self, connection_id: UUID, player_name: str, *, key: str
    ) -> DynamicCodeOutcome:
        self.calls.append(
            (
                "unsubscribe",
                {
                    "connection_id": connection_id,
                    "player_name": player_name,
                    "key": key,
                },
            )
        )
        return self.outcome

    async def list_subscriptions(
        self, connection_id: UUID, player_name: str, *, conversation_id: str = ""
    ) -> DynamicCodeOutcome:
        self.calls.append(
            (
                "list_subscriptions",
                {
                    "connection_id": connection_id,
                    "player_name": player_name,
                },
            )
        )
        return self.outcome


class _UnusedWorld:
    async def fetch_look_block(self, *args, **kwargs):  # pragma: no cover
        raise AssertionError("not used")

    async def fetch_inventory(self, *args, **kwargs):  # pragma: no cover
        raise AssertionError("not used")

    async def find_entities(self, *args, **kwargs):  # pragma: no cover
        raise AssertionError("not used")

    async def run_command(self, *args, **kwargs):  # pragma: no cover
        raise AssertionError("not used")


def make_ctx(gateway: FakeDynamicCode) -> SimpleNamespace:
    deps = AgentDeps(
        connection_id=uuid4(),
        player_name="Alex",
        capabilities=lambda: frozenset({"mcai.script", "mcai.script.deploy"}),
        snapshots=DynamicCodeBinding(),  # not reached by these tools
        world=_UnusedWorld(),
        wiki=UnavailableWikiGateway(),
        dynamic_js=gateway,
    )
    return SimpleNamespace(deps=deps)


@pytest.mark.asyncio
async def test_only_explicit_gameplay_can_persist_event_recording() -> None:
    schema = Tool(put_js_deployment).function_schema.json_schema
    assert "purpose" in schema["required"]
    description = schema["properties"]["deployment_id"]["description"]
    assert "[A-Za-z0-9_-]{1,128}" in description and "fireworks-1" in description
    gateway = FakeDynamicCode(DynamicCodeOutcome(status=DynamicCodeStatus.EXECUTED))
    ctx = make_ctx(gateway)
    code = 'world.setDynamicProperty("last", system.currentTick);'
    args = (ctx, "probe-spawn", "world.afterEvents.entitySpawn", code)
    rejected = await put_js_deployment(*args, purpose="diagnostic")
    assert rejected["reason"] == "TEMPORARY_ONLY" and not gateway.calls
    assert (await put_js_deployment(*args, purpose="gameplay"))["ok"]
    assert gateway.calls == [("put", {"deployment_id": "probe-spawn", "code": code, "kind": "event"})]


def test_tool_names_match_functions() -> None:
    assert execute_js.__name__ == "execute_js"
    assert subscribe_js.__name__ == "subscribe_js"
    assert unsubscribe_js.__name__ == "unsubscribe_js"
    assert list_js_subscriptions.__name__ == "list_js_subscriptions"


def test_execute_schema_has_no_identity_or_grant_parameters() -> None:
    schema = Tool(execute_js).function_schema.json_schema

    assert set(schema["properties"]) == {"code", "mode", "deployment_id"}
    assert schema["required"] == ["code"]
    assert schema["properties"]["mode"]["default"] == "function"


@pytest.mark.parametrize("function", [run_workspace, export_workspace])
def test_workspace_entry_can_be_omitted_but_not_null(function: ToolFunc) -> None:
    schema = Tool(function).function_schema
    with pytest.raises(ValidationError, match="entry"):
        schema.validator.validate_json('{"entry":null}')
    assert schema.validator.validate_json("{}").get("entry") is None
    assert schema.validator.validate_json('{"entry":"players/a.ts"}')["entry"] == "players/a.ts"
    entry = schema.json_schema["properties"]["entry"]
    assert entry["type"] == "string" and "default" not in entry


async def test_model_sees_workspace_gameplay_routing(tmp_path: Path) -> None:
    manager = _manager(
        dynamic_js={"enabled": True, "audit_file": tmp_path / "audit.jsonl"},
        workspace={"enabled": True, "export": {"enabled": True}},
    )

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        docs = {tool.name: tool.description or "" for tool in info.function_tools}
        assert "一次性" in docs["execute_js"] and "不传 deployment_id" in docs["execute_js"]
        assert "本轮结束自动清理" in docs["subscribe_js"]
        for name in ("execute_js", "subscribe_js"):
            assert "put_js_deployment" not in docs[name]
        for name in ("execute_js", "put_js_deployment"):
            assert "优先写入工作区" in docs[name] and "独立试玩" in docs[name]
        run = docs["run_workspace"]
        assert "entry" in run and "独立试玩" in run
        assert "同一作用域" in run and "整包的稳定 deployment_id" in run
        assert "本人跨轮调度" in run and "世界重载后不恢复" in run
        export = docs["export_workspace"]
        assert "一次导出" in export and "全部玩法" in export and "mcaddon_path" in export
        return ModelResponse(parts=[TextPart("ok")])

    agent = Agent(FunctionModel(model), deps_type=AgentDeps, tools=manager.functions())
    await agent.run("查看脚本工具", deps=make_ctx(FakeDynamicCode()).deps)


async def test_python_deployment_stop_defaults_to_world() -> None:
    gateway = FakeDynamicCode()
    ctx = make_ctx(gateway)
    binding = DynamicCodeBinding()
    binding.bind(gateway)
    ctx.deps.dynamic_js = binding
    for tool in (disable_js_deployment, delete_js_deployment):
        schema = Tool(tool).function_schema.json_schema
        assert schema["properties"]["target"]["default"] == "world"
        await tool(ctx, "ball")
        await tool(ctx, "ball", target="schedule")
        assert [params for _, params in gateway.calls[-2:]] == [
            {"target": target, "player": "Alex", "deployment_id": "ball"}
            for target in ("world", "schedule")
        ]


@pytest.mark.parametrize("action", ["disable", "delete"])
@pytest.mark.parametrize("target", [None, "schedule", "world"])
async def test_model_must_choose_deployment_target(
    action: str, target: str | None, tmp_path: Path,
) -> None:
    name = f"{action}_js_deployment"
    manager = _manager(
        dynamic_js={"enabled": True, "audit_file": tmp_path / "audit.jsonl"},
        enabled_tools=[name],
    )
    gateway = FakeDynamicCode()

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            (tool,) = info.function_tools
            schema = tool.parameters_json_schema
            assert "target" in schema["required"]
            assert "default" not in schema["properties"]["target"]
            assert set(schema["properties"]["target"]["enum"]) == {"schedule", "world"}
            args = {"deployment_id": "ball"}
            if target is not None:
                args["target"] = target
            return ModelResponse(parts=[ToolCallPart(name, args)])
        part = messages[-1].parts[0]
        assert part.part_kind == "tool-return"
        if target is None:
            assert part.outcome != "success" and "target" in str(part.content)
        else:
            assert part.outcome == "success"
        return ModelResponse(parts=[TextPart("ok")])

    agent = Agent(FunctionModel(model), deps_type=AgentDeps, tools=manager.functions())
    await agent.run("ball", deps=make_ctx(gateway).deps)
    if target is None:
        assert gateway.calls == []
    else:
        assert gateway.calls == [(action, {"target": target, "player": "Alex", "deployment_id": "ball"})]


def test_subscription_schemas_have_no_owner_parameter() -> None:
    subscribe_schema = Tool(subscribe_js).function_schema.json_schema
    assert set(subscribe_schema["properties"]) == {"key", "signal", "code"}
    assert subscribe_schema["required"] == ["key", "signal", "code"]

    unsubscribe_schema = Tool(unsubscribe_js).function_schema.json_schema
    assert set(unsubscribe_schema["properties"]) == {"key"}

    list_schema = Tool(list_js_subscriptions).function_schema.json_schema
    assert list_schema["properties"] == {}


@pytest.mark.asyncio
async def test_execute_binds_deps_identity_and_normalizes_mode() -> None:
    gateway = FakeDynamicCode()
    ctx = make_ctx(gateway)

    result = await execute_js(ctx, "return 1 + 2;\n", mode="Function")

    assert result == {
        "ok": True,
        "status": "executed",
        "message": "",
        "execution_phase": "not_started",
        "side_effects": "none",
        "value_preview": "3",
        "value_type": "number",
    }
    call = gateway.calls[0][1]
    assert call["player_name"] == "Alex"
    assert call["connection_id"] == ctx.deps.connection_id
    assert call["code"] == "return 1 + 2;\n"
    assert call["mode"] == "function"


@pytest.mark.asyncio
async def test_execute_rejects_empty_code_and_bad_mode_without_calling_gateway() -> None:
    gateway = FakeDynamicCode()
    ctx = make_ctx(gateway)

    empty = await execute_js(ctx, "   ")
    bad_mode = await execute_js(ctx, "return 1", mode="statement")

    assert empty["ok"] is False
    assert empty["status"] == "rejected"
    assert bad_mode["ok"] is False
    assert gateway.calls == []


@pytest.mark.asyncio
async def test_execute_passes_through_failure_shape() -> None:
    gateway = FakeDynamicCode(
        DynamicCodeOutcome(
            status=DynamicCodeStatus.REJECTED,
            reason="GUARD_REJECTED",
            message="禁止的关键字：while",
            frames=("at <input>:2",),
            logs=("hello",),
        )
    )

    result = await execute_js(make_ctx(gateway), "while (true) {}")

    assert result["ok"] is False
    assert result["status"] == "rejected"
    assert result["reason"] == "GUARD_REJECTED"
    assert result["frames"] == ["at <input>:2"]
    assert result["logs"] == ["hello"]


@pytest.mark.asyncio
async def test_subscribe_unsubscribe_and_list_bind_the_player() -> None:
    gateway = FakeDynamicCode(
        DynamicCodeOutcome(
            status=DynamicCodeStatus.EXECUTED,
            data={"key": "demo", "signal": "world.afterEvents.itemUse", "active": True},
        )
    )
    ctx = make_ctx(gateway)

    subscribed = await subscribe_js(
        ctx, " demo ", "world.afterEvents.itemUse", "ctx.log(__ev)"
    )
    unsubscribed = await unsubscribe_js(ctx, " demo ")
    listed = await list_js_subscriptions(ctx)

    assert subscribed["ok"] is True
    assert unsubscribed["ok"] is True
    assert listed["ok"] is True
    assert [name for name, _ in gateway.calls] == [
        "subscribe",
        "unsubscribe",
        "list_subscriptions",
    ]
    subscribe_call = gateway.calls[0][1]
    assert subscribe_call["player_name"] == "Alex"
    assert subscribe_call["key"] == "demo"
    assert subscribe_call["signal"] == "world.afterEvents.itemUse"
    assert "owner" not in subscribe_call
    assert gateway.calls[1][1]["key"] == "demo"
    assert gateway.calls[2][1]["player_name"] == "Alex"


@pytest.mark.asyncio
async def test_empty_subscription_key_is_rejected_without_calling_gateway() -> None:
    gateway = FakeDynamicCode()
    ctx = make_ctx(gateway)

    assert (await subscribe_js(ctx, " ", "world.afterEvents.itemUse", "x"))["ok"] is False
    assert (await unsubscribe_js(ctx, "  "))["ok"] is False
    assert gateway.calls == []


@pytest.mark.asyncio
async def test_unbound_binding_reports_unavailable() -> None:
    deps = AgentDeps(
        connection_id=uuid4(),
        player_name="Alex",
        capabilities=lambda: frozenset({"mcai.script", "mcai.script.deploy"}),
        snapshots=DynamicCodeBinding(),
        world=_UnusedWorld(),
        wiki=UnavailableWikiGateway(),
    )
    ctx = SimpleNamespace(deps=deps)

    result = await execute_js(ctx, "return 1")

    assert result["ok"] is False
    assert result["status"] == "unavailable"


def _manager(**overrides: object) -> ToolManager:
    return ToolManager.from_settings(AgentConfig.model_validate(overrides))


def test_tool_manager_hides_dynamic_tools_when_disabled() -> None:
    manager = _manager()

    enabled = [spec.name for spec in manager.enabled]
    disabled = manager.disabled_names()
    assert "execute_js" not in enabled
    assert "execute_js" in disabled
    assert "list_js_subscriptions" in disabled


def test_enabled_tools_cannot_override_the_dynamic_js_safety_switch() -> None:
    manager = _manager(enabled_tools=["execute_js", "wiki_search"])

    assert [spec.name for spec in manager.enabled] == ["wiki_search"]


def test_tool_manager_offers_dynamic_tools_when_enabled(tmp_path: Path) -> None:
    manager = _manager(
        dynamic_js={
            "enabled": True,
            "guards_file": str(GUARDS_FILE),
            "audit_file": str(tmp_path / "dynamic_js_audit.jsonl"),
        }
    )

    enabled = [spec.name for spec in manager.enabled]
    assert "execute_js" in enabled
    assert "subscribe_js" in enabled
    assert "unsubscribe_js" in enabled
    assert "list_js_subscriptions" in enabled


@pytest.mark.asyncio
async def test_binding_forwards_workspace_deployment_and_fails_closed() -> None:
    binding = DynamicCodeBinding()
    unbound = await binding.put_workspace_deployment(
        uuid4(), "Alex", deployment_id="project", code="ctx.every('loop', 40, () => {});"
    )
    assert unbound.status is DynamicCodeStatus.UNAVAILABLE

    gateway = FakeDynamicCode(DynamicCodeOutcome(
        status=DynamicCodeStatus.EXECUTED,
        data={"kind": "workspace", "version": 1, "persistent": True, "restore_on_reload": True},
    ))
    binding.bind(gateway)
    result = await binding.put_workspace_deployment(
        uuid4(), "Alex", deployment_id="project", code="ctx.every('loop', 40, () => {});"
    )
    assert result.status is DynamicCodeStatus.EXECUTED
    assert gateway.calls == [(
        "put_workspace",
        {"deployment_id": "project", "code": "ctx.every('loop', 40, () => {});"},
    )]


def test_deployment_docs_distinguish_event_and_workspace_kinds() -> None:
    assert "kind" in (list_js_deployments.__doc__ or "")
    assert "world" in (disable_js_deployment.__doc__ or "")
    assert "工作区" in (disable_js_deployment.__doc__ or "")
    assert "工作区" in (delete_js_deployment.__doc__ or "")


@pytest.mark.parametrize("action", [disable_js_deployment, delete_js_deployment])
async def test_world_action_cannot_borrow_same_named_schedule_access(action):
    gateway = FakeDynamicCode()
    ctx = make_ctx(gateway)
    ctx.deps.capabilities = lambda: frozenset({"mcai.script"})
    for kwargs in ({}, {"target": "world"}):
        denied = await action(ctx, "same", **kwargs)
        assert denied["reason"] == "FORBIDDEN" and "mcai.script.deploy" in denied["message"]
    assert not gateway.calls
    assert (await action(ctx, "same", target="schedule"))["ok"]
    assert gateway.calls[0][1]["target"] == "schedule"


async def test_runtime_branches_check_switch_and_script_separately():
    from services.agent.tools.dynamic_js import list_js_runtime

    gateway = FakeDynamicCode()
    ctx = make_ctx(gateway)
    ctx.deps.enabled_tools = frozenset({"list_js_subscriptions"})
    result = await list_js_runtime(ctx)
    assert not result["ok"] and result["data"]["world"]["reason"] == "DISABLED"
    assert result["data"]["schedule"]["ok"]
    ctx.deps.capabilities = frozenset
    revoked = await list_js_runtime(ctx)
    assert all(row["reason"] == "FORBIDDEN" for row in revoked["data"].values())
    assert [name for name, _ in gateway.calls] == ["list_subscriptions"]
