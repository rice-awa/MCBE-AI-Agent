"""Agent 内核的离线确定性测试。

覆盖：普通问答不调工具、状态问答调工具并依据结果回答、工具失败不编造、
工具开关决定模型可见的工具集合、两玩家历史隔离、同玩家串行、整轮裁剪与工具配对、
四协议构造与缓存键。
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from pydantic_ai.messages import (
    CompactionPart,
    InstructionPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIResponsesModel

from config.settings import Settings
from services.agent.agent_core import RunOutcome, _tool_args_detail, prepare_history, run_agent
from services.agent.application import AgentApplication
from services.agent.compaction import CompactionOutcome
from services.agent.context import (
    estimate_tokens,
    split_turns,
    token_budget,
    trim_history,
)
from services.agent.contracts import (
    DynamicCodeBinding,
    DynamicCodeOutcome,
    PlayerSnapshotOutcome,
    SnapshotBinding,
    SnapshotStatus,
)
from services.agent.events import Notice, RunCompleted, RunFailed, ToolStatus
from services.agent.history import ConversationStore
from services.agent.providers import ModelRegistry
from services.agent.reminders import Reminder, build_reminder_text
from services.agent.tools.manager import DYNAMIC_JS_TOOL_NAMES

SNAPSHOT_DATA = {"position": "100, 64, 200", "dimension": "主世界", "health": 20}


# ---------------------------------------------------------------------------
# 测试替身
# ---------------------------------------------------------------------------


class FakeSnapshotGateway:
    def __init__(self, outcome: PlayerSnapshotOutcome | None = None) -> None:
        self.outcome = outcome or PlayerSnapshotOutcome(
            status=SnapshotStatus.OK,
            target="",
            data=dict(SNAPSHOT_DATA),
            message="",
        )
        self.calls: list[tuple[UUID, str]] = []

    async def fetch_player_snapshot(
        self, connection_id: UUID, player_name: str
    ) -> PlayerSnapshotOutcome:
        self.calls.append((connection_id, player_name))
        return PlayerSnapshotOutcome(
            status=self.outcome.status,
            target=player_name,
            data=self.outcome.data,
            message=self.outcome.message,
        )


class Collector:
    def __init__(self) -> None:
        self.events: list[Any] = []
        self.terminal_count = 0
        self.condition = asyncio.Condition()

    async def __call__(self, event: Any) -> None:
        async with self.condition:
            self.events.append(event)
            if isinstance(event, (RunCompleted, RunFailed)):
                self.terminal_count += 1
            self.condition.notify_all()

    async def wait_terminal(self, count: int, timeout: float = 5.0) -> None:
        async def _wait() -> None:
            async with self.condition:
                await self.condition.wait_for(
                    lambda: self.terminal_count >= count
                )

        await asyncio.wait_for(_wait(), timeout)

    def terminals(self) -> list[Any]:
        return [
            event
            for event in self.events
            if isinstance(event, (RunCompleted, RunFailed))
        ]


def _user_texts(messages: list[ModelMessage]) -> list[str]:
    texts: list[str] = []
    for message in messages:
        if not isinstance(message, ModelRequest):
            continue
        for part in message.parts:
            if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                texts.append(part.content)
    return texts


def _last_user_text(messages: list[ModelMessage]) -> str:
    texts = _user_texts(messages)
    return texts[-1] if texts else ""


def _last_tool_return(messages: list[ModelMessage]) -> ToolReturnPart | None:
    """只返回最新消息里的工具结果，避免把历史轮次的结果当成本轮。"""

    if not messages:
        return None
    for part in reversed(getattr(messages[-1], "parts", ())):
        if isinstance(part, ToolReturnPart):
            return part
    return None


def _model_factory(stream_function: Any) -> Callable[[Any], FunctionModel]:
    def factory(config: Any) -> FunctionModel:
        return FunctionModel(
            stream_function=stream_function, model_name=config.model
        )

    return factory


def _settings(tmp_path: Path, **agent_overrides: Any) -> Settings:
    data: dict[str, Any] = {
        "providers": {
            "default": "main",
            "main": {
                "protocol": "openai-chat-completions",
                "model": "test-model",
            },
        },
        "storage": {"conversations_dir": str(tmp_path / "conversations")},
    }
    if "dynamic_js" in agent_overrides:
        agent_overrides["dynamic_js"] = {
            "audit_file": tmp_path / "dynamic_js_audit.jsonl",
            **agent_overrides["dynamic_js"],
        }
    if agent_overrides:
        data["agent"] = agent_overrides
    return Settings.model_validate(data)


async def _wait_until(predicate: Any, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition was not met in time")
        await asyncio.sleep(0.01)


# ---------------------------------------------------------------------------
# 运行行为
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_plain_question_does_not_call_tool(tmp_path: Path) -> None:
    gateway = FakeSnapshotGateway()

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        yield "你好，我是助手。"

    app = AgentApplication(
        _settings(tmp_path), gateway, model_factory=_model_factory(stream)
    )
    collector = Collector()
    result = app.submit(
        connection_id=uuid4(),
        player_name="Alice",
        conversation_id=None,
        text="你好",
        sink=collector,
    )
    assert result.accepted is True
    await collector.wait_terminal(1)

    assert gateway.calls == []
    completed = collector.terminals()[0]
    assert isinstance(completed, RunCompleted)
    assert "助手" in completed.text
    await app.shutdown()


@pytest.mark.asyncio
async def test_status_question_calls_snapshot_tool(tmp_path: Path) -> None:
    gateway = FakeSnapshotGateway()
    tool_results: list[Any] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        returned = _last_tool_return(messages)
        if returned is None:
            yield {0: DeltaToolCall(name="get_player_snapshot", json_args="{}", tool_call_id="call-1")}
            return
        tool_results.append(returned.content)
        data = returned.content
        assert isinstance(data, dict)
        if data.get("status") == "ok":
            payload = data.get("data") or {}
            yield f"你在 {payload.get('position')}，维度 {payload.get('dimension')}。"
        else:
            yield "我无法读取你当前的位置。"

    app = AgentApplication(
        _settings(tmp_path), gateway, model_factory=_model_factory(stream)
    )
    connection_id = uuid4()
    collector = Collector()
    result = app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="我在哪？",
        sink=collector,
    )
    assert result.accepted is True
    await collector.wait_terminal(1)

    assert gateway.calls == [(connection_id, "Alice")]
    assert tool_results and tool_results[0]["status"] == "ok"
    completed = collector.terminals()[0]
    assert isinstance(completed, RunCompleted)
    assert "100, 64, 200" in completed.text
    assert set(completed.usage) == {"i", "o"}
    assert any(
        isinstance(event, ToolStatus) and event.state == "started"
        for event in collector.events
    )
    assert any(
        isinstance(event, ToolStatus) and event.state == "completed"
        for event in collector.events
    )
    await app.shutdown()


@pytest.mark.asyncio
async def test_tool_failure_is_reported_not_fabricated(tmp_path: Path) -> None:
    gateway = FakeSnapshotGateway(
        PlayerSnapshotOutcome(
            status=SnapshotStatus.UNAVAILABLE,
            target="",
            message="世界快照能力当前不可用。",
        )
    )
    tool_results: list[Any] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        returned = _last_tool_return(messages)
        if returned is None:
            yield {0: DeltaToolCall(name="get_player_snapshot", json_args="{}", tool_call_id="call-1")}
            return
        tool_results.append(returned.content)
        assert isinstance(returned.content, dict)
        if returned.content.get("status") == "ok":
            yield "你在 0, 0, 0。"
        else:
            yield "我无法读取你当前的位置。"

    app = AgentApplication(
        _settings(tmp_path), gateway, model_factory=_model_factory(stream)
    )
    collector = Collector()
    app.submit(
        connection_id=uuid4(),
        player_name="Alice",
        conversation_id=None,
        text="我在哪？",
        sink=collector,
    )
    await collector.wait_terminal(1)

    assert tool_results[0]["status"] == "unavailable"
    assert [e.state for e in collector.events if isinstance(e, ToolStatus)] == ["started", "failed"]
    completed = collector.terminals()[0]
    assert isinstance(completed, RunCompleted)
    assert completed.text == "我无法读取你当前的位置。"
    assert "0, 0, 0" not in completed.text
    await app.shutdown()


@pytest.mark.asyncio
async def test_two_players_do_not_share_history(tmp_path: Path) -> None:
    gateway = FakeSnapshotGateway()
    seen: list[list[str]] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        seen.append(_user_texts(messages))
        yield "ok"

    app = AgentApplication(
        _settings(tmp_path), gateway, model_factory=_model_factory(stream)
    )
    connection_id = uuid4()

    for index, prompt in enumerate(("A1", "A2", "B1"), start=1):
        player = "Bob" if prompt.startswith("B") else "Alice"
        collector = Collector()
        app.submit(
            connection_id=connection_id,
            player_name=player,
            conversation_id=None,
            text=prompt,
            sink=collector,
        )
        await collector.wait_terminal(1)
        assert seen, f"run {index} did not reach the model"

    alice_second = next(entry for entry in seen if entry and entry[-1] == "A2")
    bob_only = next(entry for entry in seen if entry and entry[-1] == "B1")
    assert alice_second == ["A1", "A2"]
    assert bob_only == ["B1"]
    await app.shutdown()


@pytest.mark.asyncio
async def test_same_player_is_serial_other_players_parallel(tmp_path: Path) -> None:
    gateway = FakeSnapshotGateway()
    started: list[str] = []
    gate = asyncio.Event()
    a1_started = asyncio.Event()

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        prompt = _last_user_text(messages)
        started.append(prompt)
        if prompt == "A1":
            a1_started.set()
            await gate.wait()
        yield "ok"

    # 串行排队是 queue 模式的语义；steer 模式下第二条消息会注入当前 run。
    app = AgentApplication(
        _settings(tmp_path, mid_turn={"mode": "queue"}),
        gateway,
        model_factory=_model_factory(stream),
    )
    connection_id = uuid4()

    first = Collector()
    app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="A1",
        sink=first,
    )
    await asyncio.wait_for(a1_started.wait(), 5)

    second = Collector()
    app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="A2",
        sink=second,
    )
    bob = Collector()
    app.submit(
        connection_id=connection_id,
        player_name="Bob",
        conversation_id=None,
        text="B1",
        sink=bob,
    )

    await _wait_until(lambda: "B1" in started)
    await asyncio.sleep(0.02)
    assert "A2" not in started

    gate.set()
    await first.wait_terminal(1)
    await second.wait_terminal(1)
    await bob.wait_terminal(1)
    assert started.index("A1") < started.index("A2")
    assert started.index("B1") < started.index("A2")
    await app.shutdown()


# ---------------------------------------------------------------------------
# 工具注册
# ---------------------------------------------------------------------------

DEFAULT_TOOL_ORDER = [
    "get_player_snapshot",
    "get_look_block",
    "get_inventory_snapshot",
    "find_entities",
    "run_command",
    "wiki_search",
    "wiki_get_page",
    "todo",
]


async def _run_once(
    tmp_path: Path, **agent_overrides: Any
) -> tuple[list[str], str | None]:
    """跑一轮并返回模型实际看到的工具名与 instructions。"""

    offered: list[list[str]] = []
    instructions: list[str | None] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        offered.append([tool.name for tool in info.function_tools])
        instructions.append(info.instructions)
        yield "ok"

    settings = _settings(tmp_path, **agent_overrides)
    settings.auth.admins = ["Alice"]
    app = AgentApplication(
        settings,
        FakeSnapshotGateway(),
        model_factory=_model_factory(stream),
    )
    collector = Collector()
    app.submit(
        connection_id=uuid4(),
        player_name="Alice",
        conversation_id=None,
        text="你好",
        sink=collector,
    )
    await collector.wait_terminal(1)
    await app.shutdown()
    return offered[0], instructions[0]


@pytest.mark.asyncio
async def test_default_config_offers_every_tool_in_order(tmp_path: Path) -> None:
    offered, instructions = await _run_once(tmp_path)

    assert offered == DEFAULT_TOOL_ORDER
    assert instructions is not None
    assert "本次未启用以下工具" in instructions
    for name in DYNAMIC_JS_TOOL_NAMES:
        assert name in instructions


@pytest.mark.asyncio
async def test_disabled_tool_is_not_offered_to_the_model(tmp_path: Path) -> None:
    offered, instructions = await _run_once(
        tmp_path, disabled_tools=["run_command"]
    )

    assert offered == [name for name in DEFAULT_TOOL_ORDER if name != "run_command"]
    assert instructions is not None
    assert "本次未启用以下工具：run_command、execute_js、subscribe_js、" in instructions


@pytest.mark.asyncio
async def test_enabled_tools_limit_the_offered_tools(tmp_path: Path) -> None:
    offered, instructions = await _run_once(tmp_path, enabled_tools=["wiki_search"])

    assert offered == ["wiki_search"]
    assert instructions is not None
    assert "本次未启用以下工具" in instructions


# ---------------------------------------------------------------------------
# 上下文裁剪
# ---------------------------------------------------------------------------


def _turn(index: int) -> list[ModelMessage]:
    return [
        ModelRequest(parts=[UserPromptPart(content=f"问题{index}")]),
        ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="probe", args="{}", tool_call_id=f"c{index}"
                )
            ]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="probe",
                    content={"index": index},
                    tool_call_id=f"c{index}",
                )
            ]
        ),
        ModelResponse(parts=[TextPart(content=f"回答{index}")]),
    ]


def test_estimate_tokens_counts_non_ascii_higher() -> None:
    ascii_message = ModelRequest(parts=[UserPromptPart(content="abcd")])
    cjk_message = ModelRequest(parts=[UserPromptPart(content="中文")])
    assert estimate_tokens([cjk_message]) > estimate_tokens([ascii_message])


def test_trim_history_keeps_whole_turns_and_tool_pairing() -> None:
    messages = [
        message for index in range(3) for message in _turn(index)
    ]
    assert len(split_turns(messages)) == 3

    trimmed = trim_history(
        messages, context_window=30, output_reserve=0, instructions=""
    )
    # 预算只够最新一轮，但最新一轮必须完整保留。
    assert len(trimmed) == 4
    assert isinstance(trimmed[0], ModelRequest)
    assert any(
        isinstance(part, UserPromptPart) and part.content == "问题2"
        for part in trimmed[0].parts
    )

    call_ids = {
        part.tool_call_id
        for message in trimmed
        if isinstance(message, ModelResponse)
        for part in message.parts
        if isinstance(part, ToolCallPart)
    }
    return_ids = {
        part.tool_call_id
        for message in trimmed
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, ToolReturnPart)
    }
    assert call_ids == return_ids == {"c2"}


def test_trim_history_drops_oldest_turns_when_oversized() -> None:
    messages = [
        message for index in range(3) for message in _turn(index)
    ]
    full = trim_history(
        messages, context_window=100_000, output_reserve=0, instructions=""
    )
    assert len(full) == 12

    limited = trim_history(
        messages, context_window=50, output_reserve=0, instructions=""
    )
    assert 0 < len(limited) < len(full)
    assert not isinstance(getattr(limited[0], "parts", [None])[0], ToolReturnPart)
    # 保留下来的轮次仍然从用户请求开始，且工具配对完整。
    assert _last_user_text(limited) == "问题2"


# ---------------------------------------------------------------------------
# Provider 构造与缓存
# ---------------------------------------------------------------------------

_PROVIDER_DATA: dict[str, Any] = {
    "default": "chat",
    "chat": {
        "protocol": "openai-chat-completions",
        "model": "gpt-chat",
        "api_key": "sk-chat-secret",
        "base_url": "https://chat.example.invalid/v1",
        "timeout": 30,
    },
    "responses": {
        "protocol": "openai-responses",
        "model": "gpt-responses",
        "api_key": "sk-responses-secret",
        "base_url": "https://responses.example.invalid/v1",
        "timeout": 45,
    },
    "anthropic": {
        "protocol": "anthropic-messages",
        "model": "claude-test",
        "api_key": "sk-anthropic-secret",
        "base_url": "https://anthropic.example.invalid",
        "timeout": 60,
    },
    "google": {
        "protocol": "google-generate-content",
        "model": "gemini-test",
        "api_key": "sk-google-secret",
        "base_url": "https://google.example.invalid",
        "timeout": 75,
    },
}


def _protocol_settings(providers: dict[str, Any]) -> Settings:
    return Settings.model_validate({"providers": providers})


@pytest.mark.asyncio
async def test_four_protocol_models_are_constructed_explicitly() -> None:
    registry = ModelRegistry(
        _protocol_settings({"default": "chat", **{
            key: value for key, value in _PROVIDER_DATA.items() if key != "default"
        }})
    )
    expected = {
        "chat": OpenAIChatModel,
        "responses": OpenAIResponsesModel,
        "anthropic": AnthropicModel,
        "google": GoogleModel,
    }
    for name, model_type in expected.items():
        model = registry.get_model(name)
        assert isinstance(model, model_type)
        assert registry.get_model(name) is model
        assert registry.protocol_for(name) == _PROVIDER_DATA[name]["protocol"]

        settings = registry.model_settings(name)
        assert settings["timeout"] == settings["request_timeout"] == _PROVIDER_DATA[name]["timeout"]
        assert "openai_prompt_cache_key" not in settings
        assert "previous_response_id" not in settings
        assert "openai_previous_response_id" not in settings
        if name in {"chat", "responses"}:
            assert settings["openai_store"] is False
        else:
            assert "openai_store" not in settings

    await registry.shutdown()
    await registry.shutdown()  # 重复关闭安全
    with pytest.raises(RuntimeError):
        registry.get_model("chat")


async def test_astra_responses_keeps_static_instructions_in_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = {**_PROVIDER_DATA["responses"], "model": "gpt-6.3-astra"}
    async with ModelRegistry(_protocol_settings({"main": config})) as registry:
        model = registry.get_model()
        assert isinstance(model, OpenAIResponsesModel)
        create = AsyncMock(side_effect=RuntimeError("offline"))
        monkeypatch.setattr(model.client.responses, "create", create)
        params = ModelRequestParameters(
            instruction_parts=[
                InstructionPart("固定规则"),
                InstructionPart("技能目录"),
                InstructionPart("当前工作区", dynamic=True),
            ]
        )
        with pytest.raises(RuntimeError, match="offline"):
            await model.request(
                [ModelRequest(parts=[UserPromptPart("你好")])], registry.model_settings(), params
            )
        assert create.await_args is not None
        body = create.await_args.kwargs
        assert body["reasoning"]["effort"] == "medium"
        assert body["prompt_cache_key"] == "mcbe-ai-agent:gpt-6.3-astra"
        assert body["store"] is False
        assert body["instructions"] == "当前工作区"
        assert body["input"][:2] == [
            {"role": "system", "content": "固定规则"},
            {"role": "system", "content": "技能目录"},
        ]
        assert body["input"][2]["role"] == "user"


def test_astra_cache_routing_is_scoped_to_responses_gateways() -> None:
    config = {**_PROVIDER_DATA["responses"], "model": "gpt-6.3-astra"}
    registry = ModelRegistry(_protocol_settings({
        "main": {**config, "base_url": None},
        "chat": {**config, "protocol": "openai-chat-completions"},
    }))
    for name in ("main", "chat"):
        assert "openai_prompt_cache_key" not in registry.model_settings(name)


def test_inherited_timeout_and_small_window(tmp_path: Path) -> None:
    settings = _settings(tmp_path, request_timeout=211, run_timeout=180)
    assert settings.agent.run_timeout == 180
    assert settings.agent.output_reserve_for(8192) == 2048
    assert ModelRegistry(settings).model_settings()["request_timeout"] == 211
    settings.provider().timeout = 60
    assert ModelRegistry(settings).model_settings()["request_timeout"] == 60


@pytest.mark.asyncio
async def test_repeated_failure_and_budget_warning_are_request_only(tmp_path: Path) -> None:
    received: list[list[str]] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        received.append(_user_texts(messages))
        if len(received) <= 5:
            yield {0: DeltaToolCall(
                name="get_player_snapshot", json_args="{}", tool_call_id=f"call-{len(received)}"
            )}
        else:
            yield "改用其他方式。"

    gateway = FakeSnapshotGateway(PlayerSnapshotOutcome(
        status=SnapshotStatus.UNAVAILABLE, target="", message="暂不可用"
    ))
    settings = _settings(tmp_path, request_limit=6, tool_calls_limit=6, run_timeout=0.001)
    app = AgentApplication(settings, gateway, model_factory=_model_factory(stream))
    collector = Collector()
    try:
        app.submit(connection_id=uuid4(), player_name="Alice", conversation_id=None,
                   text="查位置", sink=collector)
        await collector.wait_terminal(1)
        assert isinstance(collector.terminals()[0], RunCompleted)
        assert len(gateway.calls) == 5
        warning = "".join(received[-1])
        assert "整轮秒数" not in warning
        assert "连续五次相同失败" in warning
        assert "工具调用 5/6" in warning and "模型请求 5/6" in warning
        for path in settings.storage.conversations_dir.rglob("*.jsonl"):
            assert "连续五次相同失败" not in path.read_text(encoding="utf-8")
    finally:
        await app.shutdown()


def test_provider_cache_key_covers_endpoint_timeout_and_credentials() -> None:
    base = {
        "protocol": "openai-chat-completions",
        "model": "gpt-chat",
        "api_key": "sk-base-secret",
        "base_url": "https://a.example.invalid/v1",
        "timeout": 30,
    }

    def key_for(**overrides: Any) -> tuple[Any, ...]:
        config = {**base, **overrides}
        registry = ModelRegistry(
            _protocol_settings({"default": "main", "main": config})
        )
        return registry.cache_key("main")

    base_key = key_for()
    assert base_key != key_for(base_url="https://b.example.invalid/v1")
    assert base_key != key_for(timeout=31)
    assert base_key != key_for(api_key="sk-other-secret")
    assert "sk-base-secret" not in str(base_key)
    assert "sk-other-secret" not in str(key_for(api_key="sk-other-secret"))


@pytest.mark.parametrize(
    ("instance", "model_id"),
    [
        ("chat", "deepseek-v4-flash"),
        ("chat", "deepseek-ai/DeepSeek-V4-Pro"),
        ("chat", "gpt-5.6"),
        ("responses", "deepseek-v4-pro"),
        ("responses", "gpt-5.6"),
        ("anthropic", "claude-sonnet-5"),
        ("google", "gemini-3.8-flash"),
    ],
)
async def test_unified_thinking_reaches_adapter_without_vendor(
    instance: str, model_id: str
) -> None:
    config = {**_PROVIDER_DATA[instance], "model": model_id}
    settings = Settings.model_validate({
        "providers": {"main": config},
        "agent": {"thinking": "high"},
    })
    async with ModelRegistry(settings) as registry:
        model = registry.get_model()
        assert model.model_name == model_id
        _, params = model.prepare_request(registry.model_settings(), ModelRequestParameters())
        assert params.thinking == "high"
        if "/" in model_id:
            assert model.system == "compatible/main"
        if model_id.startswith("deepseek-v4-"):
            assert model.system == "deepseek"
            assert isinstance(model, (OpenAIChatModel, OpenAIResponsesModel))
            assert model.profile["openai_chat_send_back_thinking_parts"] == "field"
            assert str(model.client.base_url).rstrip("/") == config["base_url"]


async def test_deepseek_keyless_gateway_does_not_inherit_vendor_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "unrelated-key")
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-key")
    config = {**_PROVIDER_DATA["chat"], "api_key": None, "model": "deepseek-flash"}
    async with ModelRegistry(_protocol_settings({"main": config})) as registry:
        model = registry.get_model()
        assert isinstance(model, OpenAIChatModel)
        assert model.client.api_key != "unrelated-key"
        assert model.profile["openai_chat_thinking_field"] == "reasoning_content"


def test_null_global_thinking_omits_effort_unless_overridden() -> None:
    settings = Settings.model_validate({
        "agent": {"thinking": None},
        "providers": {
            "main": {**_PROVIDER_DATA["responses"], "thinking": None},
            "fast": {**_PROVIDER_DATA["chat"], "thinking": False},
        },
    })
    registry = ModelRegistry(settings)
    assert "thinking" not in registry.model_settings()
    assert registry.model_settings("fast")["thinking"] is False


def test_thinking_override_is_scoped_to_selected_instance() -> None:
    settings = Settings.model_validate({
        "agent": {"thinking": "low", "thinking_summary": False},
        "providers": {
            "main": {**_PROVIDER_DATA["chat"], "thinking": None},
            "fast": {**_PROVIDER_DATA["google"], "thinking": False},
            "deep": {**_PROVIDER_DATA["responses"], "thinking": "max"},
        },
    })
    registry = ModelRegistry(settings)
    assert registry.model_settings("fast")["thinking"] is False
    assert registry.model_settings("deep")["thinking"] == "max"
    assert registry.model_settings("deep")["thinking_summary"] is False
    assert registry.model_settings()["thinking"] == "low"


@pytest.mark.asyncio
@pytest.mark.parametrize("model_id", ["deepseek-flash", "private-alias"])
async def test_legacy_deepseek_vendor_still_selects_provider(model_id: str) -> None:
    base = {
        "protocol": "openai-chat-completions",
        "model": model_id,
        "api_key": "test-key",
        "vendor": "deepseek",
    }
    registry = ModelRegistry(
        _protocol_settings({"default": "main", "main": dict(base)})
    )
    model = registry.get_model("main")

    assert isinstance(model, OpenAIChatModel)
    assert model.system == "deepseek"
    if model_id == "deepseek-flash":
        assert model.profile["supports_thinking"] is True
    assert model.profile["openai_chat_thinking_field"] == "reasoning_content"

    without_vendor = ModelRegistry(
        _protocol_settings(
            {"default": "main", "main": {**base, "vendor": None}}
        )
    )
    assert registry.cache_key("main") != without_vendor.cache_key("main")
    await registry.shutdown()


# ---------------------------------------------------------------------------
# 生命周期、限制与取消
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"idle_timeout": 0.05}, "IDLE_TIMEOUT"),
        ({"request_timeout": 0.05}, "REQUEST_TIMEOUT"),
    ],
)
async def test_model_timeout_emits_timeout_failure(
    tmp_path: Path, overrides: dict[str, Any], code: str
) -> None:
    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        if code == "IDLE_TIMEOUT":
            yield "开始了"
        await asyncio.sleep(0.5)
        yield "太晚了"

    settings = _settings(tmp_path, **overrides)
    app = AgentApplication(
        settings,
        FakeSnapshotGateway(),
        model_factory=_model_factory(stream),
    )
    collector = Collector()
    app.submit(
        connection_id=uuid4(),
        player_name="Alice",
        conversation_id=None,
        text="慢请求",
        sink=collector,
    )
    await collector.wait_terminal(1, timeout=3)
    failed = collector.terminals()[0]
    assert isinstance(failed, RunFailed)
    assert failed.code == code
    assert failed.message == "模型请求超时。"
    # 超时只写轨迹，不写最终答复。
    store = ConversationStore(settings.storage.conversations_dir)
    entries = store.list("Alice")
    assert entries
    assert entries[0]["message_count"] == 1
    turn = store.recent_turns("Alice", str(entries[0]["conversation_id"]), 1)[0]
    assert (turn["status"], turn["code"], turn["assistant"]) == ("timeout", code, "")
    await app.shutdown()


@pytest.mark.asyncio
async def test_failed_stream_keeps_prompt_without_partial_answer(
    tmp_path: Path,
) -> None:
    seen: list[list[str]] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        prompt = _last_user_text(messages)
        if prompt == "坏":
            yield "部分"
            raise RuntimeError("stream failed")
        seen.append(_user_texts(messages))
        yield "ok"

    settings = _settings(tmp_path)
    app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    connection_id = uuid4()
    for prompt in ("A1", "坏", "A2"):
        collector = Collector()
        app.submit(
            connection_id=connection_id,
            player_name="Alice",
            conversation_id=None,
            text=prompt,
            sink=collector,
        )
        await collector.wait_terminal(1)
        terminal = collector.terminals()[0]
        if prompt == "坏":
            assert isinstance(terminal, RunFailed)
            assert terminal.code == "LLM_ERROR"

    # 失败请求和终态进入历史；提醒仍是临时的。
    history_texts = [
        text for text in seen[-1] if "system-reminder" not in text
    ]
    assert history_texts == ["A1", "坏", "A2"]
    assert any("上一轮对话失败(LLM_ERROR)" in text for text in seen[-1])
    conversation = app.active_conversation(connection_id, "Alice")
    assert conversation
    store = ConversationStore(settings.storage.conversations_dir)
    assert [entry["message_count"] for entry in store.list("Alice")] == [3]
    assert _user_texts(store.load("Alice", conversation)) == history_texts
    assert "部分" not in [m.text for m in store.load("Alice", conversation) if isinstance(m, ModelResponse)]
    await app.shutdown()


@pytest.mark.asyncio
async def test_append_failure_is_reported_and_not_marked_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        yield "ok"

    settings = _settings(tmp_path)
    app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    finished: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "services.agent.application.record_request_finished",
        lambda **kwargs: finished.append(kwargs),
    )

    def fail_append(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(app._store, "append_turn", fail_append)

    collector = Collector()
    app.submit(
        connection_id=uuid4(),
        player_name="Alice",
        conversation_id=None,
        text="A1",
        sink=collector,
    )
    await collector.wait_terminal(1)

    terminal = collector.terminals()[0]
    assert isinstance(terminal, RunFailed)
    assert terminal.code == "SESSION_ERROR"
    # 落盘失败后审计不能被留成成功。
    assert finished[-1]["success"] is False
    assert finished[-1]["code"] == "SESSION_ERROR"
    store = ConversationStore(settings.storage.conversations_dir)
    assert all(entry["message_count"] == 0 for entry in store.list("Alice"))
    await app.shutdown()


@pytest.mark.asyncio
async def test_cancel_during_append_rolls_back_the_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelling while the JSONL write is in flight must not leave a successful answer."""

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        yield "ok"

    settings = _settings(tmp_path)
    app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    finished: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "services.agent.application.record_request_finished",
        lambda **kwargs: finished.append(kwargs),
    )

    entered = threading.Event()
    release = threading.Event()
    real_append = app._store.append_turn

    def blocking_append(*args: Any, **kwargs: Any) -> None:
        entered.set()
        release.wait(5)
        # Simulate the worker finishing after the task was cancelled.
        real_append(*args, **kwargs)

    monkeypatch.setattr(app._store, "append_turn", blocking_append)

    connection_id = uuid4()
    collector = Collector()
    submitted = app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="A1",
        sink=collector,
    )
    assert submitted.response_id
    await _wait_until(entered.is_set)

    cancel_task = asyncio.create_task(app.cancel_player(connection_id, "Alice"))
    await asyncio.sleep(0.05)  # let the cancellation reach the in-flight write
    release.set()
    await asyncio.wait_for(cancel_task, 5)

    store = ConversationStore(settings.storage.conversations_dir)
    entries = store.list("Alice")
    assert entries
    conversation = str(entries[0]["conversation_id"])
    # 成功行回滚后，只留下同一 run 的中断轨迹。
    [turn] = store.recent_turns("Alice", conversation, 10)
    assert turn["status"] == "cancelled" and turn["assistant"] == ""
    assert turn["run_id"] == submitted.response_id
    meta = store.get_meta("Alice", conversation)
    assert meta is not None and meta["title"] == "A1"

    # Audit reflects cancellation, never success, and no completion is emitted.
    assert finished, "a terminal audit record is required"
    assert all(record.get("success") is not True for record in finished)
    assert finished[-1]["code"] == "CANCELLED"
    assert collector.terminals() == []
    await app.shutdown()


@pytest.mark.asyncio
async def test_cancel_connection_keeps_trace_without_delivery(tmp_path: Path) -> None:
    started = asyncio.Event()

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        started.set()
        await asyncio.sleep(30)
        yield "never"

    settings = _settings(tmp_path)
    app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    connection_id = uuid4()
    collector = Collector()
    app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="长任务",
        sink=collector,
    )
    await asyncio.wait_for(started.wait(), 5)
    await asyncio.wait_for(app.cancel_connection(connection_id), 5)

    # 被取消的连接不会收到成功或失败事件，但保留中断轨迹。
    assert collector.terminals() == []
    store = ConversationStore(settings.storage.conversations_dir)
    assert [entry["message_count"] for entry in store.list("Alice")] == [1]

    rejected = app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="再来一次",
        sink=Collector(),
    )
    assert rejected.accepted is False
    assert rejected.reason == "CONNECTION_CLOSED"
    await app.shutdown()


@pytest.mark.asyncio
async def test_pending_limit_returns_busy(tmp_path: Path) -> None:
    gate = asyncio.Event()

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        await gate.wait()
        yield "ok"

    app = AgentApplication(
        _settings(tmp_path, max_pending_per_player=1),
        FakeSnapshotGateway(),
        model_factory=_model_factory(stream),
    )
    connection_id = uuid4()
    first = Collector()
    accepted = app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="A1",
        sink=first,
    )
    assert accepted.accepted is True

    second = app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="A2",
        sink=Collector(),
    )
    assert second.accepted is False
    assert second.reason == "BUSY"

    # 不同玩家不受该玩家 pending 限制影响。
    other = app.submit(
        connection_id=connection_id,
        player_name="Bob",
        conversation_id=None,
        text="B1",
        sink=Collector(),
    )
    assert other.accepted is True

    gate.set()
    await first.wait_terminal(1)
    await app.shutdown()


@pytest.mark.asyncio
async def test_new_connection_starts_fresh_and_resume_restores_history(
    tmp_path: Path,
) -> None:
    seen: list[list[str]] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        seen.append(_user_texts(messages))
        yield "ok"

    settings = _settings(tmp_path)
    first_app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    first_connection = uuid4()
    collector = Collector()
    first_app.submit(
        connection_id=first_connection,
        player_name="Alice",
        conversation_id=None,
        text="A1",
        sink=collector,
    )
    await collector.wait_terminal(1)
    old_conversation = first_app.active_conversation(first_connection, "Alice")
    assert old_conversation
    await first_app.shutdown()

    # A brand-new connection starts with a brand-new empty conversation; it
    # does not inherit the previous connection's history.
    seen.clear()
    second_app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    second_connection = uuid4()
    second_collector = Collector()
    second_app.submit(
        connection_id=second_connection,
        player_name="Alice",
        conversation_id=None,
        text="A2",
        sink=second_collector,
    )
    await second_collector.wait_terminal(1)
    assert seen[0] == ["A2"]
    assert second_app.active_conversation(second_connection, "Alice") != old_conversation

    # Explicit ``resume`` restores the old conversation and its history.
    resumed = await second_app.session(
        connection_id=second_connection,
        player_name="Alice",
        action="resume",
        conversation_id=old_conversation,
    )
    assert resumed.ok
    seen.clear()
    third_collector = Collector()
    second_app.submit(
        connection_id=second_connection,
        player_name="Alice",
        conversation_id=None,
        text="A3",
        sink=third_collector,
    )
    await third_collector.wait_terminal(1)
    assert seen[0] == ["A1", "A3"]

    stored = ConversationStore(settings.storage.conversations_dir).load(
        "Alice", old_conversation
    )
    assert _user_texts(stored) == ["A1", "A3"]
    await second_app.shutdown()


@pytest.mark.asyncio
async def test_jsonl_keeps_full_history(tmp_path: Path) -> None:
    seen: list[list[str]] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        seen.append(_user_texts(messages))
        yield "ok"

    settings = _settings(
        tmp_path,
        compaction={"enabled": False},
    )
    app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    connection_id = uuid4()
    for prompt in ("A1", "A2", "A3"):
        collector = Collector()
        app.submit(
            connection_id=connection_id,
            player_name="Alice",
            conversation_id=None,
            text=prompt,
            sink=collector,
        )
        await collector.wait_terminal(1)

    conversation = app.active_conversation(connection_id, "Alice")
    assert conversation
    store = ConversationStore(settings.storage.conversations_dir)
    # JSONL 保留完整轮次；压缩关闭时历史原样送入模型，不做任何裁剪。
    assert [entry["message_count"] for entry in store.list("Alice")] == [3]
    assert _user_texts(store.load("Alice", conversation)) == ["A1", "A2", "A3"]
    assert seen[-1] == ["A1", "A2", "A3"]
    await app.shutdown()


@pytest.mark.asyncio
async def test_compaction_enabled_does_not_hard_cap_turns(tmp_path: Path) -> None:
    """启用压缩时未超阈值的历史不被截断：没有轮数硬上限。"""

    seen: list[list[str]] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[str, DeltaToolCall]]:
        seen.append(_user_texts(messages))
        yield "ok"

    settings = _settings(
        tmp_path,
        compaction={"enabled": True},
    )
    app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    connection_id = uuid4()
    for prompt in ("A1", "A2", "A3"):
        collector = Collector()
        app.submit(
            connection_id=connection_id,
            player_name="Alice",
            conversation_id=None,
            text=prompt,
            sink=collector,
        )
        await collector.wait_terminal(1)

    # 预算充足（默认 context_window 足够大），不触发压缩，也不按轮数硬截断：
    # 第三轮能看到全部历史 A1/A2/A3。
    assert seen[-1] == ["A1", "A2", "A3"]
    await app.shutdown()


@pytest.mark.asyncio
async def test_application_compacts_and_persists_summary(tmp_path: Path) -> None:
    """端到端：超预算触发压缩 → 落 summary 行 → 下一轮 load 复用它（不重复压缩）。"""

    seen: list[list[ModelMessage]] = []

    def nonstream(messages: Any, info: Any) -> ModelResponse:
        # 摘要模型（compact_now 走非流式 request）返回一段摘要。
        return ModelResponse(parts=[TextPart(content="SUMMARY-OF-EARLY-TURNS")])

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        seen.append(list(messages))
        yield "ok"

    def factory(config: Any) -> FunctionModel:
        return FunctionModel(function=nonstream, stream_function=stream, model_name=config.model)

    settings = Settings.model_validate(
        {
            "providers": {
                "default": "main",
                "main": {
                    "protocol": "openai-chat-completions",
                    "model": "test-model",
                    # 留出当前系统指令和可用能力说明的空间，同时让这组历史超过预算。
                    "context_window": 1800,
                },
            },
            "agent": {
                "system_prompt_file": _short_prompt(tmp_path),
                "context_output_reserve_tokens": 0,
                "compaction": {
                    "enabled": True,
                    "notify_in_game": False,
                    "summary_max_tokens": 100,
                    "trigger_tokens": 250,
                    "keep_ratio": 0.5,
                },
            },
            "storage": {"conversations_dir": str(tmp_path / "conversations")},
        }
    )
    app = AgentApplication(settings, FakeSnapshotGateway(), model_factory=factory)
    connection_id = uuid4()
    prompts = [f"A{i}-" + "x" * 600 for i in range(1, 8)]
    for prompt in prompts:
        collector = Collector()
        app.submit(
            connection_id=connection_id,
            player_name="Alice",
            conversation_id=None,
            text=prompt,
            sink=collector,
        )
        await collector.wait_terminal(1)

    conversation = app.active_conversation(connection_id, "Alice")
    assert conversation
    path = ConversationStore(settings.storage.conversations_dir)._conversation_path(
        "Alice", conversation
    )
    lines = path.read_text(encoding="utf-8").splitlines()
    # 至少写入过一条 summary 行；所有 turn 行都还在（未被改写删除）。
    assert any('"kind": "summary"' in line for line in lines)
    turn_users = [json.loads(line).get("user") for line in lines if '"kind": "turn"' in line]
    assert turn_users == prompts
    # 最后一轮模型看到的历史里含摘要正文（压缩生效并被复用）。
    has_summary = any(
        isinstance(part, CompactionPart) and "SUMMARY-OF-EARLY-TURNS" in (part.content or "")
        for message in seen[-1]
        for part in getattr(message, "parts", ())
    )
    assert has_summary
    await app.shutdown()


@pytest.mark.asyncio
async def test_compaction_disabled_passes_history_unchanged(tmp_path: Path) -> None:
    """压缩关闭时即使窗口很小也不裁剪：历史原样送入模型。"""

    seen: list[list[str]] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        seen.append(_user_texts(messages))
        yield "ok"

    settings = Settings.model_validate(
        {
            "providers": {
                "default": "main",
                "main": {
                    "protocol": "openai-chat-completions",
                    "model": "test-model",
                    "context_window": 30,
                },
            },
            "agent": {
                "context_output_reserve_tokens": 0,
                "compaction": {"enabled": False},
            },
            "storage": {"conversations_dir": str(tmp_path / "conversations")},
        }
    )
    app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    connection_id = uuid4()
    for prompt in ("A1", "A2", "A3", "A4"):
        collector = Collector()
        app.submit(
            connection_id=connection_id,
            player_name="Alice",
            conversation_id=None,
            text=prompt,
            sink=collector,
        )
        await collector.wait_terminal(1)

    # 关闭压缩后没有第二层裁剪：模型看到全部历史。
    assert seen[-1] == ["A1", "A2", "A3", "A4"]
    await app.shutdown()


def _short_prompt(tmp_path: Path) -> str:
    """极短系统提示词，让小 context_window 也有正的压缩预算。"""

    path = tmp_path / "system.md"
    path.write_text("sys", encoding="utf-8")
    return str(path)


def _compaction_settings(
    tmp_path: Path,
    *,
    context_window: int,
    trigger_tokens: int,
    system_prompt_file: str,
) -> Settings:
    return Settings.model_validate(
        {
            "providers": {
                "default": "main",
                "main": {
                    "protocol": "openai-chat-completions",
                    "model": "test-model",
                    "context_window": context_window,
                },
            },
            "agent": {
                "system_prompt_file": system_prompt_file,
                "context_output_reserve_tokens": 0,
                "compaction": {
                    "enabled": True,
                    "notify_in_game": False,
                    "summary_max_tokens": 100,
                    "trigger_tokens": trigger_tokens,
                    "keep_ratio": 0.5,
                },
            },
            "storage": {"conversations_dir": str(tmp_path / "conversations")},
        }
    )


@pytest.mark.asyncio
async def test_compaction_under_threshold_makes_no_llm_call(tmp_path: Path) -> None:
    """AC3：未超阈值时压缩模型一次都不调用，历史原样送入。"""

    summary_calls: list[Any] = []
    seen: list[list[str]] = []

    def nonstream(messages: Any, info: Any) -> ModelResponse:
        summary_calls.append(messages)
        return ModelResponse(parts=[TextPart(content="SUMMARY")])

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        seen.append(_user_texts(messages))
        yield "ok"

    def factory(config: Any) -> FunctionModel:
        return FunctionModel(
            function=nonstream, stream_function=stream, model_name=config.model
        )

    app = AgentApplication(
        _settings(tmp_path), FakeSnapshotGateway(), model_factory=factory
    )
    connection_id = uuid4()
    for prompt in ("A1", "A2", "A3"):
        collector = Collector()
        app.submit(
            connection_id=connection_id,
            player_name="Alice",
            conversation_id=None,
            text=prompt,
            sink=collector,
        )
        await collector.wait_terminal(1)

    assert summary_calls == []
    assert seen[-1] == ["A1", "A2", "A3"]
    await app.shutdown()


@pytest.mark.asyncio
async def test_compaction_does_not_retrigger_after_success(tmp_path: Path) -> None:
    """AC5：压缩成功后总量回落到阈值以下，连续两轮不会再次触发。"""

    summary_calls: list[Any] = []

    def nonstream(messages: Any, info: Any) -> ModelResponse:
        summary_calls.append(messages)
        return ModelResponse(parts=[TextPart(content="SUMMARY-OF-EARLY-TURNS")])

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        yield "ok"

    def factory(config: Any) -> FunctionModel:
        return FunctionModel(
            function=nonstream, stream_function=stream, model_name=config.model
        )

    settings = _compaction_settings(
        tmp_path,
        context_window=500,
        trigger_tokens=300,
        system_prompt_file=_short_prompt(tmp_path),
    )
    app = AgentApplication(settings, FakeSnapshotGateway(), model_factory=factory)
    connection_id = uuid4()
    # 每轮约 30 token：第 10 轮左右越过 300，之后两轮仍在阈值以下。
    for i in range(1, 13):
        collector = Collector()
        app.submit(
            connection_id=connection_id,
            player_name="Alice",
            conversation_id=None,
            text=f"A{i}-" + "x" * 80,
            sink=collector,
        )
        await collector.wait_terminal(1)

    assert len(summary_calls) == 1
    await app.shutdown()


@pytest.mark.asyncio
async def test_compaction_failure_emergency_trims_without_persisting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC6：摘要模型抛错时本轮仍运行，历史裁到硬预算，审计 emergency_trim，无 summary 行。"""

    steps: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        "services.agent.application.record_step_event",
        lambda request_id, event_type, payload: steps.append(
            (event_type, dict(payload))
        ),
    )
    seen: list[list[str]] = []

    def nonstream(messages: Any, info: Any) -> ModelResponse:
        raise RuntimeError("summary provider down")

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        seen.append(_user_texts(messages))
        yield "ok"

    def factory(config: Any) -> FunctionModel:
        return FunctionModel(
            function=nonstream, stream_function=stream, model_name=config.model
        )

    settings = _compaction_settings(
        tmp_path,
        context_window=200,
        trigger_tokens=60,
        system_prompt_file=_short_prompt(tmp_path),
    )
    app = AgentApplication(settings, FakeSnapshotGateway(), model_factory=factory)
    connection_id = uuid4()
    prompts = [f"A{i}-" + "x" * 80 for i in range(1, 13)]
    for prompt in prompts:
        collector = Collector()
        app.submit(
            connection_id=connection_id,
            player_name="Alice",
            conversation_id=None,
            text=prompt,
            sink=collector,
        )
        await collector.wait_terminal(1)
        # 压缩失败不改变本轮终态。
        assert isinstance(collector.terminals()[-1], RunCompleted)

    # 紧急裁剪把历史压到硬预算内：没有看到全部 12 轮。
    assert 0 < len(seen[-1]) < len(prompts)
    assert seen[-1][-1] == prompts[-1]

    failed = [payload for name, payload in steps if name == "step.compaction_failed"]
    assert failed
    assert all(payload["fallback"] == "emergency_trim" for payload in failed)
    started = [payload for name, payload in steps if name == "step.compaction_started"]
    assert started
    assert all("threshold" in payload and "keep_tokens" in payload for payload in started)

    # 失败不写 summary 行，也不改写已有 turn 行。
    conversation = app.active_conversation(connection_id, "Alice")
    assert conversation
    path = ConversationStore(settings.storage.conversations_dir)._conversation_path(
        "Alice", conversation
    )
    lines = path.read_text(encoding="utf-8").splitlines()
    assert not any('"kind": "summary"' in line for line in lines)
    turn_users = [
        json.loads(line).get("user") for line in lines if '"kind": "turn"' in line
    ]
    assert turn_users == prompts
    await app.shutdown()


@pytest.mark.asyncio
async def test_compaction_discards_stale_summary_and_reloads_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _compaction_settings(tmp_path, context_window=1800, trigger_tokens=10,
                                    system_prompt_file=_short_prompt(tmp_path))
    app = AgentApplication(settings, FakeSnapshotGateway())
    model = FunctionModel(lambda messages, info: ModelResponse(parts=[TextPart("ok")]))
    store = app._store
    for i in (1, 3, 5):
        store.append_turn("Alice", "c", run_id=str(i), user=str(i), assistant=str(i + 1), usage=None,
                          messages=[ModelRequest(parts=[UserPromptPart(str(i))], instructions="old"),
                                    ModelResponse(parts=[TextPart(str(i + 1))])])
    tail = store.load("Alice", "c")[-2:]
    pair: list[ModelMessage] = [
        ModelResponse(parts=[ToolCallPart("probe", {}, tool_call_id="7")]),
        ModelRequest(parts=[ToolReturnPart("probe", "8", tool_call_id="7")]),
    ]

    async def compact(history: list[ModelMessage], **kwargs: Any) -> CompactionOutcome:
        if len(history) == 6:
            store.append_turn("Alice", "c", run_id="7", user="7", assistant="8", usage=None, messages=pair)
        summary = ModelRequest(parts=[CompactionPart(content="前四条")])
        return CompactionOutcome(history=[summary, *history[4:]], status="summarized",
                                 kept_messages=len(history) - 4, covered_turns=2)

    monkeypatch.setattr("services.agent.application.maybe_compact", compact)
    try:
        for attempt in range(2):
            stored = store.load("Alice", "c")
            history, needs_budget_check = await app._maybe_compact_history(
                history=prepare_history(stored, skills={}), stored_history=stored, skills={}, model=model,
                model_settings=None, config=settings.provider(), provider_label="main",
                conversation="c", response_id=str(attempt), sink=Collector(), player_name="Alice",
            )
            assert needs_budget_check is (attempt == 0)
            disk = store.load("Alice", "c")
            assert len(disk) == (8 if attempt == 0 else 5)
            assert disk[-4:] == [*tail, *pair]
            assert history == prepare_history(disk, skills={})
            assert all(disk.count(message) == 1 for message in [*tail, *pair])
    finally:
        await app.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(("added_size", "reminder_size", "first_kept"), [
    (100, 0, 1), (650, 0, 3), (100, 230, 3),
])
async def test_compaction_conflict_first_request_budget(
    tmp_path: Path, added_size: int, reminder_size: int, first_kept: int,
) -> None:
    settings = _compaction_settings(tmp_path, context_window=1800, trigger_tokens=900,
                                    system_prompt_file=_short_prompt(tmp_path))
    connection = uuid4()
    store = ConversationStore(settings.storage.conversations_dir)
    seen: list[list[ModelMessage]] = []
    reminders = [Reminder("test", "提" * reminder_size, durability="durable")] if reminder_size else []
    for i in (1, 3, 5):
        store.append_turn("Alice", "c", run_id=str(i), user=str(i), assistant=str(i + 1), usage=None,
                          messages=[ModelRequest(parts=[UserPromptPart(str(i))]),
                                    ModelResponse(parts=[TextPart(str(i + 1) + "答" * 500)])])

    def summarize(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        store.append_turn("Alice", "c", run_id="7", user="7", assistant="8", usage=None,
                          reminders=reminders, messages=[
                              ModelRequest(parts=[UserPromptPart("7")]),
                              ModelResponse(parts=[ToolCallPart("probe", {}, tool_call_id="pair")]),
                              ModelRequest(parts=[ToolReturnPart("probe", "结果", tool_call_id="pair")]),
                              ModelResponse(parts=[TextPart("8" + "答" * added_size)]),
                          ])
        return ModelResponse(parts=[TextPart("过期摘要")])

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        seen.append(list(messages))
        yield "ok"

    app = AgentApplication(settings, FakeSnapshotGateway(), model_factory=lambda config: FunctionModel(
        function=summarize, stream_function=stream, model_name=config.model,
    ))
    sink = Collector()
    try:
        app.submit(connection_id=connection, player_name="Alice", conversation_id="c", text="9", sink=sink)
        await sink.wait_terminal(1)
        assert isinstance(sink.terminals()[0], RunCompleted) and len(seen) == 1
        history = seen[0][:-1]
        budget = token_budget(context_window=1800, output_reserve=0, instructions="sys",
                              reserve_text=build_reminder_text(reminders, max_tokens=2048) or "")
        assert estimate_tokens(history) <= budget
        disk = store.load("Alice", "c")
        assert _user_texts(disk) == ["1", "3", "5", "7", "9"]
        # 当前轮可能另有工具可用性变更消息，按玩家轮次划分历史边界。
        assert split_turns(history) == split_turns(disk[first_kept - 1:])[:-1]
        assert [part.tool_call_id for message in history for part in message.parts
                if isinstance(part, (ToolCallPart, ToolReturnPart))] == ["pair", "pair"]
        lines = store._conversation_path("Alice", "c").read_text("utf-8").splitlines()
        assert [json.loads(line)["kind"] for line in lines] == ["meta", *["turn"] * 5]
    finally:
        await app.shutdown()


@pytest.mark.asyncio
async def test_compaction_skipped_closes_audit_cycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """策略原样返回时记为 skipped：不写 summary 行、不记失败，审计周期仍以 finished 收尾。"""

    steps: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        "services.agent.application.record_step_event",
        lambda request_id, event_type, payload: steps.append(
            (event_type, dict(payload))
        ),
    )

    async def skipped(history: Any, **kwargs: Any) -> CompactionOutcome:
        return CompactionOutcome(history=list(history), status="skipped")

    monkeypatch.setattr("services.agent.application.maybe_compact", skipped)

    settings = _compaction_settings(
        tmp_path,
        context_window=200,
        trigger_tokens=10,
        system_prompt_file=_short_prompt(tmp_path),
    )

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        yield "ok"

    app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    history = [message for index in range(4) for message in _turn(index)]
    result, emergency = await app._maybe_compact_history(
        history=history, stored_history=history, skills={},
        model=app._model_for(settings.provider("main"), "main"),
        model_settings=None,
        config=settings.provider("main"),
        provider_label="main",
        conversation="c1",
        response_id="r1",
        sink=Collector(),
        player_name="Alice",
    )

    # 原历史返回，不触发紧急裁剪。
    assert result == history
    assert emergency is False
    names = [name for name, _ in steps]
    assert "step.compaction_failed" not in names
    assert names.count("step.compaction_started") == 1
    finished = [payload for name, payload in steps if name == "step.compaction_finished"]
    assert len(finished) == 1
    assert finished[0]["skipped"] is True
    assert finished[0]["t1"] >= finished[0]["t0"]
    await app.shutdown()


# ---------------------------------------------------------------------------
# 回合中途消息（steering / queue）
# ---------------------------------------------------------------------------


class BlockingSnapshotGateway(FakeSnapshotGateway):
    """工具执行期间停住，给测试留出提交第二条消息的窗口。"""

    def __init__(self, entered: asyncio.Event, release: asyncio.Event) -> None:
        super().__init__()
        self._entered = entered
        self._release = release

    async def fetch_player_snapshot(
        self, connection_id: UUID, player_name: str
    ) -> PlayerSnapshotOutcome:
        self._entered.set()
        await self._release.wait()
        return await super().fetch_player_snapshot(connection_id, player_name)


@pytest.mark.asyncio
async def test_world_identity_prefetch_is_shared_until_disconnect(tmp_path: Path) -> None:
    release = asyncio.Event()
    calls: list[UUID] = []
    world = str(uuid4())
    cid = uuid4()

    class Snapshots(FakeSnapshotGateway):
        async def world_identity(self, connection_id: UUID) -> str:
            calls.append(connection_id)
            await release.wait()
            return world

    app = AgentApplication(_settings(tmp_path), Snapshots())
    assert app.world_id_nowait(cid) is None
    assert app.world_id_nowait(cid) is None
    release.set()
    assert await app._resolve_world(cid) == world
    assert app.world_id_nowait(cid) == world
    assert calls == [cid]
    await app.cancel_connection(cid)
    assert app.world_id_nowait(cid) is None
    await app.shutdown()


@pytest.mark.asyncio
async def test_private_follow_up_does_not_steer_public_run(tmp_path: Path) -> None:
    entered, release = asyncio.Event(), asyncio.Event()

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        prompt = _last_user_text(messages)
        if prompt == "公开提问":
            entered.set()
            await release.wait()
        yield f"回答：{prompt}"

    app = AgentApplication(
        _settings(tmp_path), FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    cid = uuid4()
    public, private = Collector(), Collector()
    app.submit(
        connection_id=cid, player_name="Alice", conversation_id=None,
        text="公开提问", sink=public, is_public=True,
    )
    await asyncio.wait_for(entered.wait(), 5)
    second = app.submit(
        connection_id=cid, player_name="Alice", conversation_id=None,
        text="私人补充", sink=private,
    )
    release.set()
    assert second.reason == "ACCEPTED"
    await private.wait_terminal(1)
    assert public.terminals()[0].text == "回答：公开提问"
    assert private.terminals()[0].text == "回答：私人补充"
    await app.shutdown()


@pytest.mark.asyncio
async def test_steer_mode_injects_second_message_into_active_run(
    tmp_path: Path,
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    requests: list[list[ModelMessage]] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        requests.append(list(messages))
        if _last_tool_return(messages) is None:
            yield {
                0: DeltaToolCall(
                    name="get_player_snapshot", json_args="{}", tool_call_id="call-1"
                )
            }
            return
        yield "已按补充内容继续。"

    settings = _settings(tmp_path)
    app = AgentApplication(
        settings,
        BlockingSnapshotGateway(entered, release),
        model_factory=_model_factory(stream),
    )
    connection_id = uuid4()
    collector = Collector()
    first = app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="原始任务",
        sink=collector,
    )
    assert first.accepted is True
    assert first.reason == "ACCEPTED"
    await asyncio.wait_for(entered.wait(), 5)

    steer_sink = Collector()
    second = app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="STEER: 改用另一扇门",
        provider_name="main",
        sink=steer_sink,
    )
    assert second.accepted is True
    assert second.reason == "STEERED"
    assert second.response_id is None

    release.set()
    await collector.wait_terminal(1)
    await _wait_until(lambda: any(isinstance(e, Notice) for e in steer_sink.events))

    # 不产生新一轮：只有一个终态，response_id 不变。
    assert len(collector.terminals()) == 1
    terminal = collector.terminals()[0]
    assert isinstance(terminal, RunCompleted)
    assert terminal.response_id == first.response_id
    assert any("已加入当前回合" in event.text for event in steer_sink.events if isinstance(event, Notice))

    # 模型在下一次请求里看到了中途消息，且它随本轮 JSONL 落盘。
    assert "STEER: 改用另一扇门" in _user_texts(requests[-1])
    store = ConversationStore(settings.storage.conversations_dir)
    entries = store.list("Alice")
    assert len(entries) == 1
    conversation = str(entries[0]["conversation_id"])
    assert "STEER: 改用另一扇门" in _user_texts(store.load("Alice", conversation))
    await app.shutdown()


@pytest.mark.asyncio
async def test_queue_mode_keeps_mid_turn_message_as_separate_turn(
    tmp_path: Path,
) -> None:
    started = asyncio.Event()
    gate = asyncio.Event()

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        prompt = _last_user_text(messages)
        if prompt == "第一轮":
            started.set()
            await gate.wait()
        yield f"答复:{prompt}"

    settings = _settings(tmp_path, mid_turn={"mode": "queue"})
    app = AgentApplication(
        settings, FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    connection_id = uuid4()
    first = Collector()
    first_result = app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="第一轮",
        sink=first,
    )
    await asyncio.wait_for(started.wait(), 5)

    second = Collector()
    second_result = app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="第二轮",
        sink=second,
    )
    assert second_result.accepted is True
    assert second_result.reason == "ACCEPTED"
    assert second_result.response_id
    assert second_result.response_id != first_result.response_id

    gate.set()
    await first.wait_terminal(1)
    await second.wait_terminal(1)

    store = ConversationStore(settings.storage.conversations_dir)
    entries = store.list("Alice")
    assert len(entries) == 1
    assert entries[0]["message_count"] == 2
    conversation = str(entries[0]["conversation_id"])
    assert _user_texts(store.load("Alice", conversation)) == ["第一轮", "第二轮"]
    await app.shutdown()


@pytest.mark.asyncio
async def test_steer_capacity_returns_busy(tmp_path: Path) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        if _last_tool_return(messages) is None:
            yield {
                0: DeltaToolCall(
                    name="get_player_snapshot", json_args="{}", tool_call_id="call-1"
                )
            }
            return
        yield "ok"

    settings = _settings(tmp_path, max_pending_per_player=2)
    app = AgentApplication(
        settings,
        BlockingSnapshotGateway(entered, release),
        model_factory=_model_factory(stream),
    )
    connection_id = uuid4()
    collector = Collector()
    app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="原始任务",
        sink=collector,
    )
    await asyncio.wait_for(entered.wait(), 5)

    first = app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="S1",
        sink=Collector(),
    )
    assert first.reason == "STEERED"
    # 运行中的一轮 + 已排队的一条已经占满 max_pending_per_player。
    second = app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="S2",
        sink=Collector(),
    )
    assert second.accepted is False
    assert second.reason == "BUSY"

    release.set()
    await collector.wait_terminal(1)
    await app.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("disconnect", [False, True])
async def test_stop_discards_pending_steer_without_new_turn(
    tmp_path: Path, disconnect: bool,
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    requests: list[str] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        requests.append(_last_user_text(messages))
        if _last_tool_return(messages) is None:
            yield {
                0: DeltaToolCall(
                    name="get_player_snapshot", json_args="{}", tool_call_id="call-1"
                )
            }
            return
        yield "ok"

    settings = _settings(tmp_path)
    app = AgentApplication(
        settings,
        BlockingSnapshotGateway(entered, release),
        model_factory=_model_factory(stream),
    )
    connection_id = uuid4()
    collector = Collector()
    app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="原始任务",
        sink=collector,
    )
    await asyncio.wait_for(entered.wait(), 5)
    steered = app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="STEER: 还没送达",
        sink=Collector(),
    )
    assert steered.reason == "STEERED"

    if disconnect:
        await app.cancel_connection(connection_id)
    else:
        assert app.request_stop(connection_id, "Alice") is True
        await collector.wait_terminal(1)
        terminal = collector.terminals()[0]
        assert isinstance(terminal, RunFailed)
        assert terminal.code == "CANCELLED"

    await _wait_until(lambda: not app._steer_inboxes)
    await asyncio.sleep(0.05)
    # 残留的 steer 消息被丢弃，不会自动开启新一轮。
    assert requests == ["原始任务"]
    store = ConversationStore(settings.storage.conversations_dir)
    assert [entry["message_count"] for entry in store.list("Alice")] == [1]
    await app.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("buffered", [False, True])
async def test_stop_then_immediate_same_provider_submit(tmp_path: Path, buffered: bool) -> None:
    streaming, release = asyncio.Event(), asyncio.Event()
    requests: list[str] = []

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        requests.append([t for t in _user_texts(messages) if not t.startswith("<system>")][-1])
        if requests == ["A"]:
            yield "partial"
            streaming.set()
            await release.wait()
        yield "ok"

    app = AgentApplication(
        _settings(tmp_path, max_pending_per_player=2), FakeSnapshotGateway(),
        model_factory=_model_factory(stream),
    )
    connection, original, follow_up = uuid4(), Collector(), Collector()
    try:
        app.submit(connection_id=connection, player_name="Alice", conversation_id=None,
                   text="A", sink=original)
        await asyncio.wait_for(streaming.wait(), 5)
        if buffered:
            assert app.submit(
                connection_id=connection, player_name="Alice", conversation_id=None,
                text="B", sink=Collector(),
            ).reason == "STEERED"
        assert app.request_stop(connection, "Alice")
        result = app.submit(
            connection_id=connection, player_name="Alice", conversation_id=None,
            text="E", provider_name="main", sink=follow_up,
        )
        assert result.reason == "ACCEPTED"
        await original.wait_terminal(1)
        await follow_up.wait_terminal(1)
        assert original.terminals()[0].code == "CANCELLED"
        assert isinstance(follow_up.terminals()[0], RunCompleted)
        assert follow_up.terminals()[0].response_id == result.response_id
        assert requests == ["A", "E"]
    finally:
        release.set()
        await app.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", [False, True])
async def test_queued_provider_order_after_steer_consumed(tmp_path: Path, stop: bool) -> None:
    first, consumed = asyncio.Event(), asyncio.Event()
    proceed, release = asyncio.Event(), asyncio.Event()
    requests: list[str] = []

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        prompt = [t for t in _user_texts(messages) if not t.startswith("<system>")][-1]
        requests.append(prompt)
        if prompt == "A":
            first.set()
            await proceed.wait()
        elif prompt == "B":
            consumed.set()
            await release.wait()
        yield "ok"

    settings = _settings(tmp_path)
    settings.auth.admins = ["Alice"]
    settings.providers.instances["other"] = settings.provider().model_copy()
    app = AgentApplication(settings, FakeSnapshotGateway(), model_factory=_model_factory(stream))
    connection, sink = uuid4(), Collector()

    def submit(text: str, provider: str = "main") -> str:
        return app.submit(
            connection_id=connection, player_name="Alice", conversation_id=None,
            text=text, provider_name=provider, sink=sink,
        ).reason

    try:
        assert submit("A") == "ACCEPTED"
        await asyncio.wait_for(first.wait(), 5)
        assert submit("B") == "STEERED"
        assert submit("C", "other") == "ACCEPTED"
        proceed.set()
        await asyncio.wait_for(consumed.wait(), 5)
        assert submit("D", "other") == "ACCEPTED"
        if stop:
            assert app.request_stop(connection, "Alice")
        release.set()
        if stop:
            follow_up = Collector()
            assert app.submit(
                connection_id=connection, player_name="Alice", conversation_id=None,
                text="E", provider_name="other", sink=follow_up,
            ).accepted
            await follow_up.wait_terminal(1)
        else:
            await sink.wait_terminal(3)
        assert requests == (["A", "B", "E"] if stop else ["A", "B", "C", "D"])
    finally:
        proceed.set()
        release.set()
        await asyncio.wait_for(app.shutdown(), 5)


@pytest.mark.asyncio
@pytest.mark.parametrize("window", ["running", "terminal", "append"])
@pytest.mark.parametrize("capacity", [2, 3])
async def test_residual_steer_precedes_later_submit(
    tmp_path: Path, window: str, capacity: int, monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = uuid4()
    entered, release = asyncio.Event(), asyncio.Event()
    requests: list[str] = []
    submissions: list[str] = []

    class FirstSink(Collector):
        async def __call__(self, event: Any) -> None:
            if window == "terminal" and isinstance(event, RunFailed):
                entered.set()
                await release.wait()
            await super().__call__(event)

    async def run(agent: Any, *, prompt: str, **kwargs: Any) -> RunOutcome:
        requests.append(prompt)
        if prompt == "A":
            result = app.submit(
                connection_id=connection, player_name="Alice", conversation_id=None,
                text="B", provider_name="main", sink=Collector(),
            )
            submissions.append(result.reason)
            if window == "running":
                entered.set()
                await release.wait()
                raise RuntimeError("offline failure")
            if window == "terminal":
                return RunOutcome.failed("LLM_ERROR", "offline failure")
        return RunOutcome(success=True, text="ok")

    monkeypatch.setattr("services.agent.application.run_agent", run)
    if window == "append":
        loop = asyncio.get_running_loop()
        append = ConversationStore.append_turn

        def blocking_append(store: ConversationStore, *args: Any, **kwargs: Any) -> None:
            if kwargs["user"] == "A":
                loop.call_soon_threadsafe(entered.set)
                asyncio.run_coroutine_threadsafe(release.wait(), loop).result(5)
            append(store, *args, **kwargs)

        monkeypatch.setattr(ConversationStore, "append_turn", blocking_append)

    settings = _settings(tmp_path, max_pending_per_player=capacity)
    # 同模型的两个命名实例也必须隔离。
    settings.auth.admins = ["Alice"]
    settings.providers.instances["other"] = settings.provider().model_copy()
    app = AgentApplication(
        settings, FakeSnapshotGateway(),
        model_factory=lambda config: FunctionModel(lambda *_: ModelResponse(parts=[TextPart("ok")])),
    )
    first, later = FirstSink(), Collector()
    try:
        app.submit(connection_id=connection, player_name="Alice", conversation_id=None,
                   text="A", sink=first)
        await asyncio.wait_for(entered.wait(), 5)
        assert submissions == ["STEERED"]
        result = app.submit(
            connection_id=connection, player_name="Alice", conversation_id=None,
            text="C", provider_name="other" if window == "running" else None, sink=later,
        )
        assert result.reason == ("BUSY" if capacity == 2 else "ACCEPTED")
        release.set()
        await first.wait_terminal(2)
        if capacity == 3:
            await later.wait_terminal(1)
            assert later.terminals()[0].response_id == result.response_id
        assert requests == (["A", "B"] if capacity == 2 else ["A", "B", "C"])
    finally:
        release.set()
        await app.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", [False, True], ids=["switch-provider", "stop"])
async def test_residual_steer_during_slow_cleanup(tmp_path: Path, stop: bool) -> None:
    cleanup_started, release = asyncio.Event(), asyncio.Event()
    resumed, continue_run = asyncio.Event(), asyncio.Event()
    requests: list[tuple[str, list[str]]] = []
    submissions: list[str] = []
    connection = uuid4()
    sink = Collector()

    class SlowCleanup(DynamicCodeBinding):
        async def cleanup(self, player_name: str, request_id: str) -> DynamicCodeOutcome:
            if not cleanup_started.is_set():
                cleanup_started.set()
                await release.wait()
            return await super().cleanup(player_name, request_id)

    def factory(config: Any) -> FunctionModel:
        async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
            texts = [t for t in _user_texts(messages) if not t.startswith("<system>")]
            requests.append((config.model, texts))
            if texts == ["first"]:
                result = app.submit(connection_id=connection, player_name="Alice", conversation_id=None,
                                    text="pending", provider_name="other", sink=sink)
                submissions.append(result.reason)
                raise RuntimeError("offline failure")
            if texts == ["first", "pending"] and not stop:
                resumed.set()
                await continue_run.wait()
            yield "ok"

        return FunctionModel(stream_function=stream, model_name=config.model)

    settings = _settings(tmp_path)
    settings.auth.admins = ["Alice"]
    settings.providers.instances["other"] = settings.provider().model_copy(update={"model": "other-model"})
    app = AgentApplication(settings, FakeSnapshotGateway(), dynamic_code=SlowCleanup(), model_factory=factory)
    try:
        app.submit(connection_id=connection, player_name="Alice", conversation_id=None,
                   text="first", provider_name="other", sink=sink)
        await asyncio.wait_for(cleanup_started.wait(), 5)
        assert submissions == ["STEERED"]
        assert isinstance(sink.terminals()[0], RunFailed)
        if not stop:
            await asyncio.wait_for(resumed.wait(), 1)
        second = app.submit(connection_id=connection, player_name="Alice", conversation_id=None,
                            text="second", sink=Collector())
        assert second.reason == "ACCEPTED"
        if stop:
            assert app.request_stop(connection, "Alice")
        else:
            continue_run.set()
            await _wait_until(lambda: any(model == "test-model" for model, _ in requests), timeout=1)
        release.set()
        await _wait_until(lambda: not app._tasks)
        expected = [("other-model", ["first"])]
        if not stop:
            expected.extend([("other-model", ["first", "pending"]), ("test-model", ["first", "pending", "second"])])
        assert requests == expected
    finally:
        release.set()
        await app.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
async def test_residual_steer_is_requeued_after_completion(
    tmp_path: Path, fail: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[str] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        texts = _user_texts(messages)
        requests.append(next(text for text in reversed(texts) if not text.startswith("<system>")))
        if fail and len(requests) == 1:
            raise RuntimeError("offline failure")
        yield "ok"

    async def run_with_residual(*args: Any, **kwargs: Any) -> RunOutcome:
        outcome = await run_agent(*args, **kwargs)
        if kwargs["prompt"] == "第一轮":
            # 最后一次模型请求已结束，尚未交还应用层；补充不可能再被本轮取走。
            result = app.submit(
                connection_id=connection_id, player_name="Alice", conversation_id=None,
                text="残留的中途消息", provider_name="other", sink=Collector(),
            )
            submissions.append(result.reason)
        return outcome

    submissions: list[str] = []
    monkeypatch.setattr("services.agent.application.run_agent", run_with_residual)
    models: list[str] = []

    def factory(config: Any) -> FunctionModel:
        models.append(config.model)
        return _model_factory(stream)(config)

    settings = _settings(tmp_path)
    settings.auth.admins = ["Alice"]
    settings.providers.instances["other"] = settings.provider().model_copy(update={"model": "other-model"})
    app = AgentApplication(settings, FakeSnapshotGateway(), model_factory=factory)
    connection_id = uuid4()

    class ResidualSink(Collector):
        reset_calls = 0

        def reset(self) -> None:
            self.reset_calls += 1

    sink = ResidualSink()
    app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="第一轮",
        provider_name="other",
        sink=sink,
    )
    await sink.wait_terminal(2)

    assert submissions == ["STEERED"]
    assert requests == ["第一轮", "残留的中途消息"]
    assert models == ["other-model", "other-model"]
    assert sink.reset_calls == 1
    store = ConversationStore(settings.storage.conversations_dir)
    entries = store.list("Alice")
    assert len(entries) == 1
    assert entries[0]["message_count"] == 2
    conversation = str(entries[0]["conversation_id"])
    texts = _user_texts(store.load("Alice", conversation))
    assert texts == requests
    assert app._steer_inboxes == {}
    await app.shutdown()


# ---------------------------------------------------------------------------
# 快照绑定
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_snapshot_binding_unbound_then_bound(tmp_path: Path) -> None:
    reported: list[str] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        returned = _last_tool_return(messages)
        if returned is None:
            yield {0: DeltaToolCall(name="get_player_snapshot", json_args="{}", tool_call_id="call-1")}
            return
        content = returned.content
        assert isinstance(content, dict)
        status = str(content.get("status"))
        reported.append(status)
        yield f"status:{status}"

    binding = SnapshotBinding()
    app = AgentApplication(
        _settings(tmp_path), binding, model_factory=_model_factory(stream)
    )
    connection_id = uuid4()

    unbound = Collector()
    app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="我在哪？",
        sink=unbound,
    )
    await unbound.wait_terminal(1)
    first = unbound.terminals()[0]
    assert isinstance(first, RunCompleted)
    assert first.text == "status:unavailable"

    gateway = FakeSnapshotGateway()
    binding.bind(gateway)
    bound = Collector()
    app.submit(
        connection_id=connection_id,
        player_name="Alice",
        conversation_id=None,
        text="现在呢？",
        sink=bound,
    )
    await bound.wait_terminal(1)
    second = bound.terminals()[0]
    assert isinstance(second, RunCompleted)
    assert second.text == "status:ok"
    assert reported == ["unavailable", "ok"]
    assert gateway.calls == [(connection_id, "Alice")]
    await app.shutdown()


# ---------------------------------------------------------------------------
# 存储
# ---------------------------------------------------------------------------


def test_jsonl_store_numbers_turns_and_ignores_old_json(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    root = settings.storage.conversations_dir
    old_path = root / "Alice" / "default.json"
    old_path.parent.mkdir(parents=True, exist_ok=True)
    old_path.write_text(
        json.dumps({"version": 1, "messages": []}), encoding="utf-8"
    )

    store = ConversationStore(root)
    assert store.load("Alice", "default") == []
    assert store.list("Alice") == []

    first = store.create_conversation("Alice")
    second = store.create_conversation("Alice")
    assert first["numeric_id"] == 1
    assert second["numeric_id"] == 2
    assert store.resolve_numeric("Alice", 2) == second["conversation_id"]

    turn_messages = [
        ModelRequest(parts=[UserPromptPart(content="hi")]),
        ModelResponse(parts=[TextPart(content="ok")]),
    ]
    store.append_turn(
        "Alice",
        str(first["conversation_id"]),
        run_id="r1",
        user="第一轮",
        assistant="回答一",
        usage={"i": 1, "o": 2},
        messages=turn_messages,
    )
    store.append_turn(
        "Alice",
        str(second["conversation_id"]),
        run_id="r2",
        user="第二轮",
        assistant="回答二",
        usage={"i": 3, "o": 4},
        messages=turn_messages,
    )

    # 损坏/半截行被跳过，不影响同一文件里的有效轮次。
    first_path = root / "Alice" / f"{first['conversation_id']}.jsonl"
    # 旧版成功行没有终态字段，读取时仍按正常回答展示。
    meta, legacy = map(json.loads, first_path.read_text(encoding="utf-8").splitlines())
    del legacy["status"], legacy["code"]
    first_path.write_text(json.dumps(meta) + "\n" + json.dumps(legacy) + "\n", encoding="utf-8")
    with first_path.open("a", encoding="utf-8") as handle:
        handle.write("not json\n")
        handle.write(
            json.dumps({"kind": "turn", "version": 1, "messages": "nope"})
            + "\n"
        )

    loaded = store.load("Alice", str(first["conversation_id"]))
    assert _user_texts(loaded) == ["hi"]
    entries = {entry["id"]: entry for entry in store.list("Alice")}
    assert entries[str(first["conversation_id"])]["message_count"] == 1
    assert entries[str(second["conversation_id"])]["message_count"] == 1
    assert entries[str(second["conversation_id"])]["numeric_id"] == 2
    recent = store.recent_turns("Alice", str(first["conversation_id"]), 1)
    assert recent[0]["user"] == "第一轮"
    assert recent[0]["status"] == "ok" and recent[0]["code"] is None
    assert "messages" not in recent[0]

    # 路径穿越被编码为单层安全文件名。
    escaped = store.create_conversation("../escape", "../target")
    files = list(root.rglob("*.jsonl"))
    assert files
    for path in files:
        assert root in path.parents
    assert not (root.parent / "target.jsonl").exists()
    assert escaped["conversation_id"] == "../target"


@pytest.mark.asyncio
async def test_session_actions_manage_conversations(tmp_path: Path) -> None:
    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        yield "ok"

    app = AgentApplication(
        _settings(tmp_path),
        FakeSnapshotGateway(),
        model_factory=_model_factory(stream),
    )
    connection_id = uuid4()
    player = "Alice"

    # 新连接没有默认会话。
    assert app.active_conversation(connection_id, player) is None
    listed = await app.session(
        connection_id=connection_id, player_name=player, action="list"
    )
    assert listed.ok and listed.data is not None
    assert listed.data["conversations"] == []
    assert listed.data["active_conversation_id"] is None

    created = await app.session(
        connection_id=connection_id, player_name=player, action="new"
    )
    assert created.ok and created.data is not None
    first_id = created.data["conversation_id"]
    assert isinstance(first_id, str) and first_id.startswith("c-")
    assert created.data["numeric_id"] == 1
    assert app.active_conversation(connection_id, player) == first_id

    second = await app.session(
        connection_id=connection_id, player_name=player, action="new"
    )
    assert second.ok and second.data is not None
    second_id = second.data["conversation_id"]
    assert second.data["numeric_id"] == 2

    listed = await app.session(
        connection_id=connection_id, player_name=player, action="list"
    )
    assert listed.ok and listed.data is not None
    conversations = listed.data["conversations"]
    assert {item["id"] for item in conversations} == {first_id, second_id}
    active_entry = next(item for item in conversations if item["id"] == second_id)
    assert active_entry["is_active"] is True
    assert active_entry["numeric_id"] == 2

    # resume 同时接受数字 ID 与完整 conversation id。
    resumed = await app.session(
        connection_id=connection_id,
        player_name=player,
        action="resume",
        conversation_id="1",
    )
    assert resumed.ok and resumed.data is not None
    assert resumed.data["conversation_id"] == first_id
    assert app.active_conversation(connection_id, player) == first_id

    resumed = await app.session(
        connection_id=connection_id,
        player_name=player,
        action="resume",
        conversation_id=second_id,
    )
    assert resumed.ok
    assert app.active_conversation(connection_id, player) == second_id

    # clear 等价于 new：开新空会话，旧会话仍可找回。
    cleared = await app.session(
        connection_id=connection_id, player_name=player, action="clear"
    )
    assert cleared.ok and cleared.data is not None
    third_id = cleared.data["conversation_id"]
    assert cleared.data["numeric_id"] == 3
    assert third_id not in {first_id, second_id}
    assert app.active_conversation(connection_id, player) == third_id

    # dispute: 空会话的 history 是 ok + 空 messages。
    history = await app.session(
        connection_id=connection_id,
        player_name=player,
        action="history",
        conversation_id=first_id,
    )
    assert history.ok and history.data is not None
    assert history.data["conversation_id"] == first_id
    assert history.data["messages"] == []

    # 成功一轮后 history 返回 user/assistant 文本。
    collector = Collector()
    app.submit(
        connection_id=connection_id,
        player_name=player,
        conversation_id=None,
        text="你好",
        sink=collector,
    )
    await collector.wait_terminal(1)
    history = await app.session(
        connection_id=connection_id,
        player_name=player,
        action="history",
    )
    assert history.ok and history.data is not None
    roles = [message["role"] for message in history.data["messages"]]
    assert roles == ["user", "assistant"]
    assert history.data["messages"][0]["content"] == "你好"

    invalid = await app.session(
        connection_id=connection_id, player_name=player, action="bogus"
    )
    assert invalid.ok is False
    assert invalid.error_code == "INVALID_ACTION"

    missing = await app.session(
        connection_id=connection_id, player_name=player, action="resume"
    )
    assert missing.ok is False
    assert missing.error_code == "MISSING_CONVERSATION_ID"

    for action in ("resume", "history"):
        not_found = await app.session(
            connection_id=connection_id,
            player_name=player,
            action=action,
            conversation_id="99",
        )
        assert not_found.ok is False
        assert not_found.error_code == "NOT_FOUND"
        assert "#list" in (not_found.error_message or "")
        assert app.active_conversation(connection_id, player) == third_id
    await app.shutdown()


def test_tool_args_detail_compacts_and_truncates() -> None:
    assert (
        _tool_args_detail(ToolCallPart("run_command", args={"command": "say hi"}))
        == '{"command":"say hi"}'
    )
    assert (
        _tool_args_detail(ToolCallPart("run_command", args='{"command": "say hi"}'))
        == '{"command":"say hi"}'
    )
    assert _tool_args_detail(ToolCallPart("get_player_snapshot", args={})) is None
    assert _tool_args_detail(ToolCallPart("run_command", args="not json")) == "not json"

    rendered = _tool_args_detail(
        ToolCallPart("run_command", args={"command": "x" * 200})
    )
    assert rendered is not None
    assert rendered.endswith("…")
    assert len(rendered) <= 61
