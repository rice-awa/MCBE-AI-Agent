from pathlib import Path

from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
)

from services.agent.agent_core import _history_messages
from services.agent.progress import ProgressStore


def test_history_does_not_bypass_progress_scope() -> None:
    call = ToolCallPart("todo", {"steps": ["private"]}, tool_call_id="t")
    result = ToolReturnPart("todo", {"goal": "private"}, tool_call_id="t")
    read = ToolCallPart("read_file", {"path": "public"}, tool_call_id="r")
    reply = ToolReturnPart("read_file", "public", tool_call_id="r")
    saved = _history_messages([ModelResponse([call, read]), ModelRequest([result, reply])])
    assert "private" not in repr(saved)
    assert "private" in repr(result) and "private" in repr(call)
    assert saved[0].parts[1] == read and saved[1].parts[1] == reply
    first, second = saved[0].parts[0], saved[1].parts[0]
    assert isinstance(first, ToolCallPart) and isinstance(second, ToolReturnPart)
    assert first.tool_call_id == second.tool_call_id == "t"


async def test_unauthorized_bind_does_not_take_ownership(tmp_path: Path) -> None:
    store = ProgressStore(tmp_path / "progress.sqlite")
    scope = {"world_id": "world", "player_name": "Alice", "conversation_id": "abc"}
    owner = await store.bind(**scope, is_admin=True, prompt="建场")
    assert owner.steer("改成五分")
    denied = await store.bind(**scope, is_admin=False, prompt="继续")
    assert not (await denied.read())["ok"]
    assert owner.steer("换成蓝色")
