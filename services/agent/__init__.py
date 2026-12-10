"""Agent 包：应用层、内核、工具、上下文与历史存储。"""

from services.agent.agent_core import RunOutcome, build_agent, run_agent
from services.agent.application import AgentApplication
from services.agent.contracts import (
    PlayerSnapshotOutcome,
    SnapshotGateway,
    SnapshotStatus,
)
from services.agent.events import (
    AgentEvent,
    EventSink,
    RunCompleted,
    RunFailed,
    SessionResult,
    SubmitResult,
    TextDelta,
    ThinkingDelta,
    ToolStatus,
)
from services.agent.history import ConversationStore
from services.agent.providers import ModelRegistry
from services.agent.tools import AgentDeps

__all__ = [
    "AgentApplication",
    "AgentDeps",
    "AgentEvent",
    "ConversationStore",
    "EventSink",
    "ModelRegistry",
    "PlayerSnapshotOutcome",
    "RunCompleted",
    "RunFailed",
    "RunOutcome",
    "SessionResult",
    "SnapshotGateway",
    "SnapshotStatus",
    "SubmitResult",
    "TextDelta",
    "ThinkingDelta",
    "ToolStatus",
    "build_agent",
    "run_agent",
]
