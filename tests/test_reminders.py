"""``<system-reminder>`` 注入通道的契约测试。

覆盖纯函数边界（去重、优先级、预算截断、渲染格式、持久化前只剔除提醒 part）、
harness 接线（模型能看到提醒、落库消息保持干净）与 durable 语义。全部离线，使用
``FunctionModel``，不请求真实 provider。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic_ai.messages import (
    DataCapabilityPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    OperatorSource,
    OperatorText,
    TextPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai_harness.system_reminders import GeneratedReminderPart, ReminderPart

from config.settings import Settings
from services.agent.agent_core import build_agent, run_agent
from services.agent.application import AgentApplication
from services.agent.budgets import RunBudget
from services.agent.context import estimate_text_tokens
from services.agent.contracts import SnapshotBinding, WorldBinding
from services.agent.events import RunCompleted, RunFailed
from services.agent.history import ConversationStore
from services.agent.reminders import Reminder, build_reminder_text, strip_reminder_parts
from services.agent.tools import AgentDeps, ToolManager
from services.agent.wiki import UnavailableWikiGateway


@dataclass(kw_only=True)
class _OtherCapabilityPart(
    DataCapabilityPart[str], namespace="test_reminders", name="other", tag="other"
):
    """测试用：一个与提醒无关的 capability part，必须被原样保留。"""


def _reminder_part(text: str = "<system-reminder>\n- x\n</system-reminder>") -> ReminderPart:
    return ReminderPart(
        content=OperatorText(text), source=OperatorSource(), scope="request"
    )


def _generated_part(text: str = "generated") -> GeneratedReminderPart:
    return GeneratedReminderPart(
        content=text, source=OperatorSource(), model="test-model"
    )


def test_empty_items_returns_none() -> None:
    assert build_reminder_text([], max_tokens=400) is None


def test_blank_text_is_ignored() -> None:
    assert build_reminder_text([Reminder(key="a", text="   ")], max_tokens=400) is None


def test_dedup_keeps_highest_priority_and_latest_on_tie() -> None:
    items = [
        Reminder(key="mode", text="old-low", priority=1),
        Reminder(key="mode", text="new-low", priority=1),
        Reminder(key="mode", text="high", priority=5),
        Reminder(key="mode", text="later-high", priority=5),
    ]
    text = build_reminder_text(items, max_tokens=400)
    assert text is not None
    assert "later-high" in text
    for dropped in ("old-low", "new-low", "high"):
        assert f"- {dropped}\n" not in text


def test_render_format_and_priority_order() -> None:
    text = build_reminder_text(
        [
            Reminder(key="low", text="second", priority=1),
            Reminder(key="high", text="first", priority=9),
        ],
        max_tokens=400,
    )
    assert text == "<system-reminder>\n- first\n- second\n</system-reminder>"


def test_budget_drops_low_priority_entries() -> None:
    high = Reminder(key="high", text="H" * 40, priority=10)
    low = Reminder(key="low", text="L" * 40, priority=1)
    max_tokens = estimate_text_tokens("<system-reminder>\n- " + "H" * 40 + "\n</system-reminder>")
    text = build_reminder_text([low, high], max_tokens=max_tokens)
    assert text is not None
    assert "H" * 40 in text
    assert "L" * 40 not in text


def test_single_over_budget_item_is_still_kept() -> None:
    text = build_reminder_text([Reminder(key="a", text="x" * 200)], max_tokens=1)
    assert text is not None
    assert "x" * 200 in text


def test_wrapper_overhead_counts_toward_budget() -> None:
    first = Reminder(key="a", text="hello", priority=2)
    second = Reminder(key="b", text="world", priority=1)
    both = "<system-reminder>\n- hello\n- world\n</system-reminder>"
    exact = estimate_text_tokens(both)

    # 预算正好覆盖整段渲染文本（含标签与 bullet）时，两条都注入。
    assert build_reminder_text([first, second], max_tokens=exact) == both
    # 少一个 token 就放不下第二条；最高优先级的一条仍保留。
    text = build_reminder_text([first, second], max_tokens=exact - 1)
    assert text == "<system-reminder>\n- hello\n</system-reminder>"


def test_strip_reminder_parts_only_removes_reminder_parts() -> None:
    mixed = ModelRequest(
        parts=[
            UserPromptPart(content="hi"),
            _reminder_part(),
            _OtherCapabilityPart(content="keep", source=OperatorSource()),
        ]
    )
    reminder_only = ModelRequest(parts=[_reminder_part()])
    generated_only = ModelRequest(parts=[_generated_part()])
    response = ModelResponse(parts=[TextPart(content="ok")])

    stripped = strip_reminder_parts([mixed, reminder_only, generated_only, response])

    assert [type(message) for message in stripped] == [ModelRequest, ModelResponse]
    kept = stripped[0]
    assert [type(part) for part in kept.parts] == [UserPromptPart, _OtherCapabilityPart]
    assert stripped[1] is response


def test_strip_reminder_parts_is_noop_without_reminders() -> None:
    messages: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart(content="hi")]),
        ModelResponse(parts=[TextPart(content="ok")]),
    ]
    stripped = strip_reminder_parts(messages)
    assert stripped == messages
    assert stripped[0] is messages[0]


# ---------------------------------------------------------------------------
# harness 接线
# ---------------------------------------------------------------------------


def _settings(conversations_dir: str = "unused") -> Settings:
    return Settings.model_validate(
        {
            "providers": {
                "default": "main",
                "main": {
                    "protocol": "openai-chat-completions",
                    "model": "test-model",
                },
            },
            "storage": {"conversations_dir": conversations_dir},
        }
    )


async def _run_with_reminder(reminder_text: str | None) -> tuple[list[Any], Any]:
    captured: list[Any] = []
    steps: list[str] = []

    async def stream(
        messages: list[Any], info: AgentInfo
    ) -> Any:
        captured.append(messages)
        yield "ok"

    settings = _settings()
    agent = build_agent(
        settings,
        instructions="你是测试助手。",
        tools=ToolManager.from_settings(settings.agent),
    )
    deps = AgentDeps(
        connection_id=uuid4(),
        player_name="Alex",
        snapshots=SnapshotBinding(),
        world=WorldBinding(),
        wiki=UnavailableWikiGateway(),
        reminder_text=reminder_text,
    )
    outcome = await run_agent(
        agent,
        model=FunctionModel(stream_function=stream),
        model_settings=None,
        prompt="你好",
        history=[],
        deps=deps,
        settings=settings,
        sink=None,
        audit=lambda kind, payload: steps.append(kind),
    )
    assert outcome.success
    assert "step.steered" not in steps
    return captured, outcome


def _has_reminder_part(messages: Any) -> bool:
    return any(
        isinstance(part, ReminderPart)
        for message in messages
        for part in getattr(message, "parts", ())
    )


def _user_prompt_texts(messages: Any) -> list[str]:
    return [
        str(part.content)
        for message in messages
        for part in getattr(message, "parts", ())
        if isinstance(part, UserPromptPart)
    ]


@pytest.mark.asyncio
async def test_run_agent_injects_reminder_but_strips_it_from_outcome() -> None:
    text = "<system-reminder>\n- 临时约束\n</system-reminder>"
    captured, outcome = await _run_with_reminder(text)

    # 模型请求能看到提醒（request-scoped，渲染成第二个 UserPromptPart）。
    request_text = _user_prompt_texts(captured[-1])
    assert any(text in content for content in request_text)
    # 落库消息必须干净：提醒不能出现在 RunOutcome.messages。
    assert not _has_reminder_part(outcome.messages)
    assert not any(
        "system-reminder" in content for content in _user_prompt_texts(outcome.messages)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("turn_text", [None, "<system-reminder>\n- 临时约束\n</system-reminder>"])
async def test_request_budget_warning_shares_one_system_reminder(
    monkeypatch: pytest.MonkeyPatch, turn_text: str | None,
) -> None:
    # 强制第一请求即触发时间预算，避免真实睡眠；回合提醒存在时也只产生一条系统消息。
    monkeypatch.setattr(RunBudget, "_warning", lambda self, ctx: "请优先验证并收尾。")
    captured, outcome = await _run_with_reminder(turn_text)
    texts = _user_prompt_texts(captured[-1])
    assert len(texts) == 2
    assert texts[0] == "你好"
    reminder = texts[1]
    assert reminder.count("<system-reminder>") == reminder.count("</system-reminder>") == 1
    assert "system_remind" not in reminder
    assert reminder.count("请优先验证并收尾。") == 1
    assert ("临时约束" in reminder) == bool(turn_text)
    assert _user_prompt_texts(outcome.messages) == ["你好"]
    assert not _has_reminder_part(outcome.messages)


@pytest.mark.asyncio
async def test_reminder_is_injected_only_on_the_first_model_request() -> None:
    """回合提醒只跟第一次请求走；工具用量达到上限时，后续请求单独获得预算提醒。"""

    text = "<system-reminder>\n- 临时约束\n</system-reminder>"
    requests: list[list[Any]] = []

    async def stream(messages: list[Any], info: AgentInfo) -> Any:
        requests.append(list(messages))
        returned = any(
            isinstance(part, ToolReturnPart)
            for message in messages
            for part in getattr(message, "parts", ())
        )
        if not returned:
            yield {
                0: DeltaToolCall(
                    name="get_player_snapshot", json_args="{}", tool_call_id="call-1"
                )
            }
            return
        yield "ok"

    settings = _settings()
    settings.agent.tool_calls_limit = 1
    agent = build_agent(
        settings,
        instructions="你是测试助手。",
        tools=ToolManager.from_settings(settings.agent),
    )
    deps = AgentDeps(
        connection_id=uuid4(),
        player_name="Alex",
        snapshots=SnapshotBinding(),
        world=WorldBinding(),
        wiki=UnavailableWikiGateway(),
        reminder_text=text,
    )
    outcome = await run_agent(
        agent,
        model=FunctionModel(stream_function=stream),
        model_settings=None,
        prompt="你好",
        history=[],
        deps=deps,
        settings=settings,
        sink=None,
    )
    assert outcome.success
    assert len(requests) == 2
    injected = [
        any(text in content for content in _user_prompt_texts(request))
        for request in requests
    ]
    assert injected == [True, False]
    follow_up = "\n".join(_user_prompt_texts(requests[1]))
    assert follow_up.count("<system-reminder>") == follow_up.count("</system-reminder>") == 1
    assert "工具调用 1/1" in follow_up
    assert not _has_reminder_part(outcome.messages)
    assert "请优先验证并收尾" not in str(outcome.messages)


@pytest.mark.asyncio
async def test_run_agent_without_reminder_sends_none() -> None:
    captured, outcome = await _run_with_reminder(None)

    request = captured[-1]
    assert len(request) == 1
    assert [type(part) for part in request[0].parts] == [UserPromptPart]
    assert not _has_reminder_part(outcome.messages)


# ---------------------------------------------------------------------------
# durable 语义
# ---------------------------------------------------------------------------


def _turn_messages(user: str = "hi", assistant: str = "ok") -> list[Any]:
    return [
        ModelRequest(parts=[UserPromptPart(content=user)]),
        ModelResponse(parts=[TextPart(content=assistant)]),
    ]


def _turn_rows(path: Path) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return [row for row in rows if row.get("kind") == "turn"]


def test_append_turn_persists_only_durable_structured_reminders(
    tmp_path: Path,
) -> None:
    store = ConversationStore(tmp_path)
    conversation = str(store.create_conversation("Alex")["conversation_id"])
    durable = Reminder(key="mode", text="玩家处于创造模式", priority=3, durability="durable")
    volatile = Reminder(key="temp", text="只本轮可见", priority=9)

    store.append_turn(
        "Alex",
        conversation,
        run_id="r1",
        user="hi",
        assistant="ok",
        usage=None,
        messages=_turn_messages(),
        reminders=[volatile, durable],
    )

    path = tmp_path / "Alex" / f"{conversation}.jsonl"
    rows = _turn_rows(path)
    assert len(rows) == 1
    # 只写结构化条目：没有渲染文本，也没有 volatile 条目。
    assert rows[0]["reminders"] == [
        {"key": "mode", "text": "玩家处于创造模式", "priority": 3}
    ]
    assert "只本轮可见" not in json.dumps(rows[0])
    assert store.list("Alex")[0]["message_count"] == 1
    assert store.latest_durable_reminders("Alex", conversation) == [durable]


def test_append_turn_without_reminders_keeps_row_shape(tmp_path: Path) -> None:
    store = ConversationStore(tmp_path)
    conversation = str(store.create_conversation("Alex")["conversation_id"])
    store.append_turn(
        "Alex",
        conversation,
        run_id="r1",
        user="hi",
        assistant="ok",
        usage=None,
        messages=_turn_messages(),
    )
    rows = _turn_rows(tmp_path / "Alex" / f"{conversation}.jsonl")
    assert "reminders" not in rows[0]
    assert store.latest_durable_reminders("Alex", conversation) == []


@pytest.mark.asyncio
async def test_application_carries_durable_reminder_forward(tmp_path: Path) -> None:
    conversations = tmp_path / "conversations"
    store = ConversationStore(conversations)
    store.ensure_root()
    conversation = str(store.create_conversation("Alex")["conversation_id"])
    durable = Reminder(key="mode", text="玩家处于创造模式", priority=3, durability="durable")
    store.append_turn(
        "Alex",
        conversation,
        run_id="seed",
        user="上一轮",
        assistant="好的",
        usage=None,
        messages=_turn_messages("上一轮", "好的"),
        reminders=[durable],
    )

    captured: list[Any] = []

    async def stream(messages: list[Any], info: AgentInfo) -> Any:
        captured.append(messages)
        yield "收到"

    class Sink:
        def __init__(self) -> None:
            self.done = asyncio.Event()

        async def __call__(self, event: Any) -> None:
            if isinstance(event, (RunCompleted, RunFailed)):
                self.done.set()

    app = AgentApplication(
        _settings(str(conversations)),
        SnapshotBinding(),
        model_factory=lambda config: FunctionModel(stream_function=stream),
    )
    sink = Sink()
    result = app.submit(
        connection_id=uuid4(),
        player_name="Alex",
        conversation_id=conversation,
        text="这一轮",
        sink=sink,
    )
    assert result.accepted is True
    await asyncio.wait_for(sink.done.wait(), timeout=5)

    # 上一轮的 durable 提醒本轮仍然注入，并随成功轮次继续携带。
    assert any("玩家处于创造模式" in content for content in _user_prompt_texts(captured[-1]))
    rows = _turn_rows(conversations / "Alex" / f"{conversation}.jsonl")
    assert len(rows) == 2
    assert rows[-1]["reminders"] == [
        {"key": "mode", "text": "玩家处于创造模式", "priority": 3}
    ]
    assert store.latest_durable_reminders("Alex", conversation) == [durable]
    await app.shutdown()
