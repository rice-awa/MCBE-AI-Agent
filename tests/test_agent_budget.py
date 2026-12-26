"""长程预算的行为证据（FunctionModel，不联网）。

覆盖 ``services/agent/budgets.py`` 与 ``run_agent`` 的三条运行期契约：

* 请求 / 工具上调耗尽 → ``USAGE_LIMIT``，归因与玩家文案可区分，失败轮保留历史；
* ``RunBudget.before_model_request`` 的轮内压缩分支（超阈值才压缩、关闭时不压）；
* ``maintain_lease`` 在整轮运行期间后台续租，退出后停止。

设置 MCBE_LONG_REPLAY=1 可用旧配置实际跨过 180 秒旧时限。
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestContext, ModelRequestParameters
from pydantic_ai.models.function import AgentInfo, DeltaThinkingPart, DeltaToolCall, FunctionModel
from pydantic_ai.tools import RunContext
from pydantic_ai.usage import RunUsage

from config import observability
from config.settings import CompactionConfig, Settings
from services.agent.application import AgentApplication
from services.agent.budgets import RunBudget, maintain_lease
from services.agent.context import estimate_tokens
from services.agent.contracts import (
    PlayerSnapshotOutcome,
    SnapshotBinding,
    SnapshotStatus,
    WorldBinding,
)
from services.agent.events import RunCompleted, RunFailed, TextDelta
from services.agent.history import ConversationStore
from services.agent.providers import ModelRegistry
from services.agent.tools import AgentDeps
from services.agent.wiki import UnavailableWikiGateway
from services.agent.workspace_lock import WorkspaceLock
from tools.audit.store import AuditStore

# ---------------------------------------------------------------------------
# 测试替身与辅助
# ---------------------------------------------------------------------------


class _Snapshots:
    async def fetch_player_snapshot(
        self, connection_id: Any, player_name: str
    ) -> PlayerSnapshotOutcome:
        return PlayerSnapshotOutcome(
            status=SnapshotStatus.OK,
            target=player_name,
            data={"position": "0, 64, 0"},
            message="",
        )


class _Collector:
    """收集事件并等待终态。"""

    def __init__(self) -> None:
        self.events: list[Any] = []
        self.condition = asyncio.Condition()
        self.terminal_count = 0

    async def __call__(self, event: Any) -> None:
        async with self.condition:
            self.events.append(event)
            if isinstance(event, (RunCompleted, RunFailed)):
                self.terminal_count += 1
            self.condition.notify_all()

    async def wait_terminal(self, timeout: float = 10.0) -> Any:
        async with self.condition:
            await asyncio.wait_for(
                self.condition.wait_for(lambda: self.terminal_count >= 1), timeout
            )
        return self.terminals()[0]

    def terminals(self) -> list[Any]:
        return [
            event for event in self.events
            if isinstance(event, (RunCompleted, RunFailed))
        ]


def _settings(tmp_path: Path, **agent_overrides: Any) -> Settings:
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
            "agent": agent_overrides,
        }
    )


def _always_calls_tool(messages: list[ModelMessage], info: AgentInfo) -> Any:
    """每次模型请求都调用只读工具，直到用量上限打断本轮。"""

    async def stream() -> AsyncIterator[dict[int, DeltaToolCall]]:
        yield {
            0: DeltaToolCall(
                name="get_player_snapshot", json_args="{}", tool_call_id="call"
            )
        }

    return stream()


# ---------------------------------------------------------------------------
# 1. 请求 / 工具上限耗尽
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_request_limit_exhaustion_is_attributed_and_persisted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """请求次数耗尽：终态 USAGE_LIMIT、文案指向模型请求、审计归因 request_limit、保留历史。

    只验证 1～2 次的上限行为；真实 300 次上限的墙钟与真实 provider 行为未验证。
    """

    settings = _settings(tmp_path, request_limit=2, tool_calls_limit=50)
    audit = AuditStore(tmp_path / "audit.db")
    monkeypatch.setattr(observability, "_audit_store", audit)
    app = AgentApplication(
        settings,
        _Snapshots(),
        model_factory=lambda config: FunctionModel(
            stream_function=_always_calls_tool, model_name=config.model
        ),
    )
    collector = _Collector()
    try:
        submitted = app.submit(
            connection_id=uuid4(),
            player_name="Alice",
            conversation_id=None,
            text="一直查",
            sink=collector,
        )
        failed = await collector.wait_terminal()
        assert isinstance(failed, RunFailed)
        assert failed.code == "USAGE_LIMIT"
        assert "模型请求次数" in failed.message
        assert "工具调用次数" not in failed.message

        assert submitted.response_id
        limits = [
            event["payload"].get("limit")
            for event in audit.get_events(submitted.response_id)
            if event["type"] == "step.error"
        ]
        assert limits == ["request_limit"]

        entries = ConversationStore(settings.storage.conversations_dir).list("Alice")
        assert [entry["message_count"] for entry in entries] == [1]
        [turn] = app._store.recent_turns("Alice", str(entries[0]["conversation_id"]), 1)
        assert (turn["status"], turn["code"]) == ("failed", "USAGE_LIMIT")
        history = app._store.load("Alice", str(entries[0]["conversation_id"]))
        parts = [part for message in history for part in message.parts]
        assert sum(isinstance(p, ToolCallPart) for p in parts) == 2
        assert [p.outcome for p in parts if isinstance(p, ToolReturnPart)] == ["success", "success"]
    finally:
        audit.close()
        await app.shutdown()


@pytest.mark.asyncio
async def test_tool_call_limit_exhaustion_is_attributed_and_persisted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """工具调用耗尽：终态 USAGE_LIMIT、文案指向工具调用、审计归因 tool_calls_limit。"""

    settings = _settings(tmp_path, request_limit=50, tool_calls_limit=2)
    audit = AuditStore(tmp_path / "audit.db")
    monkeypatch.setattr(observability, "_audit_store", audit)
    app = AgentApplication(
        settings,
        _Snapshots(),
        model_factory=lambda config: FunctionModel(
            stream_function=_always_calls_tool, model_name=config.model
        ),
    )
    collector = _Collector()
    try:
        submitted = app.submit(
            connection_id=uuid4(),
            player_name="Alice",
            conversation_id=None,
            text="一直查",
            sink=collector,
        )
        failed = await collector.wait_terminal()
        assert isinstance(failed, RunFailed)
        assert failed.code == "USAGE_LIMIT"
        assert "工具调用次数" in failed.message
        assert "模型请求次数" not in failed.message

        assert submitted.response_id
        limits = [
            event["payload"].get("limit")
            for event in audit.get_events(submitted.response_id)
            if event["type"] == "step.error"
        ]
        assert limits == ["tool_calls_limit"]

        entries = ConversationStore(settings.storage.conversations_dir).list("Alice")
        assert [entry["message_count"] for entry in entries] == [1]
        [turn] = app._store.recent_turns("Alice", str(entries[0]["conversation_id"]), 1)
        assert (turn["status"], turn["code"]) == ("failed", "USAGE_LIMIT")
        history = app._store.load("Alice", str(entries[0]["conversation_id"]))
        parts = [part for message in history for part in message.parts]
        assert sum(isinstance(p, ToolCallPart) for p in parts) == 2
        assert [p.outcome for p in parts if isinstance(p, ToolReturnPart)] == ["success", "success"]
    finally:
        audit.close()
        await app.shutdown()


# ---------------------------------------------------------------------------
# 2. 轮内压缩（RunBudget.before_model_request）
# ---------------------------------------------------------------------------


def _agent_deps() -> AgentDeps:
    return AgentDeps(
        connection_id=uuid4(),
        player_name="Alice",
        snapshots=SnapshotBinding(),
        world=WorldBinding(),
        wiki=UnavailableWikiGateway(),
    )


def _budget_request(messages: list[ModelMessage], *, requests: int = 1) -> Any:
    model = FunctionModel(stream_function=_never_streams)
    return RunContext(deps=_agent_deps(), model=model, usage=RunUsage(requests=requests))


async def _never_streams(messages: list[ModelMessage], info: AgentInfo) -> Any:
    raise AssertionError("模型不应被调用")
    yield  # pragma: no cover


def _model_request_context(messages: list[ModelMessage]) -> ModelRequestContext:
    return ModelRequestContext(
        model=FunctionModel(stream_function=_never_streams),
        messages=messages,
        model_settings=None,
        model_request_parameters=ModelRequestParameters(),
    )


def _long_history(turns: int = 4, *, size: int = 700) -> list[ModelMessage]:
    """带完整 tool call / return 配对的长历史，最后一轮含目标文本与最新结果。"""

    messages: list[ModelMessage] = []
    for index in range(turns):
        call_id = f"old-{index}"
        messages.append(
            ModelRequest(parts=[UserPromptPart(content=f"第 {index} 轮请求")])
        )
        messages.append(
            ModelResponse(parts=[
                TextPart(content=f"第 {index} 轮回答"),
                ToolCallPart("run_command", {"command": "x" * size}, tool_call_id=call_id),
            ])
        )
        messages.append(
            ModelRequest(parts=[
                ToolReturnPart("run_command", "y" * size, tool_call_id=call_id),
            ])
        )
    messages.append(
        ModelRequest(parts=[UserPromptPart(content="目标：搭建乒乓球场，先建场地")])
    )
    messages.append(
        ModelResponse(parts=[
            TextPart(content="继续"),
            ToolCallPart("run_command", {"command": "z" * size}, tool_call_id="latest"),
        ])
    )
    messages.append(
        ModelRequest(parts=[
            ToolReturnPart("run_command", "w" * 200, tool_call_id="latest"),
        ])
    )
    return messages


def _compaction_config(**overrides: Any) -> CompactionConfig:
    data: dict[str, Any] = {
        "enabled": True,
        "notify_in_game": False,
        "summary_max_tokens": 100,
        "trigger_tokens": 900,
        "keep_ratio": 0.5,
    }
    data.update(overrides)
    return CompactionConfig.model_validate(data)


@pytest.mark.asyncio
async def test_before_model_request_compacts_over_threshold_only() -> None:
    """超阈值时压缩请求副本：token 下降、目标与最新配对保留；未超阈值原样返回。"""

    settings = _settings(Path("/tmp/unused-budget"), compaction=_compaction_config())
    budget = RunBudget(settings.agent, window=128_000, instructions="")
    assert budget.threshold == 900

    messages = _long_history()
    before_tokens = estimate_tokens(messages)
    assert before_tokens >= budget.threshold

    result = await budget.before_model_request(
        _budget_request(messages), _model_request_context(messages)
    )

    assert result.messages is not messages
    after_tokens = estimate_tokens(result.messages)
    assert after_tokens < before_tokens
    # 最新的 tool call / return 配对保持逐字原文。
    last_request = result.messages[-1]
    assert isinstance(last_request, ModelRequest)
    latest = [part for part in last_request.parts if isinstance(part, ToolReturnPart)]
    assert latest and latest[0].tool_call_id == "latest"
    assert latest[0].content == "w" * 200
    # 玩家目标在压缩后仍可见。
    assert any(
        isinstance(part, UserPromptPart) and "搭建乒乓球场" in str(part.content)
        for message in result.messages if isinstance(message, ModelRequest)
        for part in message.parts
    )
    # 老工具的返回被折叠成引用，但调用与返回仍按 ID 成对存在。
    old_returns = [
        part for message in result.messages if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, ToolReturnPart) and part.tool_call_id.startswith("old-")
    ]
    assert old_returns and all("原结果" in str(part.content) for part in old_returns)
    old_calls = {
        part.tool_call_id
        for message in result.messages if isinstance(message, ModelResponse)
        for part in message.parts if isinstance(part, ToolCallPart)
    }
    assert {part.tool_call_id for part in old_returns} <= old_calls

    # 未超阈值：同一份短历史原样返回（同一个 list 对象，不做额外压缩）。
    short: list[ModelMessage] = [ModelRequest(parts=[UserPromptPart(content="你好")])]
    same = await budget.before_model_request(
        _budget_request(short), _model_request_context(short)
    )
    assert same.messages is short


@pytest.mark.asyncio
async def test_before_model_request_does_not_compact_when_disabled() -> None:
    """``compaction.enabled=False`` 时 threshold 为 None，超长历史也原样返回。"""

    settings = _settings(
        Path("/tmp/unused-budget"),
        compaction=_compaction_config(enabled=False),
    )
    budget = RunBudget(settings.agent, window=128_000, instructions="")
    assert budget.threshold is None

    messages = _long_history()
    result = await budget.before_model_request(
        _budget_request(messages), _model_request_context(messages)
    )
    assert result.messages == messages
    assert estimate_tokens(result.messages) == estimate_tokens(messages)


# ---------------------------------------------------------------------------
# 3. 写锁后台续租
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_maintain_lease_renews_in_background_and_stops_after_exit() -> None:
    """整轮运行期间租约被后台续期；退出上下文后不再续期，旧 token 不能续租新租约。"""

    lock = WorkspaceLock(lease_seconds=0.12)
    acquired = await lock.acquire("Alice", request_id="run-1")
    token = acquired.state.lease_token
    assert token

    calls = 0
    original_renew = lock.renew

    async def counting_renew(player: str, lease_token: str, request_id: str) -> bool:
        nonlocal calls
        calls += 1
        return await original_renew(player, lease_token, request_id)

    lock.renew = counting_renew  # type: ignore[method-assign]

    deps = AgentDeps(
        connection_id=uuid4(),
        player_name="Alice",
        snapshots=SnapshotBinding(),
        world=WorldBinding(),
        wiki=UnavailableWikiGateway(),
        workspace_lock=lock,
        workspace_lease_token=token,
        request_id="run-1",
    )

    async with maintain_lease(deps):
        # 超过 1 个完整租约时长（0.12s）仍持有：说明至少发生了一次续期。
        await asyncio.sleep(0.3)
        assert calls >= 1
        assert await lock.held_by("Alice", token, "run-1")

    after_exit = calls
    await asyncio.sleep(0.25)
    assert calls == after_exit, "退出上下文后仍残留续租任务"

    # 停止续期后租约自然过期；旧 token 不能续租新一次 acquire 的租约。
    assert not await lock.held_by("Alice", token, "run-1")
    second = await lock.acquire("Alice", request_id="run-2")
    assert second.acquired is True
    assert second.state.lease_token and second.state.lease_token != token
    assert await lock.renew("Alice", token, "run-1") is False
    assert await lock.held_by("Alice", second.state.lease_token, "run-2")


# ---------------------------------------------------------------------------
# 4. 持续进展不撞空闲超时
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_continuous_progress_survives_idle_timeout(tmp_path: Path) -> None:
    """快速模式验证空闲续期；长时模式使用旧配置，每 18.1 秒输出一个增量。"""
    long_run = os.environ.get("MCBE_LONG_REPLAY") == "1"

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        for index in range(10):
            await asyncio.sleep(18.1 if long_run else 0.05)
            yield f"片段{index}"

    settings = _settings(tmp_path, run_timeout=180) if long_run else _settings(
        tmp_path, run_timeout=0.1, request_timeout=0.2, idle_timeout=0.2
    )
    app = AgentApplication(
        settings,
        _Snapshots(),
        model_factory=lambda config: FunctionModel(
            stream_function=stream, model_name=config.model
        ),
    )
    collector = _Collector()
    started = time.monotonic()
    try:
        app.submit(
            connection_id=uuid4(),
            player_name="Alice",
            conversation_id=None,
            text="慢慢说",
            sink=collector,
        )
        terminal = await collector.wait_terminal(timeout=210 if long_run else 10)
        elapsed = time.monotonic() - started
        assert isinstance(terminal, RunCompleted)
        assert "片段9" in terminal.text
        assert elapsed >= (180 if long_run else 0.4)
    finally:
        await app.shutdown()


@pytest.mark.asyncio
async def test_idle_tracks_thinking_and_tool_arguments_not_tool_or_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class SlowSnapshots(_Snapshots):
        async def fetch_player_snapshot(
            self, connection_id: Any, player_name: str
        ) -> PlayerSnapshotOutcome:
            await asyncio.sleep(0.2)
            return await super().fetch_player_snapshot(connection_id, player_name)

    requests = 0

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        nonlocal requests
        requests += 1
        # 每次首个输出都慢于 idle_timeout；每次出流都长于实例 timeout。
        await asyncio.sleep(0.2)
        if requests <= 2:
            yield {0: DeltaToolCall(name="get_player_snapshot", json_args="{", tool_call_id=str(requests))}
            for chunk in (" ", " ", " ", " ", "}"):
                await asyncio.sleep(0.04)
                yield {0: DeltaToolCall(json_args=chunk)}
        else:
            assert str(messages).count("0, 64, 0") == 2
            for word in ("核对", "两次", "获取", "的", "快照"):
                yield {0: DeltaThinkingPart(content=word)}
                await asyncio.sleep(0.04)
            yield "已核对"

    settings = _settings(tmp_path, run_timeout=0.05, request_timeout=0.1, idle_timeout=0.12)
    settings.provider().timeout = 0.35
    # 只替换模型，保留真实 registry 为非流式辅助任务生成的 request_timeout。
    monkeypatch.setattr(ModelRegistry, "get_model", lambda self, name: FunctionModel(stream_function=stream))
    app = AgentApplication(settings, SlowSnapshots())
    collector = _Collector()

    async def slow_sink(event: Any) -> None:
        if isinstance(event, TextDelta):
            await asyncio.sleep(0.2)
        await collector(event)

    try:
        app.submit(connection_id=uuid4(), player_name="Alice", conversation_id=None,
                   text="核对位置", sink=slow_sink)
        terminal = await collector.wait_terminal()
        assert isinstance(terminal, RunCompleted) and terminal.text == "已核对"
        assert requests == 3
    finally:
        await app.shutdown()
