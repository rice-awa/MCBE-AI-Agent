"""回合中途消息（steering）的注入通道。

``SteerInbox`` 是每个活跃 run 的有界 FIFO：``AgentApplication.submit`` 在 steer
模式下把消息放进来，``SteeringCapability`` 在每个 model request 前后取走并
``ctx.enqueue(..., priority="asap")``，让模型在下一次请求里看到。

能力常驻在 Agent 上，是否生效由每轮 ``AgentDeps.steering`` 决定：为 ``None``
时两个钩子都是 no-op。
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelResponse
from pydantic_ai.models import ModelRequestContext

from config.logging import get_logger
from services.agent.tools.deps import AgentDeps

logger = get_logger(__name__)


class SteerInbox:
    """有界 FIFO；只在事件循环内读写，不需要锁。"""

    def __init__(
        self, capacity: int, *, provider_name: str | None = None,
        is_public: bool = False, allowed: Callable[[], bool] | None = None,
        checkpoint: Callable[[str], bool] | None = None,
    ) -> None:
        if capacity < 1:
            raise ValueError("capacity must be at least 1")
        self.provider_name = provider_name
        self.is_public = is_public
        self.accepting = True
        self.allowed = allowed
        self.handoff = asyncio.Event()
        self._capacity = capacity
        self._items: deque[str] = deque()
        self.delivered: deque[str] = deque(maxlen=5)  # 实际注入的补充摘要，不含排队残留。
        self._checkpoint = checkpoint
        self._unsaved: deque[str] = deque()
        self._writer: asyncio.Task[None] | None = None
        self._saved = True

    def push(self, text: str) -> bool:
        """入队一条消息；队列已满时返回 ``False`` 且不改变队列。"""

        if len(self._items) >= self._capacity:
            return False
        self._items.append(text)
        if self._checkpoint is not None:
            self._unsaved.append(text)
            if self._writer is None or self._writer.done():
                self._writer = asyncio.create_task(self._save(self._checkpoint))
        return True

    async def _save(self, checkpoint: Callable[[str], bool]) -> None:
        while self._unsaved:
            text = self._unsaved.popleft()
            try:
                if not await asyncio.to_thread(checkpoint, text):
                    self._saved = False
            except Exception as exc:
                self._saved = False
                logger.warning("steer_checkpoint_error", error_type=type(exc).__name__)

    async def flush(self) -> bool:
        """收尾时等待后台事务。写入失败只影响进度记录，不影响消息交付。"""
        if self._writer is not None:
            await asyncio.shield(self._writer)
        return self._saved

    def drain(self) -> list[str]:
        """取出并清空全部消息，保证每条只注入一次。"""

        items = list(self._items)
        self._items.clear()
        return items

    def __len__(self) -> int:
        return len(self._items)


class SteeringCapability(AbstractCapability[AgentDeps]):
    """把 ``deps.steering`` 中的消息注入当前 run。"""

    async def before_model_request(
        self, ctx: RunContext[AgentDeps], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        self._drain(ctx)
        return request_context

    async def after_model_request(
        self,
        ctx: RunContext[AgentDeps],
        *,
        request_context: ModelRequestContext,
        response: ModelResponse,
    ) -> ModelResponse:
        self._drain(ctx)
        return response

    @staticmethod
    def _drain(ctx: RunContext[AgentDeps]) -> None:
        inbox = ctx.deps.steering
        if inbox is None or (inbox.allowed and not inbox.allowed()):
            return
        for text in inbox.drain():
            # 模型会在下一次 model request（通常是下一次工具调用之后）看到；
            # 如果 run 本来到此结束，这会 redirect 出额外一次请求。
            ctx.enqueue(text, priority="asap")


__all__ = ["SteerInbox", "SteeringCapability"]
