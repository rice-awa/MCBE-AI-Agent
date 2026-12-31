"""中断轨迹只回放完整调用，已完成的并行分支保留实际回执。"""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic_ai import Agent, FunctionToolResultEvent, capture_run_messages
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelRequestAttempt,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
    repair_messages,
)
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from services.agent.agent_core import interrupted_history
from services.agent.context import trim_history
from services.agent.history import ConversationStore


async def test_parallel_capture_keeps_second_result_and_closes_first_call() -> None:
    async def stream(
        messages: list[ModelMessage],
        info: AgentInfo,
    ) -> AsyncIterator[dict[int, DeltaToolCall]]:
        yield {
            0: DeltaToolCall(name="probe", json_args='{"slow":true}', tool_call_id="pending"),
            1: DeltaToolCall(name="probe", json_args='{"slow":false}', tool_call_id="done"),
        }

    async def probe(slow: bool) -> str:
        if slow:
            await asyncio.Event().wait()
        return "已完成"

    agent = Agent(FunctionModel(stream_function=stream), tools=[probe])
    with capture_run_messages() as captured:
        async with asyncio.timeout(5), agent.run_stream_events("检查") as events:
            async for event in events:
                if isinstance(event, FunctionToolResultEvent):
                    break

    run_id = captured[0].run_id
    assert run_id
    trace = interrupted_history(captured, run_id, "检查", "CANCELLED")
    assert repair_messages(trace) == trace
    old = ModelRequest(parts=[UserPromptPart("上一轮")])
    assert trim_history([old, *trace], context_window=1, output_reserve=0) == trace
    request, response, results = trace
    assert request.parts == captured[0].parts
    assert isinstance(response, ModelResponse)
    assert [call.tool_call_id for call in response.tool_calls] == ["pending", "done"]
    returns = [part for part in results.parts if isinstance(part, ToolReturnPart)]
    assert len(returns) == 2
    by_id = {part.tool_call_id: part for part in returns}
    assert by_id["done"].content == "已完成"
    assert by_id["done"].outcome == "success"
    assert by_id["pending"].outcome == "interrupted"
    assert results.parts == returns


def test_invalid_calls_and_failed_attempts_do_not_reach_saved_history() -> None:
    invalid = ['{"x":', "[]", '{"x":NaN}', "null", " ", "{bad}"]
    response = ModelResponse(
        run_id="run",
        parts=[
            TextPart("先检查"),
            *(ToolCallPart("probe", args, f"bad-{i}") for i, args in enumerate(invalid)),
            ToolCallPart("probe", "", "ok"),
        ],
        failed_attempts=[
            ModelRequestAttempt(
                model_name="test",
                outcome="error",
                error="secret",
                timestamp=datetime.now(UTC),
                duration=timedelta(seconds=1),
            )
        ],
    )
    captured: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart("secret")], run_id="other"),
        ModelRequest(parts=[UserPromptPart("开始")], run_id="run"),
        response,
        ModelRequest(
            run_id="run",
            parts=[
                ToolReturnPart("probe", "secret", "bad-0"),
                ToolReturnPart("probe", "正常", "ok"),
                UserPromptPart("补充"),
            ],
        ),
        ModelResponse(
            run_id="run",
            state="interrupted",
            parts=[
                TextPart("secret"),
                ToolCallPart("probe", {}, "partial"),
            ],
        ),
    ]
    trace = interrupted_history(captured, "run", "开始", "LLM_ERROR")
    saved = ModelMessagesTypeAdapter.dump_json(trace)
    assert b"secret" not in saved
    assert response.failed_attempts and len(response.tool_calls) == len(invalid) + 1
    _, middle, results = ModelMessagesTypeAdapter.validate_json(saved)
    assert response.tool_calls[-1].args == ""
    text, call = middle.parts
    assert text == response.parts[0]
    assert isinstance(call, ToolCallPart) and call.tool_call_id == "ok"
    assert call.args and call.args_as_dict(raise_if_invalid=True) == {}
    assert results.parts == captured[3].parts[1:]


def test_keep_intermediate_text_and_delivered_prompt_but_not_uncommitted_answer() -> None:
    captured: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart("开始")], run_id="run"),
        ModelResponse(parts=[TextPart("检查完毕")], run_id="run"),
        ModelRequest(parts=[UserPromptPart("再检查一次")], run_id="run"),
        ModelResponse(parts=[TextPart("尚未提交")], run_id="run"),
    ]
    first, middle, last = interrupted_history(captured, "run", "开始", "CANCELLED")
    assert first.parts == captured[0].parts
    assert middle.parts == captured[1].parts
    assert last.parts == captured[2].parts


def test_legacy_marker_preserves_player_text_receipts_and_summary_offsets(tmp_path: Path) -> None:
    store = ConversationStore(tmp_path)
    marker = (
        "<turn_aborted>本轮中断（REQUEST_TIMEOUT）。未收到回执的操作结果未知，可能已部分生效。"
        "以新消息为准，新问题不要续做旧任务；续做前先核对现场，不要盲目重放。</turn_aborted>"
    )
    player = ModelRequest(parts=[UserPromptPart(marker)])
    prompt = ModelRequest(parts=[UserPromptPart("检查")])
    call = ModelResponse(parts=[ToolCallPart("probe", {}, "done")])
    receipt = ToolReturnPart("probe", "已完成", "done")
    edit = UserPromptPart("<turn_aborted>补充</turn_aborted>")
    mixed = ModelRequest(parts=[receipt, edit, UserPromptPart(marker)])
    turns: list[tuple[str, str, list[ModelMessage]]] = [
        ("player", marker, [player]),
        ("tool", "检查", [prompt, call, mixed]),
        ("timeout", "检查", [prompt, ModelRequest(parts=[UserPromptPart(marker)])]),
    ]
    for run, text, messages in turns:
        store.append_turn("Alice", "chat", run_id=run, user=text, assistant="", usage=None,
                          messages=messages, status="timeout", code="REQUEST_TIMEOUT")
    path = next(tmp_path.rglob("*.jsonl"))
    before = path.read_bytes()
    history = store.load("Alice", "chat")
    assert path.read_bytes() == before
    assert history[0] == player and history[1:3] == [prompt, call]
    assert history[3].parts == [receipt, edit]
    assert history[4:] == [prompt]

    prefix = ModelRequest(parts=[UserPromptPart("摘要")])
    assert store.append_summary(
        "Alice", "chat", run_id="summary", messages=[prefix], kept_messages=1,
        covered_turns=2, provider=None, model=None, usage=None, expected_history=history,
    ) is None
    assert json.loads(path.read_text().splitlines()[-1])["covered_messages"] == 4
    assert store.load("Alice", "chat") == [prefix, prompt]
    # 旧摘要按原始消息数覆盖独立标记，之后追加的玩家输入仍在边界之外。
    store.append_summary("Alice", "chat", run_id="again", messages=[prefix], kept_messages=0,
                         covered_turns=3, provider=None, model=None, usage=None)
    assert json.loads(path.read_text().splitlines()[-1])["covered_messages"] == 6
    store.append_turn("Alice", "chat", run_id="new", user=marker, assistant="", usage=None,
                      messages=[player])
    assert store.load("Alice", "chat") == [prefix, player]

    # 新轮次的补充即使逐字粘贴旧宿主标记，也不应被旧格式兼容逻辑删除。
    captured = [ModelRequest(parts=[UserPromptPart("检查"), UserPromptPart(marker)], run_id="edit")]
    trace = interrupted_history(captured, "edit", "检查", "REQUEST_TIMEOUT")
    store.append_turn("Alice", "chat", run_id="edit", user="检查", assistant="", usage=None,
                      messages=trace, status="timeout", code="REQUEST_TIMEOUT")
    assert store.load("Alice", "chat")[-1].parts == captured[0].parts
