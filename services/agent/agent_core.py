"""Pydantic AI Agent 内核。

只使用 Pydantic AI 的 Core API：静态短指令、工具集合、``run_stream_events``。
成功只由最终的 ``AgentRunResultEvent`` 决定；早到的文本或流结束都不算成功。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, cast

import httpx2
from pydantic_ai import (
    Agent,
    AgentRunResult,
    AgentRunResultEvent,
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelSettings,
    PartDeltaEvent,
    PartEndEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    ThinkingPart,
    ThinkingPartDelta,
    ToolDefinition,
    UsageLimits,
)
from pydantic_ai.capabilities import AbstractCapability, PrepareTools
from pydantic_ai.exceptions import (
    AgentRunError,
    ModelHTTPError,
    ModelRequestTimeout,
    ModelTimeoutError,
    UsageLimitExceeded,
)
from pydantic_ai.messages import (
    EnqueuedMessagesEvent,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextContent,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
    repair_messages,
)
from pydantic_ai.models import Model, ModelRequestContext
from pydantic_ai.tools import RunContext
from pydantic_ai.toolsets import AbstractToolset
from pydantic_ai.workspaces import WorkspaceBackend
from pydantic_ai_harness.system_reminders import SystemReminders

from config.logging import get_logger
from config.observability import local_audit_enabled
from config.settings import Settings
from services.agent.audit_context import AuditContext
from services.agent.budgets import ModelIdleTimeout, RunBudget
from services.agent.compaction import resolve_threshold
from services.agent.context import estimate_tokens, token_budget
from services.agent.dynamic_js.public import LIST_TOOLS, list_history
from services.agent.error_feedback import interrupted_prompt, request_hint
from services.agent.events import EventSink, TextDelta, ThinkingDelta, ToolStatus
from services.agent.gateway_retry import (
    ModelPermissionDenied,
    check_model_access,
    model_access,
    retry_audit,
)
from services.agent.reminders import (
    ScriptFaultPart,
    script_fault_part,
    strip_reminder_parts,
)
from services.agent.steering import SteeringCapability
from services.agent.tool_feedback import ToolTiming, result_failed
from services.agent.tool_timeout import ToolTimeout
from services.agent.tools import AgentDeps, ToolManager
from services.agent.tools.manager import tool_permitted
from services.agent.tools.skills import readable_skills
from services.agent.workspace import FILE_TOOL_NAMES

logger = get_logger(__name__)

#: 步骤级审计回调：``(event_type, payload)``，同步、不 await、不抛异常。
AuditStepSink = Callable[[str, Mapping[str, Any]], None]

#: 思考 / 正文增量合并窗口（秒）；避免每个 token 一条审计事件。
STEP_TEXT_FLUSH_SECONDS = 0.15

#: 单调时钟；测试里可以替换成假时钟验证合并窗口。
_monotonic = time.monotonic


_SCRUBBED_TODO_RESULT = "任务详情已省略。"


def _scrub_history_part(part: Any) -> Any:
    """隐藏计划与列表私有字段，同时保留 part 类型、工具名和调用 ID。"""

    if isinstance(part, ToolReturnPart) and part.tool_name in LIST_TOOLS:
        return replace(part, content=list_history(part.tool_name, part.content))
    if getattr(part, "tool_name", None) != "todo":
        return part
    if isinstance(part, ToolCallPart):
        empty: dict[str, Any] = {}
        return replace(part, args=empty)
    if isinstance(part, ToolReturnPart):
        return replace(part, content=_SCRUBBED_TODO_RESULT)
    if isinstance(part, RetryPromptPart):
        return replace(part, content=_SCRUBBED_TODO_RESULT)
    return part


def _history_messages(messages: Sequence[ModelMessage]) -> list[ModelMessage]:
    """对话可跨世界恢复；保留调用配对，任务详情仅在当前作用域内读取。"""
    history = strip_reminder_parts(messages)
    for index, message in enumerate(history):
        if not any(getattr(part, "tool_name", None) in ("todo", *LIST_TOOLS) for part in message.parts):
            continue
        if isinstance(message, (ModelResponse, ModelRequest)):
            # 两个 message 类型的 ``parts`` 是不同联合；先显式收集再一次性替换。
            scrubbed: list[Any] = [_scrub_history_part(part) for part in message.parts]
            history[index] = replace(cast(Any, message), parts=scrubbed)
    return history


# 只替换可确认未下发的旧门禁文案。回执未保存等同为 blocked，但可能已经执行。
_LEGACY_PROGRESS_DENIALS = {
    "未确认续做，本轮只读。",
    "请重读同一路径，核实最新文件后再合并。",
    "仍有世界写入结果未知或部分生效。先只读核实，不得更换通道重放。",
    "已有相同操作的意图或回执，先核实效果，不重复执行。",
    "请先只读核实当前世界和同键部署，仅补缺口。",
    "当前世界与对话没有可续做的任务，请先确认目标。",
}


def _valid_tool_args(call: ToolCallPart) -> bool:
    # repair_messages 会原样保留截断的参数并补回执，必须在配对前排除。
    if not isinstance(call.args, str):
        return call.args is None or isinstance(call.args, dict)

    def reject_constant(value: str) -> None:
        raise ValueError(value)  # json.loads 默认接受 NaN 和 Infinity。

    try:
        return isinstance(json.loads(call.args, parse_constant=reject_constant), dict)
    except (ValueError, RecursionError):
        return False


def interrupted_history(
    captured: Sequence[ModelMessage], run_id: str, prompt: str, code: str,
) -> list[ModelMessage]:
    """只取本次运行的完整消息，补齐未决调用，不让下一轮重放它们。"""
    trace: list[ModelMessage] = []
    for message in captured:
        if message.run_id != run_id:
            continue
        if isinstance(message, ModelResponse):
            if message.state != "complete":
                continue
            response_parts = []
            for response_part in message.parts:
                if isinstance(response_part, ToolCallPart):
                    # 框架按无参调用执行空字符串，保留其真实回执。
                    if response_part.args == "":
                        response_part = replace(response_part, args="{}")
                    elif not _valid_tool_args(response_part):
                        continue
                response_parts.append(response_part)
            if response_parts:
                trace.append(replace(message, parts=response_parts, failed_attempts=None))
        else:
            parts: list[UserPromptPart | ToolReturnPart | RetryPromptPart] = []
            for part in message.parts:
                if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                    parts.append(replace(part, content=interrupted_prompt(part.content)))
                elif isinstance(part, (ToolReturnPart, RetryPromptPart)):
                    parts.append(part)
            if parts:
                trace.append(replace(message, parts=parts, instructions=None, state="complete"))

    # 首次请求就失败时，框架可能还没有登记输入。
    if not trace or not isinstance(trace[0], ModelRequest):
        trace.insert(0, ModelRequest(parts=[UserPromptPart(prompt)], run_id=run_id))
    if isinstance(trace[-1], ModelResponse):
        # 工具配额在整批执行前检查，拒绝时 capture 以空的 interrupted 请求收尾。
        # 请求配额耗尽时末条是实际回执；普通取消即使无回执也要保留待核实调用。
        tail = captured[-1]
        rejected_batch = (
            code == "USAGE_LIMIT"
            and tail.run_id == run_id
            and isinstance(tail, ModelRequest)
            and tail.state == "interrupted"
            and not tail.parts
        )
        # 最终回答在提交前被取消，不作为成功答复保留。
        if rejected_batch or not trace[-1].tool_calls:
            trace.pop()
    history = _history_messages(repair_messages(trace))
    # 末尾补充即使逐字复述旧宿主标记，也仍是玩家原文。
    last = history[-1] if history else None
    if isinstance(last, ModelRequest) and last.parts and isinstance(last.parts[-1], UserPromptPart):
        history[-1] = replace(last, metadata={**(last.metadata or {}), "player_prompt_tail": True})
    return history


def _historical_result(part: ToolReturnPart, skills: Mapping[str, str]) -> ToolReturnPart:
    data = part.content
    if not isinstance(data, dict):
        return part
    if data.get("status") == "blocked" and str(data.get("message")) in _LEGACY_PROGRESS_DENIALS:
        return replace(part, content={**data, "message": "当时被进度规则拦截，未下发。"})
    if part.tool_name == "read_skill" and data.get("status") == "loaded":
        name = data.get("name")
        if isinstance(name, str) and data.get("instructions") != skills.get(name):
            return replace(part, content={**data, "instructions": "历史指南已省略。"})
    return part


def _request_view(
    message: ModelMessage, skills: Mapping[str, str], nodes: frozenset[str], *, show_plan: bool,
) -> ModelMessage:
    """压缩和每次模型请求都保留调用配对，权限变化只影响发送副本。"""
    parts = []
    for part in message.parts:
        name = getattr(part, "tool_name", "")
        if name == "todo" and not show_plan:
            part = _scrub_history_part(part)
        elif not tool_permitted(name, nodes) or (name in FILE_TOOL_NAMES and "mcai.workspace" not in nodes):
            if isinstance(part, ToolCallPart):
                part = replace(cast(Any, part), args={})
            elif isinstance(part, (ToolReturnPart, RetryPromptPart)):
                part = replace(cast(Any, part), content="当前无权查看此工具的内容。")
        elif isinstance(part, ToolReturnPart):
            part = _historical_result(part, skills)
        parts.append(part)
    if any(a is not b for a, b in zip(parts, message.parts, strict=True)):
        return replace(message, parts=cast(Any, parts))
    return message


def prepare_history(
    messages: Sequence[ModelMessage], *, skills: Mapping[str, str], nodes: frozenset[str] = frozenset(),
) -> list[ModelMessage]:
    """压缩前只保留当前可用的指南，系统指令由本轮 Agent 提供。"""
    history = _history_messages(messages)
    for index, message in enumerate(history):
        if isinstance(message, ModelRequest):
            message = replace(message, instructions=None)
        history[index] = _request_view(message, skills, nodes, show_plan=False)
    return history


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


class ScriptFeedbackCapability(AbstractCapability[AgentDeps]):
    """只替换本次请求的尾消息；不 enqueue，不触发 redirect，也不写入历史。"""

    def __init__(self, input_budget: int) -> None:
        self.input_budget = input_budget

    async def before_model_request(
        self, ctx: RunContext[AgentDeps], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        inbox = ctx.deps.script_inbox
        messages = request_context.messages
        if (inbox and messages and isinstance(tail := messages[-1], ModelRequest)
                and (content := inbox.select(available=self.input_budget - estimate_tokens(messages)))):
            # 预算由故障自己的预留额决定，不再从普通提醒的剩余量里扣。
            part = script_fault_part(content)
            request_context.messages = [*messages[:-1], replace(tail, parts=[*tail.parts, part])]
        return request_context

    async def after_model_request(
        self, ctx: RunContext[AgentDeps], *, request_context: ModelRequestContext,
        response: ModelResponse,
    ) -> ModelResponse:
        inbox = ctx.deps.script_inbox
        # 模型适配器会把 DataCapabilityPart 渲染成 TextContent。只确认实际
        # 请求里保留的诊断；取消、超时或其他能力裁掉正文都不会误消费。
        if inbox and inbox.selected:
            for message in request_context.messages:
                for part in message.parts:
                    if isinstance(part, ScriptFaultPart):
                        inbox.delivered(part.content)
                    elif isinstance(part, UserPromptPart) and not isinstance(part.content, str):
                        for item in part.content:
                            if isinstance(item, TextContent):
                                inbox.delivered(item.content)
        return response


async def _visible_tools(
    ctx: RunContext[AgentDeps], tools: list[ToolDefinition],
) -> list[ToolDefinition]:
    """按当轮身份和可读指南过滤，不改动玩家间共享的工具定义。"""
    deps = ctx.deps
    nodes = deps.capabilities()
    skills = readable_skills(deps)
    hidden = set() if skills else {"read_skill"}
    if "mcai.workspace" not in nodes:
        hidden.update(FILE_TOOL_NAMES)
    if "dynamic-js" in skills and not deps.dynamic_js_guide_read:
        hidden.update(("subscribe_js", "unsubscribe_js"))
        if deps.workspace_runtime is not None and "mcai.workspace" in nodes:
            hidden.add("put_js_deployment")
    visible = []
    for tool in tools:
        if tool.name in hidden or not tool_permitted(tool.name, nodes):
            continue
        if tool.name in {"disable_js_deployment", "delete_js_deployment"} and "mcai.script.deploy" not in nodes:
            tool = _restrict(tool, "target", {"enum": ["schedule"]}, "仅可停止本人的个人调度。")
        elif tool.name == "run_workspace":
            if "mcai.script" not in nodes:
                tool = _restrict(tool, "check_only", {"const": True, "default": True},
                                 "仅预检工作区入口，必须显式传 check_only=true。", required=True)
            elif "mcai.script.deploy" not in nodes or not deps.tool_enabled("put_js_deployment"):
                tool = _restrict(tool, "lifecycle", {"enum": ["temporary", "schedule", None]},
                                 "仅支持预检、临时运行和本人调度，不可持久部署。")
        visible.append(tool)
    return visible


def _restrict(tool: ToolDefinition, key: str, constraint: dict[str, Any], description: str,
              *, required: bool = False) -> ToolDefinition:
    schema = dict(tool.parameters_json_schema)
    props = dict(schema["properties"])
    props[key] = {**props[key], **constraint}
    schema["properties"] = props
    if required:
        schema["required"] = [*schema.get("required", []), key]
    return replace(tool, parameters_json_schema=schema, description=description)


class RequestAccess(AbstractCapability[AgentDeps]):
    """旧工具结果只在请求副本中收起，保留调用配对和真实历史。"""

    async def before_model_request(
        self, ctx: RunContext[AgentDeps], request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        check_model_access()
        skills = readable_skills(ctx.deps)
        nodes = ctx.deps.capabilities()
        progress = ctx.deps.progress
        show_plan = progress is not None and progress.can_access()
        request_context.messages = [
            _request_view(message, skills, nodes, show_plan=show_plan)
            for message in request_context.messages
        ]
        return request_context


def build_agent(
    settings: Settings,
    *,
    instructions: str,
    tools: ToolManager,
    toolsets: Sequence[AbstractToolset[Any]] | None = None,
    capabilities: Sequence[AbstractCapability[AgentDeps]] | None = None,
) -> Agent[AgentDeps, str]:
    """构造无状态 Agent；Model 与运行期设置都在每次运行传入。

    工具集合完全由 ``ToolManager`` 给出；``toolsets`` 接入 MCP（启动探测后只传可用
    server），``capabilities`` 接入 Skills、工作区 ``FileSystem`` 等延迟加载能力。
    动态提醒依赖每轮独立的预算对象，由 ``run_agent`` 挂载。
    """

    return Agent(
        name=AGENT_NAME,
        deps_type=AgentDeps,
        output_type=str,
        instructions=instructions,
        tools=tools.functions(),
        toolsets=list(toolsets) if toolsets else None,
        retries=settings.agent.agent_retries,
        capabilities=[
            SteeringCapability(),
            PrepareTools(_visible_tools),
            *(capabilities or ()),
        ],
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
#: 工具执行通道：``run_command`` 的 ``executor`` 是权威来源，其余按已注册工具名归类。
_HTTP_TOOL_NAMES = frozenset({"wiki_search", "wiki_get_page"})
_ADDON_TOOL_NAMES = frozenset(
    {
        "get_player_snapshot",
        "get_look_block",
        "get_inventory_snapshot",
        "find_entities",
    }
)


def _tool_channel(name: str, args: object) -> str | None:
    if isinstance(args, dict):
        executor = args.get("executor")
        if isinstance(executor, str) and executor in ("server", "addon"):
            return executor
    if name == "run_command":
        return "server"
    if name in _HTTP_TOOL_NAMES:
        return "http"
    if name in _ADDON_TOOL_NAMES:
        return "addon"
    return None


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


def _audit_emit(
    audit: AuditStepSink | None, event_type: str, payload: Mapping[str, Any]
) -> None:
    """把一条步骤级事件交给审计回调；同步、绝不抛异常。"""

    if audit is None:
        return
    try:
        audit(event_type, payload)
    except Exception:  # noqa: BLE001 - 审计不能让 Agent 轮次失败
        logger.debug("audit_step_event_failed", event_type=event_type, exc_info=True)


def _audit_args(part: object) -> Any:
    """工具参数：dict 原样给，JSON 字符串尽量解析成对象。"""

    args = getattr(part, "args", None)
    if isinstance(args, str):
        text = args.strip()
        if text:
            with contextlib.suppress(json.JSONDecodeError):
                return json.loads(text)
        return args or None
    return args


def _audit_result(part: object) -> Any:
    content = getattr(part, "content", None)
    if isinstance(content, str):
        text = content.strip()
        if text and text[0] in "[{":
            with contextlib.suppress(json.JSONDecodeError):
                return json.loads(text)
    return content


class _StepTextBuffer:
    """按 ~150ms 合并思考 / 正文增量，避免每个 token 一条审计事件。"""

    def __init__(self, audit: AuditStepSink | None) -> None:
        self._audit = audit
        self._pending: dict[tuple[str, int], list[str]] = {}
        self._last_flush = _monotonic()

    def add(self, kind: str, index: int, delta: str) -> None:
        if self._audit is None or not delta:
            return
        self._pending.setdefault((kind, index), []).append(delta)
        now = _monotonic()
        if now - self._last_flush >= STEP_TEXT_FLUSH_SECONDS:
            self.flush()

    def flush(self) -> None:
        if not self._pending:
            return
        self._last_flush = _monotonic()
        pending, self._pending = self._pending, {}
        for (kind, index), chunks in pending.items():
            _audit_emit(
                self._audit,
                "step.text",
                {"kind": kind, "index": index, "delta": "".join(chunks)},
            )


async def run_agent(
    agent: Agent[AgentDeps, str],
    *,
    model: Model,
    model_settings: ModelSettings | None,
    prompt: str | None,
    history: Sequence[ModelMessage],
    deps: AgentDeps,
    settings: Settings,
    sink: EventSink | None,
    player_name: str = "",
    conversation_id: str = "",
    response_id: str = "",
    provider_name: str = "",
    instructions: str = "",
    extra_instructions: Callable[[], str] | None = None,
    model_allowed: Callable[[], bool] | None = None,
    audit: AuditStepSink | None = None,
    workspace: WorkspaceBackend | None = None,
    request_limit: int | None = None,
) -> RunOutcome:
    """流式运行一次 Agent，返回唯一终态。

    ``instructions`` 是基础预算文本；每次请求按当前授权同步追加说明和目录。
    每轮使用独立的 ``UsageLimits``，不把跨轮累计用量当作单轮预算。

    ``audit`` 是可选的步骤级审计回调（同步、不 await、不抛异常）；审计关闭时为
    ``None``，事件循环里直接跳过，不影响产品路径。``workspace`` 由宿主在工作区
    启用时传入同一个世界级根目录的 backend。

    ``prompt=None`` 用于宿主主动发起的诊断请求：消息只来自 ``history``（例如一条
    request-scoped 的故障 part），不伪造玩家消息。此时 ``history`` 必须非空。
    """

    metadata: dict[str, str] = {}
    if player_name:
        metadata["player_name"] = player_name
    if provider_name:
        metadata["provider_instance"] = provider_name

    final: AgentRunResult[str] | None = None
    streamed: list[str] = []
    text_buffer = _StepTextBuffer(audit)
    answer_index = 0
    has_answer = False
    think_index = 0
    current_think_index: int | None = None
    think_started_at: dict[int, float] = {}

    def _close_think(*, interrupted: bool) -> None:
        """结束当前思考块的 block 级时钟。

        pydantic-ai 的 part 事件不带时间戳，真正的「思考耗时」只能在宿主侧按
        ``PartStartEvent`` → ``PartEndEvent`` 到达时刻记录。异常 / 取消时没有
        ``PartEndEvent``，由 ``finally`` 以 ``interrupted`` 收尾，避免历史里留下
        永远运行中的思考行。
        """

        nonlocal current_think_index
        index = current_think_index
        if index is None:
            return
        current_think_index = None
        started = think_started_at.pop(index, None)
        if started is None:
            return
        finished = time.time()
        text_buffer.flush()
        payload: dict[str, Any] = {
            "index": index,
            "t0": started,
            "t1": finished,
            "duration_ms": max(0.0, (finished - started) * 1_000),
        }
        if interrupted:
            payload["interrupted"] = True
        _audit_emit(audit, "step.think_finished", payload)

    def _capture(text: str) -> None:
        if text:
            streamed.append(text)

    def _audit_error(code: str, message: str) -> None:
        _audit_emit(
            audit, "step.error", {"code": code, "message": message, "t0": time.time()}
        )

    provider = settings.provider(provider_name or None)
    budget = RunBudget(settings.agent, provider.context_window, instructions,
                       reserve_tokens=deps.script_inbox.budget if deps.script_inbox else 0)
    feedback = ScriptFeedbackCapability(token_budget(
        context_window=provider.context_window,
        output_reserve=settings.agent.output_reserve_for(provider.context_window),
        instructions=instructions,
    ))

    def request_instructions(ctx: RunContext[AgentDeps]) -> str:
        extra = extra_instructions() if extra_instructions else ""
        full = f"{instructions}\n\n{extra}" if extra else instructions
        inbox = deps.script_inbox
        reserve = inbox.budget if inbox and inbox.still_owned() else 0
        if settings.agent.compaction.enabled:
            budget.threshold = resolve_threshold(
                config=settings.agent.compaction, context_window=provider.context_window,
                output_reserve=settings.agent.output_reserve_for(provider.context_window),
                instructions=full, reserve_tokens=reserve,
            )
        feedback.input_budget = token_budget(
            context_window=provider.context_window,
            output_reserve=settings.agent.output_reserve_for(provider.context_window),
            instructions=full,
        )
        return extra

    def allowed() -> bool:
        if provider_name and provider_name != settings.default_provider and not deps.allows("mcai.model"):
            return False
        return model_allowed is None or model_allowed()

    timeout = settings.request_timeout_for(provider_name or None)
    request_settings: ModelSettings = {
        **(model_settings or {}),
        "timeout": timeout,
        "first_event_timeout": timeout,
    }
    # request_timeout 会覆盖整条流（含消费耗时），只用于非流式请求。
    request_settings.pop("request_timeout", None)
    try:
        async with model_access(allowed), retry_audit(audit), agent.run_stream_events(
            prompt,
            message_history=list(history),
            instructions=request_instructions if extra_instructions else None,
            deps=deps,
            model=model,
            model_settings=request_settings,
            capabilities=[
                RequestAccess(),
                budget,
                ToolTimeout(settings.agent.tool_timeout),
                SystemReminders(dynamic_reminders=[budget.reminder]),
                feedback,
                *([AuditContext(budget)] if local_audit_enabled() else []),
            ],
            # 让 Logfire 的 trace 与宿主 response_id / 会话一一对应，便于审计。
            run_id=response_id or None,
            conversation_id=conversation_id or None,
            metadata=metadata or None,
            usage_limits=UsageLimits(
                request_limit=request_limit if request_limit is not None else settings.agent.request_limit,
                tool_calls_limit=settings.agent.tool_calls_limit,
            ),
            workspace=workspace,
        ) as events:
            async for event in events:
                if isinstance(event, PartStartEvent):
                    # 每次模型响应从 part 0 开始；无正文的工具调用不占 answer 序号。
                    if event.index == 0 and has_answer:
                        answer_index += 1
                        has_answer = False
                    part = getattr(event, "part", None)
                    if isinstance(part, ThinkingPart):
                        # 每个 thinking part 占一个序号（与轨迹 think 行的 index 一致），
                        # 即使起始内容为空也要推进，否则后续增量会挂到上一个 part。
                        index = think_index
                        think_index += 1
                        current_think_index = index
                        started = time.time()
                        think_started_at[index] = started
                        _audit_emit(
                            audit, "step.think_started", {"index": index, "t0": started}
                        )
                        if part.content:
                            # 审计不跟随 show_thinking：思考增量始终入库，界面自己
                            # 决定是否展示（思考默认不输出到游戏内）。
                            text_buffer.add("thinking", index, part.content)
                            if settings.agent.show_thinking:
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
                        has_answer = True
                        text_buffer.add("text", answer_index, part.content)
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
                    if isinstance(delta, ThinkingPartDelta) and delta.content_delta:
                        text_buffer.add("thinking", max(0, think_index - 1), delta.content_delta)
                        if settings.agent.show_thinking:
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
                        has_answer = True
                        text_buffer.add("text", answer_index, delta.content_delta)
                        await _emit(
                            sink,
                            TextDelta(
                                player_name=player_name,
                                conversation_id=conversation_id,
                                response_id=response_id,
                                text=delta.content_delta,
                            ),
                        )
                elif isinstance(event, PartEndEvent):
                    if isinstance(getattr(event, "part", None), ThinkingPart):
                        _close_think(interrupted=False)
                elif isinstance(event, FunctionToolCallEvent):
                    part = getattr(event, "part", None)
                    tool_name = getattr(part, "tool_name", "")
                    call_id = getattr(part, "tool_call_id", "") or ""
                    args = _audit_args(part)
                    text_buffer.flush()
                    timing = ToolTiming()
                    started = timing.wall_start
                    if call_id:
                        deps.tool_timings[call_id] = timing
                    _audit_emit(
                        audit,
                        "step.tool_started",
                        {
                            "tool": tool_name,
                            "call_id": call_id or None,
                            "channel": _tool_channel(tool_name, args),
                            "args": args,
                            "t0": started,
                        },
                    )
                    await _emit(
                        sink,
                        ToolStatus(
                            player_name=player_name,
                            conversation_id=conversation_id,
                            response_id=response_id,
                            tool_name=tool_name,
                            state="started",
                            detail=_tool_args_detail(part),
                        ),
                    )
                    timing.mark("announce")
                elif isinstance(event, FunctionToolResultEvent):
                    part = getattr(event, "part", None)
                    raw_outcome = getattr(part, "outcome", None)
                    result = _audit_result(part)
                    success = raw_outcome == "success" and not result_failed(result)
                    tool_name = getattr(part, "tool_name", "")
                    call_id = getattr(part, "tool_call_id", "") or ""
                    finished = time.time()
                    measured = deps.tool_timings.pop(call_id, None)
                    started = measured.wall_start if measured else finished
                    if measured:
                        measured.mark("finish")
                    stages = measured.stages if measured else {}
                    duration = sum(stages.values())
                    status = result.get("status") if isinstance(result, dict) else None
                    if tool_name == "run_command" and (duration >= 1000 or status == "unknown"):
                        logger.warning(
                            "agent_tool_timing", response_id=response_id, call_id=call_id,
                            tool=tool_name, connection_id=str(deps.connection_id),
                            duration_ms=round(duration, 2),
                            timings_ms={k: round(v, 2) for k, v in stages.items()},
                        )
                    text_buffer.flush()
                    _audit_emit(
                        audit,
                        "step.tool_finished",
                        {
                            "tool": tool_name,
                            "call_id": call_id or None,
                            "outcome": "success" if success else "failed",
                            "call_outcome": raw_outcome or "failed",
                            "business_status": status if isinstance(status, str) else None,
                            "duration_ms": duration,
                            "timings_ms": stages,
                            "t0": started,
                            "t1": finished,
                            "result": result,
                        },
                    )
                    await _emit(
                        sink,
                        ToolStatus(
                            player_name=player_name,
                            conversation_id=conversation_id,
                            response_id=response_id,
                            tool_name=tool_name,
                            state="completed" if success else "failed",
                            detail="无回执" if status == "unknown" else None,
                        ),
                    )
                elif isinstance(event, EnqueuedMessagesEvent):
                    parts = event.parts or tuple(
                        part
                        for message in event.messages
                        for part in getattr(message, "parts", ())
                    )
                    prompts = [
                        part.content
                        for part in parts
                        if isinstance(part, UserPromptPart) and isinstance(part.content, str)
                    ]
                    # SystemReminders 也使用 enqueue；系统提醒不是玩家补充指令。
                    if not prompts:
                        continue
                    if deps.steering is not None:
                        deps.steering.delivered.extend(request_hint(item) for item in prompts)
                    _audit_emit(
                        audit,
                        "step.steered",
                        {
                            "enqueue_id": event.enqueue_id,
                            "text_chars": sum(map(len, prompts)),
                            "text": "\n".join(prompts),
                            "t0": time.time(),
                        },
                    )
                elif isinstance(event, AgentRunResultEvent):
                    final = event.result
    except asyncio.CancelledError:
        # 取消语义交给任务所有者；调用方据此决定是否发 RunFailed。
        text_buffer.flush()
        _audit_error("CANCELLED", "已停止。")
        raise
    except (ModelRequestTimeout, ModelTimeoutError, httpx2.TimeoutException):
        text_buffer.flush()
        message = "模型请求超时。"
        _audit_error("REQUEST_TIMEOUT", message)
        return RunOutcome.failed("REQUEST_TIMEOUT", message, "".join(streamed))
    except ModelIdleTimeout:
        text_buffer.flush()
        message = "模型请求超时。"
        _audit_error("IDLE_TIMEOUT", message)
        return RunOutcome.failed("IDLE_TIMEOUT", message, "".join(streamed))
    except TimeoutError:
        text_buffer.flush()
        _audit_error("TIMEOUT", "本次运行超时")
        return RunOutcome.failed("TIMEOUT", "本次运行超时", "".join(streamed))
    except UsageLimitExceeded as exc:
        text_buffer.flush()
        detail = str(exc)
        if "tool_calls_limit" in detail:
            limit_name = "tool_calls_limit"
            message = "本轮工具调用次数已达上限，未执行超限工具批次。"
        elif "request_limit" in detail:
            limit_name = "request_limit"
            message = "本轮模型请求次数已达上限。"
        else:
            limit_name = "unknown"
            message = "本轮使用量已达上限。"
        _audit_emit(
            audit,
            "step.error",
            {
                "code": "USAGE_LIMIT",
                "limit": limit_name,
                "detail": detail,
                "message": message,
                "t0": time.time(),
            },
        )
        return RunOutcome.failed("USAGE_LIMIT", message, "".join(streamed))
    except Exception as exc:  # noqa: BLE001 - 统一转为脱敏终态
        text_buffer.flush()
        if isinstance(exc, ModelPermissionDenied) or not allowed():
            code, message = ModelPermissionDenied.code, ModelPermissionDenied.message
            _audit_error(code, message)
            return RunOutcome.failed(code, message, "".join(streamed))
        message = sanitize_error(exc)
        _audit_error("LLM_ERROR", message)
        return RunOutcome.failed("LLM_ERROR", message, "".join(streamed))
    finally:
        # 成功路径下 PartEndEvent 已经收尾；走到这里还开着说明流被取消 / 超时 /
        # 异常打断，按中断关闭思考块。
        _close_think(interrupted=final is None)
        text_buffer.flush()

    if final is None:
        _audit_error("NO_RESULT", "模型流结束但没有最终结果")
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
        # ReminderPart 是 request-scoped 的 harness part；剔除后再交给调用方落库，
        # 保证提醒不会混进 JSONL 的 messages。
        messages=_history_messages(final.new_messages()),
        partial_text="".join(streamed),
    )


__all__ = [
    "AgentDeps",
    "AuditStepSink",
    "RunOutcome",
    "build_agent",
    "interrupted_history",
    "prepare_history",
    "run_agent",
    "sanitize_error",
]
