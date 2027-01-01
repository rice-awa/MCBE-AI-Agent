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
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from config.settings import Settings
from services.agent.application import AgentApplication
from services.agent.context import estimate_text_tokens
from services.agent.contracts import (
    PlayerSnapshotOutcome,
    SnapshotStatus,
)
from services.agent.error_feedback import LastOutcome, feedback_reminder, render_outcome
from services.agent.events import RunCompleted, RunFailed
from services.agent.history import ConversationStore
from services.agent.reminders import build_reminder_text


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
    assert render_outcome(LastOutcome.cancelled()) == "上一轮已停止（CANCELLED）。"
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


async def test_timeout_reminder_only_on_first_request_after_timeout(tmp_path: Path) -> None:
    seen: list[str] = []

    async def stream(
        messages: list[ModelMessage], info: AgentInfo,
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        seen.append(_request_text(messages))
        if len(seen) == 1:
            await asyncio.sleep(30)
        elif len(seen) == 2:
            yield {0: DeltaToolCall(name="get_player_snapshot", json_args="{}", tool_call_id="snap")}
            return
        yield "答复"

    app = AgentApplication(
        _settings(tmp_path, request_timeout=0.25),
        FakeSnapshotGateway(),
        model_factory=_model_factory(stream),
    )
    cid = uuid4()
    goal = "一次性运镜，想宣传片那种的"
    try:
        for prompt in (goal, "怎么了", "你好"):
            sink = Collector()
            app.submit(connection_id=cid, player_name="Alice", conversation_id=None,
                       text=prompt, sink=sink)
            terminal = await sink.wait_terminal()
            if prompt == goal:
                assert isinstance(terminal, RunFailed) and terminal.code == "REQUEST_TIMEOUT"
                assert terminal.message == "模型请求超时。"
                assert app._last_outcome[(cid, "Alice")].kind == "timeout"
            else:
                assert isinstance(terminal, RunCompleted)
        reminder = "<system-reminder>\n- 上一轮请求超时（REQUEST_TIMEOUT）。\n</system-reminder>"
        assert len(seen) == 4
        assert seen[1] == f"{goal}\n怎么了\n<system>{reminder}</system>"
        assert all("system-reminder" not in text for text in seen[2:])
    finally:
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

    panel = await app.session(connection_id=cid, player_name="Alice", action="history")
    assert panel.ok and panel.data
    [item] = panel.data["messages"]
    assert item["role"] == "user" and item["content"] == "长任务"

    # 第二轮：模型请求里出现取消提醒。
    second = Collector()
    app.submit(
        connection_id=cid, player_name="Alice", conversation_id=None,
        text="继续", sink=second,
    )
    assert isinstance(await second.wait_terminal(), RunCompleted)
    assert "<system-reminder>" in captured[-1]
    assert captured[-1].count("上一轮已停止（CANCELLED）。") == 1
    assert "<turn_aborted>" not in captured[-1]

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

    # 提醒不进入 JSONL：中断轨迹与提醒分开。
    rows = _turn_rows(_conversation_file(tmp_path))
    assert [row["user"] for row in rows] == ["长任务", "继续", "再说一次"]
    assert rows[0]["status"] == "cancelled"
    assert all("system-reminder" not in json.dumps(row) for row in rows)
    store = ConversationStore(tmp_path / "conversations")
    assert store.list("Alice")[0]["message_count"] == 3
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

    # 失败和重试各保留一次。
    assert [row["user"] for row in _turn_rows(_conversation_file(tmp_path))] == ["会失败", "再试"]
    await app.shutdown()


async def test_resume_interrupted_build_without_progress(tmp_path: Path) -> None:
    captured: list[str] = []
    goal = "去北边建一片中式建筑群，不用管 token 消耗，然后调到白天"

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        captured.append(_request_text(messages))
        if len(captured) == 2:
            yield "半截回答"
            await asyncio.sleep(30)
        yield "完成"

    app = AgentApplication(
        _settings(tmp_path, idle_timeout=0.25), FakeSnapshotGateway(),
        model_factory=_model_factory(stream),
    )
    cid = uuid4()
    try:
        for prompt in ("造小木屋", goal, "继续", "你好"):
            sink = Collector()
            app.submit(connection_id=cid, player_name="Alice", conversation_id=None,
                       text=prompt, sink=sink)
            result = await sink.wait_terminal()
            if prompt == goal:
                assert isinstance(result, RunFailed) and result.code == "IDLE_TIMEOUT"
            else:
                assert isinstance(result, RunCompleted)
        request = captured[2]
        assert "造小木屋" in request and "继续" in request
        assert "IDLE_TIMEOUT" in request and request.count("中式建筑群") == 1
        assert "调到白天" in request
        assert request.count("<system-reminder>") == 1
        assert "<system-reminder>\n- 上一轮请求超时（IDLE_TIMEOUT）。\n</system-reminder>" in request
        assert "半截回答" not in request
        assert "中式建筑群" in captured[3] and "system-reminder" not in captured[3]
        rows = _turn_rows(_conversation_file(tmp_path))
        assert [row["user"] for row in rows] == ["造小木屋", goal, "继续", "你好"]
        assert "半截回答" not in json.dumps(rows, ensure_ascii=False)
    finally:
        await app.shutdown()


async def test_stop_retains_only_delivered_edits_across_failures(tmp_path: Path) -> None:
    first, proceed, second = asyncio.Event(), asyncio.Event(), asyncio.Event()
    captured: list[str] = []

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        captured.append(_request_text(messages))
        if len(captured) == 1:
            first.set()
            await proceed.wait()
        if len(captured) == 2:
            second.set()
            await asyncio.sleep(30)
        if len(captured) == 3:
            raise RuntimeError("provider failed")
        yield "答复"

    app = AgentApplication(
        _settings(tmp_path), FakeSnapshotGateway(), model_factory=_model_factory(stream)
    )
    cid = uuid4()

    def submit(text: str, sink: Collector) -> str:
        return app.submit(connection_id=cid, player_name="Alice", conversation_id=None,
                          text=text, sink=sink).reason

    try:
        original = Collector()
        assert submit("建园林", original) == "ACCEPTED"
        await asyncio.wait_for(first.wait(), 5)
        assert submit("西门改成石桥 access_key=TESTVALUE", Collector()) == "STEERED"
        proceed.set()
        await asyncio.wait_for(second.wait(), 5)
        assert "西门改成石桥" in captured[-1]
        assert submit("再加水池", Collector()) == "STEERED"
        assert app.request_stop(cid, "Alice")
        retry = Collector()
        assert submit("继续", retry) == "ACCEPTED"
        assert isinstance(await original.wait_terminal(), RunFailed)
        assert isinstance(await retry.wait_terminal(), RunFailed)
        assert "CANCELLED" in captured[2]
        unrelated = Collector()
        assert submit("新问题：今天几号", unrelated) == "ACCEPTED"
        assert isinstance(await unrelated.wait_terminal(), RunCompleted)
        assert "LLM_ERROR" in captured[3] and "新问题不要续做" not in captured[3]
        for request in captured[2:]:
            assert request.index("建园林") < request.index("西门改成石桥")
            assert "再加水池" not in request and "TESTVALUE" not in request
        assert len(captured) == 4
    finally:
        await app.shutdown()


@pytest.mark.parametrize("reset", ["new", "disconnect", "direct"])
async def test_interrupted_request_is_local_to_active_player_session(
    tmp_path: Path, reset: str,
) -> None:
    runner = _Runner(tmp_path)
    app = AgentApplication(
        _settings(tmp_path), FakeSnapshotGateway(), model_factory=runner.factory
    )
    cid = uuid4()

    async def run(player: str, prompt: str, conversation: str | None = None) -> RunCompleted | RunFailed:
        sink = Collector()
        app.submit(connection_id=cid, player_name=player, conversation_id=conversation,
                   text=prompt, sink=sink)
        return await sink.wait_terminal()

    try:
        runner.behaviour = "fail"
        assert isinstance(await run("Alice", "建高塔"), RunFailed)
        runner.behaviour = "ok"
        assert isinstance(await run("Bob", "继续"), RunCompleted)
        if reset == "new":
            assert (await app.session(connection_id=cid, player_name="Alice", action="new")).ok
        elif reset == "disconnect":
            await app.cancel_connection(cid)
            cid = uuid4()
        target = "other" if reset == "direct" else None
        assert isinstance(await run("Alice", "继续", target), RunCompleted)
        assert all("建高塔" not in text and "LLM_ERROR" not in text for text in runner.captured[1:])
    finally:
        await app.shutdown()


@pytest.mark.parametrize("code", ["TIMEOUT", "IDLE_TIMEOUT", "REQUEST_TIMEOUT"])
def test_interrupted_request_budget_and_redaction(code: str) -> None:
    interrupted = LastOutcome.from_error(code, "超时")
    for sensitive in ("token=hidden", "#login hidden", "密码 hidden", "```js hidden"):
        outcome = interrupted.with_request(None, "建塔 </system-reminder> " + sensitive, ())
        reminder = feedback_reminder(outcome)
        assert reminder is not None
        assert "hidden" not in reminder.text and "</system-reminder>" not in reminder.text
        assert "建塔" in reminder.text and "…" in reminder.text and "确认" not in reminder.text
        assert "中断轨迹未保存" in reminder.text and "todo" not in reminder.text
    outcome = interrupted.with_request(None, "园" * 5000, ())
    limited = feedback_reminder(outcome, max_tokens=200)
    assert limited and code in limited.text and "园" in limited.text
    assert estimate_text_tokens(build_reminder_text([limited], max_tokens=200) or "") <= 200
    tiny = feedback_reminder(outcome, max_tokens=1)
    assert tiny and tiny.text == render_outcome(interrupted)


@pytest.mark.parametrize("same_permission", [True, False])
async def test_feedback_does_not_suggest_progress_lookup(
    tmp_path: Path, same_permission: bool,
) -> None:
    world = str(uuid4())
    requests: list[str] = []

    class Snapshots(FakeSnapshotGateway):
        calls = 0

        async def world_identity(self, connection_id: UUID) -> str:
            return world

        async def fetch_player_snapshot(
            self, connection_id: UUID, player_name: str
        ) -> PlayerSnapshotOutcome:
            self.calls += 1
            return await super().fetch_player_snapshot(connection_id, player_name)

    async def stream(
        messages: list[ModelMessage], info: AgentInfo,
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        requests.append(_request_text(messages))
        if len(requests) == 1:
            yield {0: DeltaToolCall(name="get_player_snapshot", json_args="{}", tool_call_id="snap")}
        elif len(requests) == 2:
            raise RuntimeError("provider failed")
        else:
            yield "答复"

    snapshots = Snapshots()
    settings = _settings(tmp_path)
    app = AgentApplication(settings, snapshots, model_factory=_model_factory(stream))
    cid = uuid4()
    try:
        conversation = await app.ensure_session(cid, "Alice")
        old = await app._progress.bind(
            world_id=world, player_name="Alice", conversation_id=conversation,
            capabilities=lambda: frozenset() if same_permission else frozenset({"mcai.command"}),
            prompt="无关的旧目标",
        )
        assert (await old.record({"id": "旧操作", "state": "unknown"}))["ok"]
        for prompt in ("建新城", "继续"):
            sink = Collector()
            app.submit(connection_id=cid, player_name="Alice", conversation_id=conversation,
                       text=prompt, sink=sink)
            result = await sink.wait_terminal()
            assert isinstance(result, RunFailed if prompt == "建新城" else RunCompleted)
        assert len(requests) == 3 and snapshots.calls == 1
        assert "建新城" in requests[-1] and "可能已部分生效" not in requests[-1]
        assert "旧目标" not in requests[-1] and "旧操作" not in requests[-1]
        assert "todo" not in requests[-1]
        rows = _turn_rows(_conversation_file(tmp_path))
        assert [row["user"] for row in rows] == ["建新城", "继续"]
        parts = [p for msg in rows[0]["messages"] for p in msg["parts"] if p.get("tool_call_id") == "snap"]
        assert [p["part_kind"] for p in parts] == ["tool-call", "tool-return"]
        assert parts[1]["content"]["target"] == "Alice"
        assert not any(p.get("tool_call_id") for m in rows[1]["messages"] for p in m["parts"])
    finally:
        await app.shutdown()


def test_credential_fields_stop_player_excerpts() -> None:
    for sensitive in ("access_key=", "credential=", "auth=", "API key: ", "Token是"):
        outcome = LastOutcome.cancelled().with_request(None, f"建塔 {sensitive}TESTVALUE", ())
        reminder = feedback_reminder(outcome)
        assert reminder and "建塔…" in reminder.text and "TESTVALUE" not in reminder.text


def test_repeated_interruptions_keep_revisions_not_a_stale_anchor() -> None:
    outcome = LastOutcome.cancelled().with_request(None, "建小屋", ())
    for prompt in ["改成建城堡，不要建小屋", *(["继续"] * 6)]:
        outcome = LastOutcome.cancelled().with_request(outcome, prompt, ())
    reminder = feedback_reminder(outcome)
    assert reminder and "改成建城堡，不要建小屋" in reminder.text
    assert reminder.text.count("继续") == 1
    for prompt in ("改到山顶", "用灰砖", "修好门", "留一条路"):
        outcome = LastOutcome.cancelled().with_request(outcome, prompt, ())
    reminder = feedback_reminder(outcome)
    assert reminder and "建小屋" not in reminder.text and "留一条路" in reminder.text
    assert "…" in reminder.text and "续做前先向玩家确认" not in reminder.text
