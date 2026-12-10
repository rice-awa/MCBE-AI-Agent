"""Per-connection event fan-out for MCBEWS/2 ``host.events`` streams.

The Agent side emits ``services.agent.events.AgentEvent`` values.  The gateway
turns them into compact dictionaries (see ``services.gateway.delivery``) and
publishes them here.  Every DDUI connection may open one ``host.events`` stream;
closing the panel must not stop the producer, so the bus outlives individual
subscribers and is only closed on disconnect.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
from uuid import UUID

# Sentinel pushed into subscriber queues so a blocked consumer wakes up on close.
_CLOSED = object()


class ConnectionEventBus:
    """Fan-out dictionaries to any number of bounded subscriber queues.

    ``publish`` is synchronous and never blocks: when a subscriber queue is
    full the oldest item is dropped.  A slow DDUI client therefore cannot
    back-pressure the agent.  ``subscribe`` returns an async iterator that ends
    when :meth:`close` is called.
    """

    def __init__(self, *, maxsize: int = 256) -> None:
        if type(maxsize) is not int or maxsize <= 0:
            raise ValueError("maxsize must be a positive integer")
        self._maxsize = maxsize
        self._subscribers: set[asyncio.Queue[object]] = set()
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def publish(self, item: dict[str, object]) -> None:
        """Fan ``item`` out to every current subscriber without blocking."""
        if self._closed:
            return
        for queue in tuple(self._subscribers):
            if queue.full():
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            queue.put_nowait(item)

    async def _iterate(
        self, queue: asyncio.Queue[object]
    ) -> AsyncIterator[dict[str, object]]:
        try:
            while True:
                item = await queue.get()
                if item is _CLOSED:
                    return
                yield item  # type: ignore[misc]
        finally:
            self._subscribers.discard(queue)

    def subscribe(self) -> AsyncIterator[dict[str, object]]:
        """Return an async iterator for one subscriber."""
        if self._closed:
            return self._empty()

        queue: asyncio.Queue[object] = asyncio.Queue(maxsize=self._maxsize)
        self._subscribers.add(queue)
        return self._iterate(queue)

    async def _empty(self) -> AsyncIterator[dict[str, object]]:
        if False:  # pragma: no cover - makes this an async generator
            yield {}
        return

    def close(self) -> None:
        """End every subscriber and reject later publishes (idempotent)."""
        if self._closed:
            return
        self._closed = True
        for queue in tuple(self._subscribers):
            if queue.full():
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            queue.put_nowait(_CLOSED)


class EventBusRegistry:
    """Own one :class:`ConnectionEventBus` per connection UUID."""

    def __init__(self, *, maxsize: int = 256) -> None:
        self._maxsize = maxsize
        self._buses: dict[UUID, ConnectionEventBus] = {}

    def get(self, connection_id: UUID) -> ConnectionEventBus | None:
        return self._buses.get(connection_id)

    def get_or_create(self, connection_id: UUID) -> ConnectionEventBus:
        bus = self._buses.get(connection_id)
        if bus is None:
            bus = ConnectionEventBus(maxsize=self._maxsize)
            self._buses[connection_id] = bus
        return bus

    def close(self, connection_id: UUID) -> ConnectionEventBus | None:
        bus = self._buses.pop(connection_id, None)
        if bus is not None:
            bus.close()
        return bus

    def close_all(self) -> None:
        for connection_id in tuple(self._buses):
            self.close(connection_id)

    def __len__(self) -> int:
        return len(self._buses)


__all__ = ["ConnectionEventBus", "EventBusRegistry"]
