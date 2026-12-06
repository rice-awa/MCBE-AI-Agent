"""Pydantic AI Agent 内核。

只使用 Pydantic AI 的 Core API：静态短指令、工具集合、``run_stream_events``。
成功只由最终的 ``AgentRunResultEvent`` 决定；早到的文本或流结束都不算成功。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field

from pydantic_ai import (
    Agent,
    AgentRunResult,
    AgentRunResultEvent,
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelSettings,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    ThinkingPart,
    ThinkingPartDelta,
    UsageLimits,
)
from pydantic_ai.exceptions import AgentRunError, ModelHTTPError, UsageLimitExceeded
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model

from config.settings import Settings
from services.agent.events import EventSink, TextDelta, ThinkingDelta, ToolStatus
from services.agent.tools import AgentDeps, get_player_snapshot
from services.agent.tools_command import run_command
from services.agent.tools_wiki import wiki_get_page, wiki_search
from services.agent.tools_world import (
    find_entities,
    get_inventory_snapshot,
    get_look_block,
)


@dataclass(slots=True)
class RunOutcome:
    """一次 Agent 运行的唯一终态。"""

    success: bool
    text: str = ""
    usage: dict[str, int] = field(default_factory=lambda: {"i": 0, "o": 0})
    messages: list[ModelMessage] = field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None
    partial_text: str = ""

    @classmethod
    def failed(
        cls, code: str, message: str, partial_text: str = ""
    ) -> RunOutcome:
        return cls(
            success=False,
            error_code=code,
            error_message=message,
            partial_text=partial_text,
        )


AGENT_NAME = "mcbe-ai-agent"


def build_agent(settings: Settings, *, instructions: str) -> Agent[AgentDeps, str]:
    """构造无状态 Agent；Model 与运行期设置都在每次运行传入。"""

    return Agent(
        name=AGENT_NAME,
        deps_type=AgentDeps,
        output_type=str,
        instructions=instructions,
        tools=[
            get_player_snapshot,
            get_look_block,
            get_inventory_snapshot,
            find_entities,
            run_command,
            wiki_search,
            wiki_get_page,
        ],
        retries=settings.agent.agent_retries,
    )


def sanitize_error(exc: BaseException) -> str:
    """把异常压成不含 key、鉴权头或响应正文的短消息。"""

    if isinstance(exc, ModelHTTPError):
        return f"模型请求失败：HTTP {exc.status_code}"
    if isinstance(exc, UsageLimitExceeded):
        return "本轮请求次数或工具调用次数超过限制"
    if isinstance(exc, TimeoutError):
        return "本次运行超时"
    if isinstance(exc, AgentRunError):
        return "模型调用失败"
    return f"内部错误：{type(exc).__name__}"


_TOOL_DETAIL_MAX_CHARS = 60


def _tool_args_detail(part: object) -> str | None:
    """把一个工具调用的参数压成单行紧凑 JSON，过长时截断。"""
    args = getattr(part, "args", None)
    if isinstance(args, dict):
        text = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
    elif isinstance(args, str):
        text = args.strip()
        if not text:
            return None
        with contextlib.suppress(json.JSONDecodeError):
            text = json.dumps(
                json.loads(text), ensure_ascii=False, separators=(",", ":")
            )
    else:
        return None
    if not text or text == "{}":
        return None
    if len(text) > _TOOL_DETAIL_MAX_CHARS:
        text = text[:_TOOL_DETAIL_MAX_CHARS].rstrip() + "…"
    return text


def _coerce_text(output: object) -> str:
    if output is None:
        return ""
    return output if isinstance(output, str) else str(output)


async def _emit(sink: EventSink | None, event: object) -> None:
    if sink is None:
        return
    try:
        await sink(event)  # type: ignore[arg-type]
    except Exception:  # noqa: BLE001 - 呈现失败不改变运行终态
        return


async def run_agent(
    agent: Agent[AgentDeps, str],
    *,
    model: Model,
    model_settings: ModelSettings | None,
    prompt: str,
    history: Sequence[ModelMessage],
    deps: AgentDeps,
    settings: Settings,
    sink: EventSink | None,
    player_name: str = "",
    conversation_id: str = "",
    response_id: str = "",
    provider_name: str = "",
) -> RunOutcome:
    """流式运行一次 Agent，返回唯一终态。

    每轮使用独立的 ``UsageLimits``，不把跨轮累计用量当作单轮预算。
    """

    metadata: dict[str, str] = {}
    if player_name:
        metadata["player_name"] = player_name
    if provider_name:
        metadata["provider_instance"] = provider_name

    final: AgentRunResult[str] | None = None
    streamed: list[str] = []

    def _capture(text: str) -> None:
        if text:
            streamed.append(text)

    try:
        async with agent.run_stream_events(
            prompt,
            message_history=list(history),
            deps=deps,
            model=model,
            model_settings=model_settings,
            # 让 Logfire 的 trace 与宿主 response_id / 会话一一对应，便于审计。
            run_id=response_id or None,
            conversation_id=conversation_id or None,
            metadata=metadata or None,
            usage_limits=UsageLimits(
                request_limit=settings.agent.request_limit,
                tool_calls_limit=settings.agent.tool_calls_limit,
            ),
            timeout=settings.agent.run_timeout,
        ) as events:
            async for event in events:
                if isinstance(event, PartStartEvent):
                    part = getattr(event, "part", None)
                    if (
                        isinstance(part, ThinkingPart)
                        and part.content
                        and settings.agent.show_thinking
                    ):
                        await _emit(
                            sink,
                            ThinkingDelta(
                                player_name=player_name,
                                conversation_id=conversation_id,
                                response_id=response_id,
                                text=part.content,
                            ),
                        )
                    elif isinstance(part, TextPart) and part.content:
                        _capture(part.content)
                        await _emit(
                            sink,
                            TextDelta(
                                player_name=player_name,
                                conversation_id=conversation_id,
                                response_id=response_id,
                                text=part.content,
                            ),
                        )
                elif isinstance(event, PartDeltaEvent):
                    delta = getattr(event, "delta", None)
                    if (
                        isinstance(delta, ThinkingPartDelta)
                        and delta.content_delta
                        and settings.agent.show_thinking
                    ):
                        await _emit(
                            sink,
                            ThinkingDelta(
                                player_name=player_name,
                                conversation_id=conversation_id,
                                response_id=response_id,
                                text=delta.content_delta,
                            ),
                        )
                    elif isinstance(delta, TextPartDelta) and delta.content_delta:
                        _capture(delta.content_delta)
                        await _emit(
                            sink,
                            TextDelta(
                                player_name=player_name,
                                conversation_id=conversation_id,
                                response_id=response_id,
                                text=delta.content_delta,
                            ),
                        )
                elif isinstance(event, FunctionToolCallEvent):
                    part = getattr(event, "part", None)
                    await _emit(
                        sink,
                        ToolStatus(
                            player_name=player_name,
                            conversation_id=conversation_id,
                            response_id=response_id,
                            tool_name=getattr(part, "tool_name", ""),
                            state="started",
                            detail=_tool_args_detail(part),
                        ),
                    )
                elif isinstance(event, FunctionToolResultEvent):
                    part = getattr(event, "part", None)
                    outcome = getattr(part, "outcome", "success")
                    await _emit(
                        sink,
                        ToolStatus(
                            player_name=player_name,
                            conversation_id=conversation_id,
                            response_id=response_id,
                            tool_name=getattr(part, "tool_name", ""),
                            state="completed" if outcome == "success" else "failed",
                        ),
                    )
                elif isinstance(event, AgentRunResultEvent):
                    final = event.result
    except asyncio.CancelledError:
        # 取消语义交给任务所有者；调用方据此决定是否发 RunFailed。
        raise
    except TimeoutError:
        return RunOutcome.failed("TIMEOUT", "本次运行超时", "".join(streamed))
    except UsageLimitExceeded:
        return RunOutcome.failed(
            "USAGE_LIMIT",
            "本轮请求次数或工具调用次数超过限制",
            "".join(streamed),
        )
    except Exception as exc:  # noqa: BLE001 - 统一转为脱敏终态
        return RunOutcome.failed(
            "LLM_ERROR", sanitize_error(exc), "".join(streamed)
        )

    if final is None:
        return RunOutcome.failed(
            "NO_RESULT", "模型流结束但没有最终结果", "".join(streamed)
        )

    return RunOutcome(
        success=True,
        text=_coerce_text(final.output),
        usage={
            "i": int(final.usage.input_tokens or 0),
            "o": int(final.usage.output_tokens or 0),
        },
        messages=list(final.new_messages()),
        partial_text="".join(streamed),
    )


__all__ = [
    "AgentDeps",
    "RunOutcome",
    "build_agent",
    "run_agent",
    "sanitize_error",
]
