"""上一轮错误反馈的离线测试（FunctionModel，不联网）。

覆盖：

* 纯函数：终态 → 提醒文案与 volatile 条目；
* 状态流转：成功 / 失败 / 取消 / 超时写入正确缓存；
* 注入集成：被 ``#stop`` 取消后下一轮模型请求含取消提醒，随后不再重复；
  成功轮次不注入；提醒不进入 JSONL、不计入轮次。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from config.settings import Settings
from services.agent.application import AgentApplication
from services.agent.contracts import (
    PlayerSnapshotOutcome,
    SnapshotStatus,
)
from services.agent.error_feedback import LastOutcome, feedback_reminder, render_outcome
from services.agent.events import RunCompleted, RunFailed
from services.agent.history import ConversationStore


class FakeSnapshotGateway:
    async def fetch_player_snapshot(
        self, connection_id: UUID, player_name: str
    ) -> PlayerSnapshotOutcome:
        return PlayerSnapshotOutcome(
            status=SnapshotStatus.UNAVAILABLE, target=player_name, message="测试替身"
        )


class Collector:
    """收集一次运行的全部事件，并等待终态。"""

    def __init__(self) -> None:
        self.events: list[Any] = []
        self.terminals: list[RunCompleted | RunFailed] = []
        self.condition = asyncio.Condition()

    async def __call__(self, event: Any) -> None:
        async with self.condition:
            self.events.append(event)
            if isinstance(event, (RunCompleted, RunFailed)):
                self.terminals.append(event)
            self.condition.notify_all()

    async def wait_terminal(self, timeout: float = 5.0) -> RunCompleted | RunFailed:
        async def _wait() -> None:
            async with self.condition:
                await self.condition.wait_for(lambda: bool(self.terminals))

        await asyncio.wait_for(_wait(), timeout)
        return self.terminals[0]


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
    if agent_overrides:
        data["agent"] = agent_overrides
    return Settings.model_validate(data)


def _model_factory(stream: Callable[..., Any]) -> Callable[[Any], FunctionModel]:
    return lambda config: FunctionModel(
        stream_function=stream, model_name=config.model
    )


def _request_text(messages: list[ModelMessage]) -> str:
    """本次 model request 里全部 user prompt 文本。"""

    return "\n".join(
        str(part.content)
        for message in messages
        for part in getattr(message, "parts", ())
        if isinstance(part, UserPromptPart)
    )


def _turn_rows(path: Path) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return [row for row in rows if row.get("kind") == "turn"]


def _conversation_file(tmp_path: Path, player: str = "Alice") -> Path:
    files = list((tmp_path / "conversations" / player).glob("*.jsonl"))
    assert len(files) == 1
    return files[0]


# ---------------------------------------------------------------------------
# 纯函数
# ---------------------------------------------------------------------------


def test_render_kinds() -> None:
    assert render_outcome(LastOutcome.ok()) is None
    assert "中断" in (render_outcome(LastOutcome.cancelled()) or "")
    assert "超时" in (
        render_outcome(LastOutcome.from_error("TIMEOUT", "本次运行超时")) or ""
    )
    failed = render_outcome(LastOutcome.from_error("LLM_ERROR", "模型请求失败：HTTP 500"))
    assert failed == "上一轮对话失败(LLM_ERROR)：模型请求失败：HTTP 500。"


def test_feedback_reminder_is_volatile_and_absent_for_ok() -> None:
    assert feedback_reminder(None) is None
    assert feedback_reminder(LastOutcome.ok()) is None
    reminder = feedback_reminder(LastOutcome.cancelled())
    assert reminder is not None
    assert reminder.key == "prev_error"
    assert reminder.durability == "volatile"


# ---------------------------------------------------------------------------
# 状态流转与注入
# ---------------------------------------------------------------------------


async def _failing_stream(
    messages: list[ModelMessage], info: AgentInfo
) -> AsyncIterator[str]:
    raise RuntimeError("provider exploded")
    yield "unreachable"


class _Runner:
    """控制每次提交的模型行为，并记录最近一次模型请求。"""

    def __init__(self, tmp_path: Path) -> None:
        self.captured: list[str] = []
        self.behaviour = "ok"

    def factory(self, config: Any) -> FunctionModel:
        async def stream(
            messages: list[ModelMessage], info: AgentInfo
        ) -> AsyncIterator[str]:
            self.captured.append(_request_text(messages))
            if self.behaviour == "fail":
                raise RuntimeError("provider exploded")
            yield f"答复：{len(self.captured)}"

        return FunctionModel(stream_function=stream, model_name=config.model)


async def test_turn_terminal_states_are_recorded(tmp_path: Path) -> None:
    runner = _Runner(tmp_path)
    app = AgentApplication(
        _settings(tmp_path), FakeSnapshotGateway(), model_factory=runner.factory
    )
    cid = uuid4()

    async def run_once() -> RunCompleted | RunFailed:
        sink = Collector()
        assert app.submit(
            connection_id=cid,
            player_name="Alice",
            conversation_id=None,
            text="问题",
            sink=sink,
        ).accepted
        return await sink.wait_terminal()

    # 成功 → ok
    assert isinstance(await run_once(), RunCompleted)
    assert app._last_outcome[(cid, "Alice")].kind == "ok"

    # 失败 → failed(code, message)
    runner.behaviour = "fail"
    assert isinstance(await run_once(), RunFailed)
    last = app._last_outcome[(cid, "Alice")]
    assert last.kind == "failed"
    assert last.code == "LLM_ERROR"
    assert last.message

    await app.shutdown()


async def test_timeout_is_recorded_as_timeout(tmp_path: Path) -> None:
    started = asyncio.Event()

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        started.set()
        await asyncio.sleep(30)
        yield "never"

    app = AgentApplication(
        _settings(tmp_path, run_timeout=0.05),
        FakeSnapshotGateway(),
        model_factory=_model_factory(stream),
    )
    cid = uuid4()
    sink = Collector()
    app.submit(
        connection_id=cid, player_name="Alice", conversation_id=None,
        text="慢请求", sink=sink,
    )
    terminal = await sink.wait_terminal()
    assert isinstance(terminal, RunFailed)
    assert terminal.code == "TIMEOUT"
    assert app._last_outcome[(cid, "Alice")].kind == "timeout"
    await app.shutdown()


# ---------------------------------------------------------------------------
# 注入集成
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stop_then_next_turn_injects_cancel_feedback_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()
    captured: list[str] = []
    steps: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        "services.agent.application.record_step_event",
        lambda request_id, event_type, payload: steps.append((event_type, dict(payload))),
    )

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        captured.append(_request_text(messages))
        if len(captured) == 1:
            started.set()
            await asyncio.sleep(30)
        yield "答复"

    app = AgentApplication(
        _settings(tmp_path), FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    cid = uuid4()

    # 第一轮：被 #stop 取消（保留运行时与 active 会话）。
    first = Collector()
    app.submit(
        connection_id=cid, player_name="Alice", conversation_id=None,
        text="长任务", sink=first,
    )
    await asyncio.wait_for(started.wait(), 5)
    assert app.request_stop(cid, "Alice") is True
    assert isinstance(await first.wait_terminal(), RunFailed)
    assert app._last_outcome[(cid, "Alice")].kind == "cancelled"

    # 第二轮：模型请求里出现取消提醒。
    second = Collector()
    app.submit(
        connection_id=cid, player_name="Alice", conversation_id=None,
        text="继续", sink=second,
    )
    assert isinstance(await second.wait_terminal(), RunCompleted)
    assert "<system-reminder>" in captured[-1]
    assert "被中断" in captured[-1]

    # 第三轮：提醒只注入紧接的一轮，不重复。
    third = Collector()
    app.submit(
        connection_id=cid, player_name="Alice", conversation_id=None,
        text="再说一次", sink=third,
    )
    assert isinstance(await third.wait_terminal(), RunCompleted)
    assert "system-reminder" not in captured[-1]

    # 审计：组装记录 step.reminder，来源终态记录 step.error_feedback。
    feedback = [payload for kind, payload in steps if kind == "step.error_feedback"]
    assert feedback and feedback[-1]["kind"] == "cancelled"
    assert feedback[-1]["injected"] is True

    # 提醒不进入 JSONL：只有成功轮次，且不含提醒文本。
    rows = _turn_rows(_conversation_file(tmp_path))
    assert [row["user"] for row in rows] == ["继续", "再说一次"]
    assert all("system-reminder" not in json.dumps(row) for row in rows)
    store = ConversationStore(tmp_path / "conversations")
    assert store.list("Alice")[0]["message_count"] == 2
    await app.shutdown()


@pytest.mark.asyncio
async def test_successful_turn_injects_no_error_feedback(tmp_path: Path) -> None:
    captured: list[str] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        captured.append(_request_text(messages))
        yield "答复"

    app = AgentApplication(
        _settings(tmp_path), FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    cid = uuid4()
    for index in range(2):
        sink = Collector()
        app.submit(
            connection_id=cid, player_name="Alice", conversation_id=None,
            text=f"问题 {index}", sink=sink,
        )
        assert isinstance(await sink.wait_terminal(), RunCompleted)
    assert all("system-reminder" not in text for text in captured)
    await app.shutdown()


@pytest.mark.asyncio
async def test_failed_turn_feedback_reaches_next_request(tmp_path: Path) -> None:
    captured: list[str] = []
    failures = {"remaining": 1}

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        captured.append(_request_text(messages))
        if failures["remaining"]:
            failures["remaining"] -= 1
            raise RuntimeError("provider exploded")
        yield "答复"

    app = AgentApplication(
        _settings(tmp_path), FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    cid = uuid4()
    first = Collector()
    app.submit(
        connection_id=cid, player_name="Alice", conversation_id=None,
        text="会失败", sink=first,
    )
    assert (await first.wait_terminal()).code == "LLM_ERROR"  # type: ignore[union-attr]

    second = Collector()
    app.submit(
        connection_id=cid, player_name="Alice", conversation_id=None,
        text="再试", sink=second,
    )
    assert isinstance(await second.wait_terminal(), RunCompleted)
    assert "上一轮对话失败(LLM_ERROR)" in captured[-1]

    # 失败轮次不写 JSONL：只有一条成功 turn。
    assert [row["user"] for row in _turn_rows(_conversation_file(tmp_path))] == ["再试"]
    await app.shutdown()
