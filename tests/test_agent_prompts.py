"""提示词文件加载与思考输出的离线测试。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic_ai.models.function import DeltaThinkingPart, FunctionModel

from config.settings import Settings
from services.agent.application import AgentApplication
from services.agent.contracts import PlayerSnapshotOutcome, SnapshotStatus
from services.agent.events import RunCompleted, RunFailed, ThinkingDelta
from services.agent.prompts import PromptConfigurationError, load_system_prompt
from services.agent.providers import ModelRegistry

ROOT = Path(__file__).resolve().parents[1]


class _Snapshots:
    async def fetch_player_snapshot(
        self, connection_id: Any, player_name: str
    ) -> PlayerSnapshotOutcome:
        return PlayerSnapshotOutcome(
            status=SnapshotStatus.UNAVAILABLE,
            target=player_name,
            message="unavailable",
        )


class _Collector:
    def __init__(self) -> None:
        self.events: list[Any] = []
        self.done = asyncio.Event()

    async def __call__(self, event: Any) -> None:
        self.events.append(event)
        if isinstance(event, (RunCompleted, RunFailed)):
            self.done.set()


def _settings(
    tmp_path: Path,
    *,
    prompt_dir: Path | None = None,
    show_thinking: bool = False,
) -> Settings:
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
            "agent": {
                "prompt_dir": str(prompt_dir or (ROOT / "prompts" / "system")),
                "show_thinking": show_thinking,
            },
        }
    )


# ---------------------------------------------------------------------------
# 加载器
# ---------------------------------------------------------------------------


def test_load_system_prompt_orders_and_joins_markdown(tmp_path: Path) -> None:
    (tmp_path / "20-style.md").write_text("  第二段  ", encoding="utf-8")
    (tmp_path / "10-tools.md").write_text("第一段", encoding="utf-8")
    (tmp_path / "00-empty.md").write_text(" \n\t", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("忽略我", encoding="utf-8")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "30-hidden.md").write_text("不读取", encoding="utf-8")

    assert load_system_prompt(tmp_path) == "第一段\n\n第二段"


def test_load_system_prompt_rejects_missing_directory(tmp_path: Path) -> None:
    with pytest.raises(PromptConfigurationError, match="not found"):
        load_system_prompt(tmp_path / "missing")


def test_load_system_prompt_rejects_non_directory(tmp_path: Path) -> None:
    path = tmp_path / "prompts"
    path.write_text("not a directory", encoding="utf-8")

    with pytest.raises(PromptConfigurationError, match="not found"):
        load_system_prompt(path)


def test_load_system_prompt_rejects_empty_directory(tmp_path: Path) -> None:
    with pytest.raises(PromptConfigurationError, match=r"no \*\.md files"):
        load_system_prompt(tmp_path)


def test_load_system_prompt_rejects_all_blank_files(tmp_path: Path) -> None:
    (tmp_path / "00-a.md").write_text(" \n", encoding="utf-8")
    (tmp_path / "10-b.md").write_text("\t", encoding="utf-8")

    with pytest.raises(PromptConfigurationError, match="empty"):
        load_system_prompt(tmp_path)


# ---------------------------------------------------------------------------
# 运行期装配
# ---------------------------------------------------------------------------


async def _run_app(
    tmp_path: Path,
    *,
    prompt_dir: Path | None = None,
    show_thinking: bool = False,
    stream: Any,
) -> tuple[_Collector, list[str]]:
    seen_instructions: list[str] = []

    async def recording_stream(messages: Any, info: Any) -> Any:
        seen_instructions.append(info.instructions or "")
        async for item in stream(messages, info):
            yield item

    settings = _settings(
        tmp_path, prompt_dir=prompt_dir, show_thinking=show_thinking
    )
    app = AgentApplication(
        settings,
        _Snapshots(),
        model_factory=lambda config: FunctionModel(
            stream_function=recording_stream, model_name=config.model
        ),
    )
    collector = _Collector()
    result = app.submit(
        connection_id=uuid4(),
        player_name="Alice",
        conversation_id=None,
        text="你好",
        sink=collector,
    )
    assert result.accepted is True
    await asyncio.wait_for(collector.done.wait(), timeout=5)
    await app.shutdown()
    return collector, seen_instructions


@pytest.mark.asyncio
async def test_application_runs_with_markdown_instructions(tmp_path: Path) -> None:
    prompt_dir = tmp_path / "prompts"
    prompt_dir.mkdir()
    (prompt_dir / "10-style.md").write_text("风格", encoding="utf-8")
    (prompt_dir / "00-identity.md").write_text("身份", encoding="utf-8")

    async def stream(messages: Any, info: Any) -> Any:
        yield "收到。"

    collector, seen = await _run_app(
        tmp_path, prompt_dir=prompt_dir, stream=stream
    )

    assert seen == ["身份\n\n风格"]
    completed = collector.events[-1]
    assert isinstance(completed, RunCompleted)
    assert completed.text == "收到。"


@pytest.mark.asyncio
async def test_thinking_is_emitted_only_when_enabled(tmp_path: Path) -> None:
    async def stream(messages: Any, info: Any) -> Any:
        yield {0: DeltaThinkingPart(content="先想")}
        yield {0: DeltaThinkingPart(content="一想。")}
        yield "答案。"

    enabled, _ = await _run_app(tmp_path, show_thinking=True, stream=stream)
    thinking = [event for event in enabled.events if isinstance(event, ThinkingDelta)]
    assert "".join(event.text for event in thinking) == "先想一想。"
    assert isinstance(enabled.events[-1], RunCompleted)
    assert enabled.events[-1].text == "答案。"

    disabled, _ = await _run_app(tmp_path, show_thinking=False, stream=stream)
    assert not any(
        isinstance(event, ThinkingDelta) for event in disabled.events
    )
    assert isinstance(disabled.events[-1], RunCompleted)
    assert disabled.events[-1].text == "答案。"


# ---------------------------------------------------------------------------
# 统一思考设置
# ---------------------------------------------------------------------------


def test_model_settings_map_thinking_levels() -> None:
    settings = Settings.model_validate(
        {"agent": {"thinking": "high", "show_thinking": True}}
    )
    registry = ModelRegistry(settings)

    mapped = registry.model_settings()

    assert mapped["thinking"] == "high"
    assert mapped["thinking_summary"] is True


def test_thinking_settings_defaults() -> None:
    settings = Settings()
    registry = ModelRegistry(settings)

    assert settings.agent.thinking is True
    assert settings.agent.show_thinking is False
    mapped = registry.model_settings()
    assert mapped["thinking"] is True
    assert mapped["thinking_summary"] is False
