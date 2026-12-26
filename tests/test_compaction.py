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
    CompactionPlan,
    compact_request,
    compaction_plan,
    maybe_compact,
    resolve_keep_tokens,
    resolve_threshold,
    truncate_summary,
)
from services.agent.context import estimate_tokens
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


def _config(**overrides) -> CompactionConfig:
    base = {"enabled": True, "notify_in_game": False, "summary_max_tokens": 100}
    base.update(overrides)
    return CompactionConfig(**base)


def _plan(*, threshold: int = 1_000, keep_tokens: int = 30) -> CompactionPlan:
    """直接构造 plan：``maybe_compact`` 只按 plan 执行，不再自行判断触发。"""

    return CompactionPlan(threshold=threshold, keep_tokens=keep_tokens)


def _params(plan: CompactionPlan, **overrides):
    base = {
        "plan": plan,
        "model": None,
        "model_settings": None,
        "config": _config(),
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
# resolve_threshold / resolve_keep_tokens / compaction_plan
# ---------------------------------------------------------------------------


def test_mid_turn_compaction_protects_unresolved_and_latest_pair() -> None:
    messages: list[ModelMessage] = [ModelRequest(parts=[UserPromptPart("做游戏")])]
    for key, status in (("a", "ok"), ("b", "unknown"), ("c", "ok")):
        messages.append(ModelResponse(parts=[
            ToolCallPart("run_workspace", {"data": key * 600}, tool_call_id=key)
        ]))
        messages.append(ModelRequest(parts=[
            ToolReturnPart("run_workspace", {"status": status, "data": key * 5000}, tool_call_id=key),
        ]))
    messages[-1].parts.append(UserPromptPart("改成五分制"))
    result = compact_request(messages, 1000, _config())
    assert _user_texts(result) == ["做游戏", "改成五分制"]
    assert result[3:] == messages[3:]
    assert estimate_tokens(result) < estimate_tokens(messages)
    assert "原结果 a" in str(result[2].parts)
    assert "原结果" not in str(messages[2].parts)


def test_resolve_threshold_defaults_to_three_quarters() -> None:
    threshold = resolve_threshold(
        config=_config(), context_window=100_000, output_reserve=0, instructions=""
    )
    assert threshold == 75_000
    assert resolve_threshold(
        config=_config(trigger_ratio=None), context_window=100_000,
        output_reserve=0, instructions="",
    ) == 100_000


def test_resolve_threshold_uses_trigger_tokens() -> None:
    threshold = resolve_threshold(
        config=_config(trigger_tokens=5_000),
        context_window=100_000,
        output_reserve=0,
        instructions="",
    )
    assert threshold == 5_000


def test_resolve_threshold_uses_trigger_ratio() -> None:
    threshold = resolve_threshold(
        config=_config(trigger_ratio=0.5),
        context_window=100_000,
        output_reserve=0,
        instructions="",
    )
    assert threshold == 50_000


def test_resolve_threshold_caps_at_real_budget() -> None:
    # 配置只允许提前压缩：50k 的配置值遇到更小的真实预算时取预算。
    threshold = resolve_threshold(
        config=_config(trigger_tokens=50_000),
        context_window=10_000,
        output_reserve=0,
        instructions="",
    )
    assert threshold == 10_000


def test_resolve_threshold_none_when_budget_non_positive() -> None:
    assert (
        resolve_threshold(
            config=_config(),
            context_window=500,
            output_reserve=1024,
            instructions="",
        )
        is None
    )


def test_resolve_keep_tokens_leaves_headroom() -> None:
    config = _config(summary_max_tokens=1_200, keep_ratio=0.5)
    assert resolve_keep_tokens(threshold=50_000, config=config) == 23_800


def test_resolve_keep_tokens_floor_is_one() -> None:
    config = _config(summary_max_tokens=1_200, keep_ratio=0.5)
    assert resolve_keep_tokens(threshold=100, config=config) == 1


def test_compaction_plan_none_when_under_threshold() -> None:
    history = _history(2)
    assert (
        compaction_plan(
            history,
            config=_config(),
            context_window=100_000,
            output_reserve=0,
            instructions="",
        )
        is None
    )


def test_compaction_plan_none_when_budget_non_positive() -> None:
    """极小窗口 + 大输出预留使预算 ≤ 0 时不触发（阈值没有可用空间）。"""
    history = _history(6)
    assert (
        compaction_plan(
            history,
            config=_config(),
            context_window=500,
            output_reserve=1024,  # 预算 = 500 - 1024 - 0 < 0
            instructions="",
        )
        is None
    )


def test_compaction_plan_none_when_disabled() -> None:
    history = _history(6)
    assert (
        compaction_plan(
            history,
            config=_config(enabled=False),
            context_window=10,
            output_reserve=0,
            instructions="",
        )
        is None
    )


def test_compaction_plan_carries_threshold_and_keep_tokens() -> None:
    history = _history(6)
    plan = compaction_plan(
        history,
        config=_config(trigger_tokens=150, keep_ratio=0.5),
        context_window=100_000,
        output_reserve=0,
        instructions="",
    )
    assert plan is not None
    assert plan.threshold == 150
    assert plan.keep_tokens == max(1, 150 // 2 - 100)


# ---------------------------------------------------------------------------
# maybe_compact
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_strategy_returning_history_unchanged_is_skipped() -> None:
    """尾部目标覆盖全部历史时策略原样返回：记为 skipped，不调用摘要模型。"""

    history = _history(3)
    recorder: list = []
    summary_model = _summary_model(recorder=recorder)
    outcome = await maybe_compact(
        history, **_params(_plan(keep_tokens=10_000), model=summary_model)
    )
    assert outcome.status == "skipped"
    assert outcome.code is None
    assert recorder == []
    assert outcome.history == history


@pytest.mark.asyncio
async def test_compaction_summarizes_old_turns_keeps_tail() -> None:
    history = _history(6)
    recorder: list = []
    summary_model = _summary_model("KEY-FACTS", recorder=recorder)
    outcome = await maybe_compact(
        history, **_params(_plan(keep_tokens=30), model=summary_model)
    )
    assert outcome.status == "summarized"
    assert len(recorder) == 1
    assert _has_compaction(outcome.history)
    # 摘要前缀 + 满足 keep_tokens 的尾部：harness 按内容 token 取最短后缀，
    # 尾部可以是「上一条回答 + 最后一轮」，不强制对齐用户轮次。
    assert outcome.kept_messages == 3
    assert outcome.history[1:] == history[-outcome.kept_messages :]
    assert _user_texts(outcome.history) == ["user-5"]
    # 摘要消息在首位。
    assert isinstance(outcome.history[0], ModelRequest)
    assert isinstance(outcome.history[0].parts[0], CompactionPart)


@pytest.mark.asyncio
async def test_compaction_tail_meets_keep_tokens_and_total_stays_below_threshold() -> None:
    """AC4：尾部原文满足 keep_tokens，压缩后总量严格小于阈值。"""

    history = _history(8)
    threshold, keep_tokens = 120, 40
    outcome = await maybe_compact(
        history,
        **_params(
            _plan(threshold=threshold, keep_tokens=keep_tokens),
            model=_summary_model("S"),
        ),
    )
    assert outcome.status == "summarized"
    tail = outcome.history[len(outcome.history) - outcome.kept_messages :]
    # 估算含消息开销，因此它是内容 token 的下界。
    assert estimate_tokens(tail) >= keep_tokens
    assert estimate_tokens(outcome.history) < threshold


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
        history, **_params(_plan(keep_tokens=30), model=summary_model)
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
async def test_summary_failure_is_failed_without_fallback() -> None:
    history = _history(6)

    def boom(messages, info):
        raise ModelAPIError(model_name="m", message="fail")

    model = FunctionModel(boom)
    outcome = await maybe_compact(history, **_params(_plan(), model=model))
    assert outcome.status == "failed"
    # 只有摘要一层：不再退化为滑动窗口。
    assert outcome.code == "LLM_ERROR"
    # 失败返回原历史，由调用方决定紧急裁剪。
    assert outcome.history == history


@pytest.mark.asyncio
async def test_summary_timeout_is_failed() -> None:
    history = _history(6)

    async def hang(messages, info):
        await asyncio.sleep(5)
        return ModelResponse(parts=[TextPart(content="late")])

    model = FunctionModel(hang)
    outcome = await maybe_compact(
        history,
        **_params(
            _plan(),
            model=model,
            config=_config(timeout_seconds=0.05),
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
        maybe_compact(history, **_params(_plan(), model=model))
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
        history, **_params(_plan(keep_tokens=30), model=first_model)
    )
    assert first.status == "summarized"

    # 续两轮，再触发一次；这次历史以落盘摘要前缀开头。
    longer = list(first.history) + _turn(6) + _turn(7)
    recorder: list = []
    second_model = _summary_model("SUMMARY-2", recorder=recorder)
    second = await maybe_compact(
        longer,
        **_params(
            _plan(keep_tokens=30),
            model=second_model,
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
            plan=_plan(keep_tokens=30),
            model=_summary_model(text),
            model_settings=None,
            config=cfg,
            conversation_id=conv,
        )

    first = await compact_once(store.load(player, conv), "S1")
    assert first.status == "summarized"
    # 尾部从 turn1 的回答开始：harness 按内容 token 取最短后缀，不强制对齐轮次。
    assert first.kept_messages == 3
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
    assert second.kept_messages == 3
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
    # 落盘 turn 流共 10 条，绝对边界 = 10 - 3 = 7，尾部为 turn3 的回答 + turn4。
    assert len(final) == 1 + 3
    assert isinstance(final[0], ModelRequest)
    assert isinstance(final[0].parts[0], CompactionPart)
    assert _user_texts(final) == ["user-4"]
