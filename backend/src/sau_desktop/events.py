"""In-process async EventBus for real-time Server-Sent Events (SSE) broadcast."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from typing import Any


class EventBus:
    """Fan-out broadcast hub delivering daemon updates to connected SSE clients."""

    def __init__(self, max_queue_size: int = 128) -> None:
        self._max_queue_size = max_queue_size
        self._subscribers: dict[asyncio.Queue[dict[str, Any]], asyncio.AbstractEventLoop | None] = {}

    def _enqueue(self, queue: asyncio.Queue[dict[str, Any]], envelope: dict[str, Any]) -> None:
        try:
            queue.put_nowait(envelope)
        except asyncio.QueueFull:
            try:
                queue.get_nowait()
                queue.put_nowait(envelope)
            except (asyncio.QueueEmpty, asyncio.QueueFull):
                self._subscribers.pop(queue, None)

    def publish(self, event_type: str, data: dict[str, Any]) -> None:
        envelope = {
            "event": event_type,
            "ts": datetime.now(timezone.utc).isoformat(),
            "data": data,
        }
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        for queue, loop in list(self._subscribers.items()):
            if loop is not None and loop.is_running() and loop is not current_loop:
                try:
                    loop.call_soon_threadsafe(self._enqueue, queue, envelope)
                except RuntimeError:
                    self._subscribers.pop(queue, None)
            else:
                self._enqueue(queue, envelope)

    async def subscribe(self) -> AsyncIterator[str]:
        """Yield SSE-formatted frames with periodic keepalive heartbeats."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._max_queue_size)
        loop = asyncio.get_running_loop()
        self._subscribers[queue] = loop
        try:
            yield ": connected\n\n"
            while True:
                try:
                    envelope = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                payload = json.dumps(envelope, ensure_ascii=False)
                yield f"event: {envelope['event']}\ndata: {payload}\n\n"
        finally:
            self._subscribers.pop(queue, None)
