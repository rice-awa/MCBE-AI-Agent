"""回合中途消息（steering）注入通道的离线测试。

覆盖：``SteerInbox`` 的容量与一次性取空、工具循环中注入到下一次请求、
最后一条回复流式期间注入会 redirect 出额外请求、没有 inbox 时行为不变。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
from pydantic_ai import Agent, AgentRunResult, AgentRunResultEvent
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from services.agent.steering import SteerInbox, SteeringCapability
from services.agent.tools.deps import AgentDeps


class _StubGateway:
    """工具用不到世界能力；保留占位以满足 AgentDeps 的形状。"""

    async def fetch_player_snapshot(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("not used in steering tests")


def _deps(inbox: SteerInbox | None) -> AgentDeps:
    return AgentDeps(
        connection_id=uuid4(),
        player_name="Alice",
        snapshots=_StubGateway(),  # type: ignore[arg-type]
        world=_StubGateway(),  # type: ignore[arg-type]
        wiki=_StubGateway(),  # type: ignore[arg-type]
        steering=inbox,
    )


def _user_texts(messages: list[ModelMessage]) -> list[str]:
    texts: list[str] = []
    for message in messages:
        if not isinstance(message, ModelRequest):
            continue
        for part in message.parts:
            if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                texts.append(part.content)
    return texts


def _last_tool_return(messages: list[ModelMessage]) -> Any:
    from pydantic_ai.messages import ToolReturnPart

    if not messages:
        return None
    for part in reversed(getattr(messages[-1], "parts", ())):
        if isinstance(part, ToolReturnPart):
            return part
    return None


def _agent(stream: Any) -> Agent[AgentDeps, str]:
    return Agent(
        FunctionModel(stream_function=stream),
        deps_type=AgentDeps,
        output_type=str,
        capabilities=[SteeringCapability()],
    )


async def _run_stream(
    agent: Agent[AgentDeps, str], deps: AgentDeps
) -> AgentRunResult[str]:
    """生产路径是流式运行；FunctionModel 只有 ``stream_function`` 时也必须走它。"""

    final: AgentRunResult[str] | None = None
    async with agent.run_stream_events("原始任务", deps=deps) as events:
        async for event in events:
            if isinstance(event, AgentRunResultEvent):
                final = event.result
    assert final is not None
    return final


# ---------------------------------------------------------------------------
# SteerInbox
# ---------------------------------------------------------------------------


def test_inbox_is_bounded_and_fifo() -> None:
    inbox = SteerInbox(capacity=2)

    assert inbox.push("first") is True
    assert inbox.push("second") is True
    assert inbox.push("third") is False
    assert len(inbox) == 2

    assert inbox.drain() == ["first", "second"]
    assert len(inbox) == 0
    assert inbox.drain() == []


def test_inbox_requires_positive_capacity() -> None:
    with pytest.raises(ValueError):
        SteerInbox(capacity=0)


# ---------------------------------------------------------------------------
# 注入行为
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_message_pushed_during_tool_call_is_injected_next_request() -> None:
    inbox = SteerInbox(capacity=4)
    requests: list[list[ModelMessage]] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        requests.append(list(messages))
        if _last_tool_return(messages) is None:
            yield {
                0: DeltaToolCall(
                    name="probe", json_args="{}", tool_call_id="call-1"
                )
            }
            return
        yield "已完成。"

    agent = _agent(stream)

    @agent.tool_plain
    async def probe() -> str:
        assert inbox.push("STEER: 改用另一扇门") is True
        return "ok"

    result = await _run_stream(agent, _deps(inbox))

    assert len(requests) == 2
    assert "STEER: 改用另一扇门" in _user_texts(requests[1])
    # 消息进入本轮 new_messages，随本轮 JSONL 一起落盘。
    assert "STEER: 改用另一扇门" in _user_texts(list(result.new_messages()))
    # 只注入一次：第二次请求里不会重复。
    assert _user_texts(requests[1]).count("STEER: 改用另一扇门") == 1


@pytest.mark.asyncio
async def test_message_pushed_while_final_answer_streams_redirects_run() -> None:
    inbox = SteerInbox(capacity=4)
    requests: list[list[ModelMessage]] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        requests.append(list(messages))
        if len(requests) == 1:
            yield "第一段回答，"
            # 模拟最后一条回复流式期间玩家又发了一条消息。
            assert inbox.push("STEER: 再补充一点") is True
            yield "继续。"
            return
        yield "已按补充内容重答。"

    agent = _agent(stream)
    result = await _run_stream(agent, _deps(inbox))

    assert len(requests) == 2
    assert "STEER: 再补充一点" in _user_texts(requests[1])
    assert "已按补充内容重答。" in result.output
    assert "STEER: 再补充一点" in _user_texts(list(result.new_messages()))


@pytest.mark.asyncio
async def test_without_inbox_the_capability_is_a_no_op() -> None:
    requests: list[list[ModelMessage]] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        requests.append(list(messages))
        yield "好的。"

    agent = _agent(stream)
    result = await _run_stream(agent, _deps(None))

    assert len(requests) == 1
    assert _user_texts(list(result.new_messages())) == ["原始任务"]
    assert result.output == "好的。"


@pytest.mark.asyncio
async def test_text_delivery_reset_drops_buffered_text() -> None:
    """``AgentApplication`` 重排残留消息时会复用同一个 sink。"""

    from services.agent.events import RunCompleted, TextDelta, ThinkingDelta
    from services.gateway.delivery import TextDelivery

    published: list[dict[str, Any]] = []
    sent: list[tuple[str, str]] = []

    class _Bus:
        def publish(self, item: dict[str, Any]) -> None:
            published.append(item)

    async def tellraw(text: str, color: str, source: str) -> None:
        sent.append((text, color))

    delivery = TextDelivery(
        player_name="Alice", conversation_id="c-1", bus=_Bus(), tellraw=tellraw
    )
    await delivery(
        TextDelta(
            player_name="Alice",
            conversation_id="c-1",
            response_id="r1",
            text="旧答案。",
        )
    )
    await delivery(
        ThinkingDelta(
            player_name="Alice",
            conversation_id="c-1",
            response_id="r1",
            text="旧思考",
        )
    )

    delivery.reset()
    await delivery(
        RunCompleted(
            player_name="Alice",
            conversation_id="c-1",
            response_id="r2",
            text="新答案",
            usage={"i": 1, "o": 1},
        )
    )

    done = published[-1]
    assert done["type"] == "text.done"
    assert done["response_id"] == "r2"
    # 上一轮的正文与思考缓冲都不能混进新的 text.done / tellraw。
    assert done["text"] == "新答案"
    assert sent[-1] == ("新答案", "§a")
    assert all("旧思考" not in text for text, _ in sent)
