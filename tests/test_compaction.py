"""``services/agent/compaction.py`` 与 summary 存储的离线测试。

全部使用 ``FunctionModel``，不请求真实付费 API。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import (
    CompactionPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from config.settings import CompactionConfig
from services.agent.compaction import (
    compaction_plan,
    maybe_compact,
    plan_keep_messages,
    truncate_summary,
)
from services.agent.context import estimate_tokens, split_turns
from services.agent.history import ConversationStore

# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _turn(i: int, *, size: int = 40) -> list[ModelMessage]:
    return [
        ModelRequest(parts=[UserPromptPart(content=f"user-{i} " + "x" * size)]),
        ModelResponse(parts=[TextPart(content=f"answer-{i} " + "y" * size)]),
    ]


def _history(n: int, *, size: int = 40) -> list[ModelMessage]:
    messages: list[ModelMessage] = []
    for i in range(n):
        messages.extend(_turn(i, size=size))
    return messages


def _summary_model(text: str = "SUMMARY", *, recorder: list | None = None) -> FunctionModel:
    def fn(messages, info: AgentInfo) -> ModelResponse:
        if recorder is not None:
            recorder.append(messages)
        return ModelResponse(parts=[TextPart(content=text)])

    return FunctionModel(fn)


def _params(**overrides):
    base = {
        "model": None,
        "model_settings": None,
        "config": CompactionConfig(
            enabled=True, notify_in_game=False, summary_max_tokens=100
        ),
        "context_window": 100_000,
        "output_reserve": 0,
        "instructions": "",
        "max_history_turns": 2,
        "conversation_id": "conv",
    }
    base.update(overrides)
    return base


def _user_texts(messages: list[ModelMessage]) -> list[str]:
    texts: list[str] = []
    for message in messages:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, UserPromptPart):
                    content = part.content if isinstance(part.content, str) else ""
                    texts.append(content.split(" ", 1)[0])
    return texts


def _has_compaction(messages: list[ModelMessage]) -> bool:
    return any(
        isinstance(part, CompactionPart)
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
    )


# ---------------------------------------------------------------------------
# plan_keep_messages / compaction_plan
# ---------------------------------------------------------------------------


def test_plan_keep_messages_respects_tail_turns() -> None:
    history = _history(6)
    keep = plan_keep_messages(
        history, max_history_turns=2, budget=100_000, summary_max_tokens=100
    )
    # 6 轮，每轮 2 条消息；保留最后 2 轮 = 4 条。
    assert keep == 4


def test_plan_reduces_tail_when_budget_is_tight() -> None:
    history = _history(6, size=2000)
    budget = estimate_tokens(_turn(0, size=2000)) * 2 + 50  # 只够大约一轮多
    keep = plan_keep_messages(
        history, max_history_turns=6, budget=budget, summary_max_tokens=100
    )
    assert len(split_turns(history[-keep:])) >= 1
    assert keep < len(history)


def test_compaction_plan_none_when_under_budget() -> None:
    history = _history(2)
    assert (
        compaction_plan(
            history,
            enabled=True,
            context_window=100_000,
            output_reserve=0,
            instructions="",
            max_history_turns=2,
            summary_max_tokens=100,
        )
        is None
    )


def test_compaction_plan_none_when_budget_non_positive() -> None:
    """极小窗口 + 大输出预留使预算 ≤ 0 时不触发（否则 harness 会因 max_tokens 非正报错）。"""
    history = _history(6)
    assert (
        compaction_plan(
            history,
            enabled=True,
            context_window=500,
            output_reserve=1024,  # 预算 = 500 - 1024 - 0 < 0
            instructions="",
            max_history_turns=2,
            summary_max_tokens=100,
        )
        is None
    )


def test_compaction_plan_none_when_disabled() -> None:
    history = _history(6)
    assert (
        compaction_plan(
            history,
            enabled=False,
            context_window=10,
            output_reserve=0,
            instructions="",
            max_history_turns=2,
            summary_max_tokens=100,
        )
        is None
    )


# ---------------------------------------------------------------------------
# maybe_compact
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_no_llm_call_when_under_budget() -> None:
    history = _history(2)
    recorder: list = []
    summary_model = _summary_model(recorder=recorder)
    outcome = await maybe_compact(history, **_params(model=summary_model))
    assert outcome.status == "skipped"
    assert recorder == []
    assert outcome.history == history


@pytest.mark.asyncio
async def test_compaction_summarizes_old_turns_keeps_tail() -> None:
    history = _history(6)
    recorder: list = []
    summary_model = _summary_model("KEY-FACTS", recorder=recorder)
    outcome = await maybe_compact(
        history, **_params(model=summary_model, context_window=estimate_tokens(history) - 10)
    )
    assert outcome.status == "summarized"
    assert len(recorder) == 1
    assert _has_compaction(outcome.history)
    # 摘要前缀 + 末 2 轮（4 条）。
    assert outcome.kept_messages == 4
    assert _user_texts(outcome.history) == ["user-4", "user-5"]
    # 摘要消息在首位。
    assert isinstance(outcome.history[0], ModelRequest)
    assert isinstance(outcome.history[0].parts[0], CompactionPart)


@pytest.mark.asyncio
async def test_compaction_keeps_tool_call_pairs_intact() -> None:
    history: list[ModelMessage] = []
    for i in range(4):
        history.append(ModelRequest(parts=[UserPromptPart(content=f"u{i} " + "x" * 30)]))
        history.append(
            ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="get_player_snapshot",
                        args={"i": i},
                        tool_call_id=f"call-{i}",
                    )
                ]
            )
        )
        history.append(
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name="get_player_snapshot",
                        content={"ok": i},
                        tool_call_id=f"call-{i}",
                    )
                ]
            )
        )
        history.append(ModelResponse(parts=[TextPart(content=f"a{i} " + "y" * 30)]))

    summary_model = _summary_model("S")
    outcome = await maybe_compact(
        history, **_params(model=summary_model, context_window=estimate_tokens(history) - 10)
    )
    assert outcome.status == "summarized"
    # 结果不以孤立的 ToolReturnPart 开头。
    first = outcome.history[0]
    assert not (
        isinstance(first, ModelRequest)
        and first.parts
        and isinstance(first.parts[0], ToolReturnPart)
    )
    # 每个保留的 tool_call 都有对应 tool_return。
    calls = {
        p.tool_call_id
        for m in outcome.history
        if isinstance(m, ModelResponse)
        for p in m.parts
        if isinstance(p, ToolCallPart)
    }
    returns = {
        p.tool_call_id
        for m in outcome.history
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, ToolReturnPart)
    }
    assert calls == returns


@pytest.mark.asyncio
async def test_summary_failure_falls_back() -> None:
    history = _history(6)

    def boom(messages, info):
        raise ModelAPIError(model_name="m", message="fail")

    model = FunctionModel(boom)
    outcome = await maybe_compact(
        history, **_params(model=model, context_window=estimate_tokens(history) - 10)
    )
    assert outcome.status == "failed"
    # FallbackCompaction 兜到滑动窗口（无摘要），降级原因记为 NO_SUMMARY。
    assert outcome.code == "NO_SUMMARY"
    # 降级为原历史。
    assert outcome.history == history


@pytest.mark.asyncio
async def test_summary_timeout_falls_back() -> None:
    history = _history(6)

    async def hang(messages, info):
        await asyncio.sleep(5)
        return ModelResponse(parts=[TextPart(content="late")])

    model = FunctionModel(hang)
    outcome = await maybe_compact(
        history,
        **_params(
            model=model,
            context_window=estimate_tokens(history) - 10,
            config=CompactionConfig(enabled=True, notify_in_game=False, timeout_seconds=0.05),
        ),
    )
    assert outcome.status == "failed"
    assert outcome.code == "TIMEOUT"
    assert outcome.history == history


@pytest.mark.asyncio
async def test_cancellation_propagates() -> None:
    history = _history(6)

    async def hang(messages, info):
        await asyncio.sleep(5)
        return ModelResponse(parts=[TextPart(content="late")])

    model = FunctionModel(hang)
    task = asyncio.create_task(
        maybe_compact(
            history, **_params(model=model, context_window=estimate_tokens(history) - 10)
        )
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_second_compaction_is_incremental() -> None:
    """落盘的旧摘要会进入下一次摘要输入（增量摘要），不重复整段历史。"""
    history = _history(6)
    first_model = _summary_model("SUMMARY-1")
    first = await maybe_compact(
        history,
        **_params(model=first_model, context_window=estimate_tokens(history) - 10),
    )
    assert first.status == "summarized"

    # 续两轮，再触发一次；这次历史以落盘摘要前缀开头。
    longer = list(first.history) + _turn(6) + _turn(7)
    recorder: list = []
    second_model = _summary_model("SUMMARY-2", recorder=recorder)
    second = await maybe_compact(
        longer,
        **_params(
            model=second_model,
            context_window=estimate_tokens(longer) - 10,
            previous_covered_turns=first.covered_turns,
        ),
    )
    assert second.status == "summarized"
    # 摘要模型的输入里包含第一次的摘要正文（说明 harness 识别旧摘要并做增量）。
    blob = repr(recorder[0])
    assert "SUMMARY-1" in blob
    assert second.covered_turns > first.covered_turns


# ---------------------------------------------------------------------------
# 截断
# ---------------------------------------------------------------------------


def test_truncate_summary_keeps_metadata() -> None:
    prefix = [
        ModelRequest(
            parts=[
                CompactionPart(
                    content="A" * 5000,
                    metadata={"pydantic-ai-harness.compaction.summary.v1": True},
                )
            ]
        )
    ]
    out = truncate_summary(prefix, max_tokens=100)
    assert estimate_tokens(out) <= 100 + 8  # 消息开销容忍
    part = out[0].parts[0]
    assert isinstance(part, CompactionPart)
    assert part.metadata == {"pydantic-ai-harness.compaction.summary.v1": True}
    assert len(part.content) < 5000


# ---------------------------------------------------------------------------
# 存储往返
# ---------------------------------------------------------------------------


def _seed_turns(store: ConversationStore, player: str, conv: str) -> None:
    store.create_conversation(player, conv)
    for i in range(3):
        store.append_turn(
            player,
            conv,
            run_id=f"run-{i}",
            user=f"user-{i}",
            assistant=f"answer-{i}",
            usage={"i": 1, "o": 1},
            messages=_turn(i),
        )


def test_storage_summary_roundtrip(tmp_path: Path) -> None:
    store = ConversationStore(tmp_path / "conversations")
    player, conv = "Alice", "c-test"
    _seed_turns(store, player, conv)

    path = store._conversation_path(player, conv)
    before = path.read_text(encoding="utf-8").splitlines()
    turn_lines = [line for line in before if '"kind": "turn"' in line]
    assert len(turn_lines) == 3

    # 摘要前缀（一条 CompactionPart 消息）+ 保留最后 2 条（最后一个 turn 的 2 条消息）。
    summary_msg = ModelRequest(
        parts=[
            CompactionPart(
                content="SUMMARY",
                metadata={"pydantic-ai-harness.compaction.summary.v1": True},
            )
        ]
    )
    store.append_summary(
        player,
        conv,
        run_id="run-summary",
        messages=[summary_msg],
        kept_messages=2,
        covered_turns=2,
        provider="main",
        model="test-model",
        usage={"i": 5, "o": 6},
    )

    # turn 行逐字节不变。
    after = path.read_text(encoding="utf-8").splitlines()
    after_turn_lines = [line for line in after if '"kind": "turn"' in line]
    assert after_turn_lines == turn_lines

    # 轮次计数不变。
    assert [entry["message_count"] for entry in store.list(player)] == [3]

    # load 返回摘要 + 末 2 条：摘要前缀 + 最后一个 turn 的 2 条消息。
    loaded = store.load(player, conv)
    assert _has_compaction(loaded)
    assert isinstance(loaded[0], ModelRequest)
    assert isinstance(loaded[0].parts[0], CompactionPart)
    # 末 2 条 = user-2 / answer-2。
    assert _user_texts(loaded) == ["user-2"]


def test_storage_load_without_summary_is_all_turns(tmp_path: Path) -> None:
    store = ConversationStore(tmp_path / "conversations")
    player, conv = "Bob", "c-plain"
    _seed_turns(store, player, conv)
    loaded = store.load(player, conv)
    assert _user_texts(loaded) == ["user-0", "user-1", "user-2"]


def test_storage_corrupt_summary_ignored(tmp_path: Path) -> None:
    store = ConversationStore(tmp_path / "conversations")
    player, conv = "Cara", "c-corrupt"
    _seed_turns(store, player, conv)
    path = store._conversation_path(player, conv)
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"kind": "summary", "version": 1, "kept_messages": -1}\n')
        handle.write('{"kind": "summary" broken line\n')
    # 损坏 summary 被忽略，退回全量 turn。
    loaded = store.load(player, conv)
    assert _user_texts(loaded) == ["user-0", "user-1", "user-2"]
    assert store.latest_summary_covered_turns(player, conv) == 0


def test_storage_summary_boundary_keeps_tail_after_appended_turns(tmp_path: Path) -> None:
    """摘要落盘后再追加轮次，未被摘要覆盖的尾部轮次不会丢失（绝对边界语义）。"""

    store = ConversationStore(tmp_path / "conversations")
    player, conv = "Dave", "c-boundary"
    _seed_turns(store, player, conv)

    summary_msg = ModelRequest(
        parts=[
            CompactionPart(
                content="SUMMARY",
                metadata={"pydantic-ai-harness.compaction.summary.v1": True},
            )
        ]
    )
    # 覆盖前 2 条（turn0），保留 turn1/turn2 原文。
    store.append_summary(
        player,
        conv,
        run_id="run-summary",
        messages=[summary_msg],
        kept_messages=4,
        covered_turns=1,
        provider="main",
        model="test-model",
        usage={"i": 1, "o": 1},
    )
    assert _user_texts(store.load(player, conv)) == ["user-1", "user-2"]

    # 摘要之后再追加两轮：它们必须原样出现在历史尾部，而不是被窗口滑掉。
    store.append_turn(
        player, conv, run_id="run-3", user="user-3", assistant="answer-3",
        usage={"i": 1, "o": 1}, messages=_turn(3),
    )
    store.append_turn(
        player, conv, run_id="run-4", user="user-4", assistant="answer-4",
        usage={"i": 1, "o": 1}, messages=_turn(4),
    )
    assert _user_texts(store.load(player, conv)) == ["user-1", "user-2", "user-3", "user-4"]


@pytest.mark.asyncio
async def test_repeated_compaction_keeps_absolute_boundary(tmp_path: Path) -> None:
    """多次压缩时 ``covered_messages`` 必须相对落盘 turn 流，而不是有效历史长度。

    旧实现用 ``len(有效历史) - kept_messages`` 计算边界，会把前一条摘要自带的消息
    也计入分母；第二次压缩后 ``load()`` 于是把已经摘要过的 turn 又读回来。这里连续
    压缩两次，断言最终历史只有「新摘要 + 最后一轮原文」。
    """

    store = ConversationStore(tmp_path / "conversations")
    player, conv = "Eve", "c-repeat"
    _seed_turns(store, player, conv)  # 3 turns = 6 messages

    cfg = CompactionConfig(enabled=True, notify_in_game=False, summary_max_tokens=100)

    async def compact_once(history: list[ModelMessage], text: str):
        return await maybe_compact(
            history,
            model=_summary_model(text),
            model_settings=None,
            config=cfg,
            context_window=estimate_tokens(history) - 5,  # 略超预算
            output_reserve=0,
            instructions="",
            max_history_turns=1,
            conversation_id=conv,
        )

    first = await compact_once(store.load(player, conv), "S1")
    assert first.status == "summarized"
    assert first.kept_messages == 2
    store.append_summary(
        player,
        conv,
        run_id="sum-1",
        messages=first.history[: len(first.history) - first.kept_messages],
        kept_messages=first.kept_messages,
        covered_turns=first.covered_turns,
        provider="main",
        model="test-model",
        usage=None,
    )
    assert _user_texts(store.load(player, conv)) == ["user-2"]

    # 追加两轮后再次压缩：旧摘要 + turn2/turn3 都应被新摘要吸收，只留 turn4 原文。
    store.append_turn(
        player, conv, run_id="run-3", user="user-3", assistant="answer-3",
        usage=None, messages=_turn(3),
    )
    store.append_turn(
        player, conv, run_id="run-4", user="user-4", assistant="answer-4",
        usage=None, messages=_turn(4),
    )
    loaded = store.load(player, conv)
    assert _user_texts(loaded) == ["user-2", "user-3", "user-4"]

    second = await compact_once(loaded, "S2")
    assert second.status == "summarized"
    assert second.kept_messages == 2
    store.append_summary(
        player,
        conv,
        run_id="sum-2",
        messages=second.history[: len(second.history) - second.kept_messages],
        kept_messages=second.kept_messages,
        covered_turns=second.covered_turns,
        provider="main",
        model="test-model",
        usage=None,
    )

    final = store.load(player, conv)
    # 落盘 turn 流共 10 条，绝对边界 = 10 - 2 = 8，尾部只剩 turn4。
    assert len(final) == 1 + 2
    assert isinstance(final[0], ModelRequest)
    assert isinstance(final[0].parts[0], CompactionPart)
    assert _user_texts(final) == ["user-4"]
